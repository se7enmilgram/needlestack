"""Score intake against photos whose contents you know: what it finds, reads, groups into records and looks up.

    python -m needlestack.intake.evaluate --truth truth.json --photos DIR [--cache DIR] [--lookup] [--json OUT]

DIR holds the photos as <key>.jpg, one per key of the truth file's "photos". Every answer from the reader is cached
(keyed by its prompt, model and the image), so running again after a change to pairing or lookups costs nothing, and a
change to a prompt reads again only what it changes. Photos go through a real IntakeService in a scratch directory, in
key order, so nothing live is touched. With --lookup each record is looked up in-process the way the catalog would
(catalog.lookup.run), with the catalog's HTTP cache kept in the cache directory; nothing is written to a catalog.

The truth file:
    {"records": {key: {"kind", "artist", "songs": [...], "catno"?, "ref"?, "promo"?}},
     "photos": {key: {"labels": [{"record", "artist", "title", "label", "catno", "side"?}],
                      "sleeves": [{"record", "artist", "title", "catno"}]}}}
Only picture sleeves are sleeves: a plain or company sleeve isn't a record. A field that is null isn't scored.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from . import reader as R
from .service import IntakeService, catno_core, company, norm

MATCH_MIN = 0.45             # an item is the truth entry it reads most like, if at least this like it
SAME_TEXT = 0.85


def sim(a, b):
    a, b = norm(a or ""), norm(b or "")
    if not a or not b:
        return 0.0
    if a == b or (min(len(a), len(b)) >= 6 and (a in b or b in a)):
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def same_catno(a, b):
    k = lambda c: re.sub(r"[^0-9a-z]", "", catno_core(c or "").lower())
    return bool(k(a)) and k(a) == k(b)


class Cached:
    """A reader whose answers are kept on disk by (reader, model, prompt, image)."""

    def __init__(self, inner, cache_dir):
        self.inner, self.name = inner, f"cached {inner.name}"
        self.dir = Path(cache_dir) / "reads"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.asked = self.hits = 0

    def _key(self, image, what, prompt):
        h = hashlib.sha256(json.dumps([self.inner.name, getattr(self.inner, "model", None), what, prompt]).encode())
        h.update(f"{image.size}{image.mode}".encode())
        h.update(image.tobytes())
        return h.hexdigest()[:32]

    def _ask(self, fn, image, what, prompt, *a):
        f = self.dir / f"{self._key(image, what, prompt)}.json"
        if f.exists():
            self.hits += 1
            return json.loads(f.read_text())
        self.asked += 1
        out = fn(image, *a)
        f.write_text(json.dumps(out))
        return out

    def find(self, image):
        return self._ask(self.inner.find, image, "find", R.FIND)

    def read(self, image, kind):
        return self._ask(self.inner.read, image, kind, R.READ.get(kind), kind)

    def __getattr__(self, k):                            # anything else a newer reader offers
        return getattr(self.inner, k)


# ---------- running the photos through intake ----------
def run_intake(cfg, reader, photos_dir, keys, work):
    cfg = json.loads(json.dumps(cfg))
    cfg["intake"]["data"] = str(work)
    cfg["intake"]["pair_window_h"] = 24 * 365
    svc = IntakeService(cfg, reader, propose=None, lookup=None)
    pid_of = {}
    for k in keys:
        code, out = svc.uploadIntakePhoto((Path(photos_dir) / f"{k}.jpg").read_bytes())
        if code != 202:
            raise SystemExit(f"photo {k}: {out}")
        pid_of[out["photo_id"]] = k
        svc.drain()
    return svc, pid_of


def match_items(svc, pid_of, truth):
    """item id -> (photo key, "labels"|"sleeves", index in the truth list) | None, each truth entry used once."""
    out = {}
    for pid, k in pid_of.items():
        t = truth["photos"][k]
        items = svc.store.q("SELECT * FROM items WHERE photo_id=? ORDER BY n", pid)
        pairs = []
        for it in items:
            got = json.loads(it["read"] or "{}")
            group = "sleeves" if it["type"] == "cover" else "labels"
            for n, e in enumerate(t.get(group) or []):
                s = max(sim(got.get("title"), e.get("title")), sim(got.get("artist"), e.get("title"))) * 0.6 \
                    + max(sim(got.get("artist"), e.get("artist")), sim(got.get("title"), e.get("artist"))) * 0.4
                if e.get("catno") and same_catno(got.get("catno"), e["catno"]):
                    s += 0.2
                pairs.append((s, it["id"], group, n))
        used = set()
        for it in items:
            out[it["id"]] = None
        for s, iid, group, n in sorted(pairs, reverse=True):
            if s >= MATCH_MIN and out[iid] is None and (group, n) not in used:
                out[iid] = (k, group, n)
                used.add((group, n))
    return out


# ---------- scoring ----------
def score_find(svc, pid_of, truth, match):
    rows, tot = [], Counter()
    for pid, k in pid_of.items():
        t = truth["photos"][k]
        items = svc.store.q("SELECT * FROM items WHERE photo_id=?", pid)
        c = Counter(labels=len(t.get("labels") or []), sleeves=len(t.get("sleeves") or []))
        c["labels_found"] = sum(1 for i in items if match[i["id"]] and match[i["id"]][1] == "labels")
        c["sleeves_found"] = sum(1 for i in items if match[i["id"]] and match[i["id"]][1] == "sleeves")
        c["extra"] = sum(1 for i in items if not match[i["id"]])
        tot.update(c)
        rows.append((k, dict(c)))
    return dict(tot), rows


FIELDS = ("artist", "title", "label", "catno", "side")


def score_read(svc, truth, match):
    tot, wrong = Counter(), []
    for iid, m in match.items():
        if not m:
            continue
        k, group, n = m
        e = truth["photos"][k][group][n]
        got = json.loads(svc.store.one("SELECT read FROM items WHERE id=?", iid)["read"] or "{}")
        for f in FIELDS:
            if e.get(f) is None:
                continue
            ok = same_catno(got.get(f), e[f]) if f == "catno" else \
                sim(company(got.get(f)), company(e[f])) >= SAME_TEXT if f == "label" else \
                (got.get(f) or "").upper() == e[f].upper() if f == "side" else sim(got.get(f), e[f]) >= SAME_TEXT
            tot[f + "_n"] += 1
            tot[f + "_ok"] += ok
            if not ok:
                wrong.append({"photo": k, "field": f, "read": got.get(f), "truth": e[f]})
    return dict(tot), wrong


def record_of(svc, match, truth, rid):
    keys = Counter(truth["photos"][m[0]][m[1]][m[2]]["record"] for i in svc.store.q("SELECT id FROM items WHERE record_id=?", rid)
                   if (m := match.get(i["id"])))
    return keys


def score_records(svc, truth, match):
    recs = svc.store.q("SELECT * FROM records ORDER BY id")
    holders, out = defaultdict(set), Counter()
    seen = set()
    for r in recs:
        keys = record_of(svc, match, truth, r["id"])
        for k in keys:
            holders[k].add(r["id"])
            seen.add(k)
        if len(keys) > 1:
            out["mixed"] += 1
        if not keys:
            out["nobody"] += 1
        if len(keys) == 1:
            k = next(iter(keys))
            out["kind_n"] += 1
            out["kind_ok"] += r["kind"] == truth["records"][k]["kind"]
    out["records"] = len(recs)
    out["truth_records"] = len(seen)
    out["whole"] = sum(1 for k, rs in holders.items() if len(rs) == 1 and len(record_of(svc, match, truth, next(iter(rs)))) == 1)
    out["split"] = sum(1 for rs in holders.values() if len(rs) > 1)
    splits = sorted(k for k, rs in holders.items() if len(rs) > 1)
    return dict(out), splits


def right_option(o, t):
    if t.get("ref") and o.get("ref") == t["ref"]:
        return True
    if sim(o.get("artist"), t["artist"]) < 0.6 and not any(sim(o.get("artist"), a) >= 0.8 for a in t["artist"].split(" / ")):
        return False
    return any(sim(s, o.get("title")) >= SAME_TEXT or norm(s) in norm(o.get("title") or "") for s in t["songs"])


def score_lookup(svc, truth, match, cfg, cache_dir):
    from needlestack.catalog import lookup as L
    from needlestack.catalog.resolve import Resolver
    from needlestack.catalog.store import CatalogStore
    store = CatalogStore(str(Path(cache_dir) / "catalog-http-cache.sqlite3"))
    covers = Path(tempfile.mkdtemp(prefix="eval-covers-"))
    resolver = Resolver(cfg["catalog"], store=store, covers_dir=covers,
                        discogs_token=os.environ.get("NEEDLESTACK_DISCOGS_TOKEN") or None)
    tot, rows = Counter(), []
    for r in svc.store.q("SELECT * FROM records WHERE status='open' ORDER BY id"):
        keys = record_of(svc, match, truth, r["id"])
        if len(keys) != 1:
            continue
        k = next(iter(keys))
        t = truth["records"][k]
        b = svc.lookup_body(r)
        if b is None:
            tot["nothing_to_look_by"] += 1
            rows.append({"record": k, "result": "nothing to look by"})
            continue
        printed = {f: b[f] for f in ("artist", "title", "label", "catno") if b.get(f)}
        printed["kind"] = b.get("kind")
        ev = {"heard": [], "secs": None, "flip": [], "flip_first": False, "printed": printed, "songs": b.get("songs") or [],
              "numbers": b.get("numbers") or []}
        try:
            opts, best, notes = L.run(resolver, ev, {})
        except Exception as e:
            tot["failed"] += 1
            rows.append({"record": k, "result": f"failed: {type(e).__name__}: {e}"[:200]})
            continue
        bo = next((o for o in opts if o["ref"] == best), None)
        top = next((o for o in opts[:3] if right_option(o, t)), None)
        res = ("best right" if bo and right_option(bo, t) else "best wrong" if bo else
               "offered" if top else "not found")
        tot[res] += 1
        rows.append({"record": k, "result": res, "asked": {**printed, "songs": ev["songs"], "numbers": ev["numbers"]}, "best": bo and f"{bo['artist']} - {bo['title']} ({bo['ref']})",
                     "top": [f"{o['artist']} - {o['title']} {o['score']}" for o in opts[:3]], "notes": notes[:2]})
    tot["looked"] = sum(tot.values())
    return dict(tot), rows


def pct(ok, n):
    return f"{ok}/{n} ({100 * ok // n}%)" if n else "-"


def report(res, out=sys.stdout):
    f = res["find"]
    print(f"find:    labels {pct(f['labels_found'], f['labels'])}, picture sleeves {pct(f['sleeves_found'], f['sleeves'])}, "
          f"{f['extra']} extra", file=out)
    r = res["read"]
    print("read:    " + ", ".join(f"{k} {pct(r.get(k + '_ok', 0), r.get(k + '_n', 0))}" for k in FIELDS), file=out)
    c = res["records"]
    print(f"records: {c['records']} made for {c['truth_records']} real; whole {pct(c['whole'], c['truth_records'])}, "
          f"split {c.get('split', 0)}, mixed {c.get('mixed', 0)}, unknown {c.get('nobody', 0)}; "
          f"kind {pct(c.get('kind_ok', 0), c.get('kind_n', 0))}", file=out)
    if res.get("lookup"):
        lk = res["lookup"]
        print(f"lookup:  best right {pct(lk.get('best right', 0), lk['looked'])}, best wrong {lk.get('best wrong', 0)}, "
              f"offered (top 3) {lk.get('offered', 0)}, not found {lk.get('not found', 0)}, "
              f"nothing to look by {lk.get('nothing_to_look_by', 0)}, failed {lk.get('failed', 0)}", file=out)


def evaluate(cfg, reader, truth, photos_dir, cache_dir, lookup=False, work=None):
    keys = sorted(truth["photos"], key=lambda k: (len(k), k))
    cached = Cached(reader, cache_dir)
    work = Path(work or tempfile.mkdtemp(prefix="intake-eval-"))
    svc, pid_of = run_intake(cfg, cached, photos_dir, keys, work)
    match = match_items(svc, pid_of, truth)
    res = {"reader": {"asked": cached.asked, "cached": cached.hits}}
    res["find"], res["find_photos"] = score_find(svc, pid_of, truth, match)
    res["read"], res["read_wrong"] = score_read(svc, truth, match)
    res["records"], res["split"] = score_records(svc, truth, match)
    if lookup:
        res["lookup"], res["lookup_records"] = score_lookup(svc, truth, match, cfg, cache_dir)
    return res


def main(argv=None):
    import needlestack.contracts as vc
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--truth", required=True)
    ap.add_argument("--photos", required=True)
    ap.add_argument("--cache", default=None, help="where answers are kept (default: beside the photos)")
    ap.add_argument("--lookup", action="store_true", help="look each record up too (network; cached)")
    ap.add_argument("--json", help="write the whole result here")
    ap.add_argument("--wrong", action="store_true", help="list every misread field")
    a = ap.parse_args(argv)
    cfg = vc.load_config(a.config)
    truth = json.loads(Path(a.truth).read_text())
    res = evaluate(cfg, R.make(cfg), truth, a.photos, a.cache or Path(a.photos).parent / "cache", a.lookup)
    report(res)
    print(f"(reader asked {res['reader']['asked']}, from cache {res['reader']['cached']})")
    if a.wrong:
        for w in res["read_wrong"]:
            print(f"  photo {w['photo']} {w['field']}: read {w['read']!r}, is {w['truth']!r}")
        for x in res.get("lookup_records") or []:
            if x["result"] != "best right":
                print(f"  {x['record']}: {x['result']}; best {x.get('best')}; top {x.get('top')}")
                print(f"      asked {x.get('asked')}")
    if a.json:
        Path(a.json).write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
