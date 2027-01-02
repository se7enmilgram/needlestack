"""Intake: photos of records you own -> labels / sleeves found and read -> records to check -> filed with the catalog
(proposeRecord), which adds each to your records at once (decision 97: you picked what it is on the card).

A photo holds one or more records (four 45s laid two by two, a sleeve, a close-up of one label). Each label or sleeve
found is an item; items are grouped into records: the two labels of a single are paired by artist and catalog
number (never two from the same photo, since you can't see both sides at once), and anything can be merged or split
by hand. Reading runs on a worker thread; everything here is plain data in one SQLite file plus image files."""
from __future__ import annotations

import io
import json
import queue
import re
import sqlite3
import threading
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from .reader import ReaderError, timed

SCHEMA = """
CREATE TABLE IF NOT EXISTS photos (id INTEGER PRIMARY KEY, at TEXT, file TEXT, status TEXT, error TEXT, found INTEGER);
CREATE TABLE IF NOT EXISTS records (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, status TEXT, kind TEXT, artist TEXT, title TEXT,
  label TEXT, catno TEXT, shelf TEXT, edited INTEGER DEFAULT 0, result TEXT, error TEXT, filed_at TEXT);
CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY, photo_id INTEGER, n INTEGER, type TEXT, box TEXT,
  rotation INTEGER DEFAULT 0, crop TEXT, status TEXT, error TEXT, read TEXT, record_id INTEGER, side TEXT, title TEXT,
  at TEXT, secs REAL);
CREATE TABLE IF NOT EXISTS typed (record_id INTEGER PRIMARY KEY, sides TEXT);
"""
KINDS = ('7"', '10"', '12"', "LP")
CROP_MAX = 1024
PHOTO_MAX = 4096
MAX_PIXELS = 100_000_000   # a 100 MP photo is bigger than any phone's: checked from the header, before decoding


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def err(code, msg):
    return code, {"error": msg}


def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower().replace("&", "and")
    s = re.sub(r"^the\s+", "", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def catno_core(c):
    """"BUY 99A" / "BUY-99-B" -> "buy99": the part both sides of a single share ("No. 31656" -> "31656")."""
    return re.sub(r"(?<=\d)[ab]$", "", re.sub(r"^no(?=\d)", "", norm(c)))


def _dist(a, b):
    prev = list(range(len(b) + 1))                     # edit distance
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _near(a, b):
    """Catalog numbers that are the same one misread by a character or two."""
    if not a or not b:
        return False
    if a == b or (min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a))):
        return True
    if abs(len(a) - len(b)) > 2:
        return False
    return _dist(a, b) <= 2 and min(len(a), len(b)) >= 5


def _alike(a, b, least=6):
    """Two normalised names that are the same one, maybe misread by a letter or two ("squirrely" / "squirrelly")."""
    if not a or not b:
        return False
    if a == b or (min(len(a), len(b)) >= 4 and (a in b or b in a)):
        return True
    return min(len(a), len(b)) >= least and abs(len(a) - len(b)) <= 2 and _dist(a, b) <= 2


def company(s):
    """A record company's name without the words around it: "DeLite RECORDS" -> "delite"."""
    return re.sub(r"(records?|recordings?|international|music|inc|ltd)+$", "", norm(s)) or norm(s)


def _words(s):
    return set(re.findall(r"[a-z0-9']+", (s or "").lower())) - {"the", "a", "an", "of", "and"}


def same_title(a, b):
    """Titles that are the same song or record, read twice ("Sing Me All the Love You've Got" / "Give Me All the
    Love You've Got"): most of their words shared, or one's words all in the other's."""
    wa, wb = _words(a), _words(b)
    if len(wa) < 2 or len(wb) < 2:
        return bool(wa) and wa == wb
    both = wa & wb
    return len(both) >= 2 and (wa <= wb or wb <= wa or len(both) / len(wa | wb) >= 0.6)


def _centre_in(box, outer):
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return outer[0] <= cx <= outer[2] and outer[1] <= cy <= outer[3]


def own_sleeves(found):
    """Indexes of the 'covers' with a label's centre inside them: that record's own plain or company sleeve, seen
    through its hole (decision 94). Not a record of its own and nothing worth reading."""
    labels = [b["box"] for b in found if b["type"] == "label" and not b.get("whole")]
    return {n for n, b in enumerate(found) if b["type"] == "cover" and any(_centre_in(l, b["box"]) for l in labels)}


SEVEN_UNDER = 2.6        # a 7" sleeve is ~2x its label across, an LP's ~3.1x or more


def cover_kind(box, found, size):
    """A picture sleeve's kind from its size against the labels in the same photo; LP when there's none to compare."""
    W, H = size
    side = lambda b: max((b[2] - b[0]) * W, (b[3] - b[1]) * H) / 1000
    labels = sorted(side(b["box"]) for b in found if b["type"] == "label" and not b.get("whole"))
    if not labels:
        return "LP"
    return '7"' if side(box) < SEVEN_UNDER * labels[len(labels) // 2] else "LP"


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=30, check_same_thread=False, isolation_level=None)   # busy_timeout 30 s
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.db.execute("PRAGMA journal_mode = WAL")       # as the other stores: a backup reading it never blocks a write
        self.db.executescript(SCHEMA)
        for tbl, col in (("photos", "review"), ("records", "review"), ("records", "looked")):   # added with decision 73
            if col not in {r[1] for r in self.db.execute(f"PRAGMA table_info({tbl})")}:
                self.db.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} TEXT")

    def q(self, sql, *a):
        with self.lock:
            return self.db.execute(sql, a).fetchall()

    def one(self, sql, *a):
        r = self.q(sql, *a)
        return r[0] if r else None

    def ins(self, sql, *a):
        with self.lock:
            return self.db.execute(sql, a).lastrowid


class IntakeService:
    def __init__(self, cfg, reader, propose=None, data_dir=None, clock=time.time, lookup=None):
        c = cfg["intake"]
        self.cfg, self.reader, self.propose, self.lookup = cfg, reader, propose, lookup
        self.dir = Path(data_dir or c["data"])
        (self.dir / "photos").mkdir(parents=True, exist_ok=True)
        (self.dir / "crops").mkdir(parents=True, exist_ok=True)
        self.store = Store(self.dir / "intake.sqlite3")
        self.pair_window_s = c["pair_window_h"] * 3600
        self.clock = clock
        self.jobs = queue.Queue()
        for r in self.store.q("SELECT id FROM photos WHERE status IN ('queued','reading')"):
            self.jobs.put(("photo", r["id"]))
        for r in self.store.q("SELECT id FROM items WHERE status='reading'"):
            self.jobs.put(("item", r["id"]))
        self.store.q("UPDATE records SET status='open', error=? WHERE status='filing'",   # stopped mid-file: not known filed
                     "filing was cut short: check the catalog has it before filing it again")

    # ---------- the worker ----------
    def start(self):
        t = threading.Thread(target=self.run, daemon=True)
        t.start()
        return t

    def run(self, once=False):
        while True:
            try:
                kind, i = self.jobs.get(timeout=0.1 if once else None)
            except queue.Empty:
                return
            try:
                self.read_photo(i) if kind == "photo" else self.read_item(i)
            except Exception as e:                        # one bad photo never stops the worker
                print(f"intake: {kind} {i}: {type(e).__name__}: {e}", flush=True)
                tbl = "photos" if kind == "photo" else "items"
                self.store.q(f"UPDATE {tbl} SET status='failed', error=? WHERE id=?", f"{type(e).__name__}: {e}"[:300], i)

    def drain(self):
        """Run every queued job now (tests, and the CLI's one-shot mode)."""
        self.run(once=True)

    def _image(self, photo_id):
        from PIL import Image
        p = self.store.one("SELECT file FROM photos WHERE id=?", photo_id)
        return Image.open(self.dir / "photos" / p["file"]).convert("RGB")

    def read_photo(self, pid):
        self.store.q("UPDATE photos SET status='reading', error=NULL WHERE id=?", pid)
        img = self._image(pid)
        try:
            found = self.reader.find(img)
        except ReaderError as e:
            self.store.q("UPDATE photos SET status='failed', error=? WHERE id=?", str(e)[:300], pid)
            return
        if not found:                                   # nothing found (or a manual reader): the photo is one item
            found = [{"box": [0, 0, 1000, 1000], "type": "label", "rotation": 0, "whole": True}]
        old = self.store.q("SELECT id FROM items WHERE photo_id=? AND status IN ('reading','read','failed') AND record_id IN "
                           "(SELECT id FROM records WHERE status IN ('open','reading'))", pid)
        for r in old:                                    # a retry replaces what an earlier try found
            self._drop_item(r["id"])
        review = self.store.one("SELECT review FROM photos WHERE id=?", pid)["review"]
        mine = own_sleeves(found)
        found = [b for n, b in enumerate(found) if n not in mine] or found
        kinds = [cover_kind(b["box"], found, img.size) for b in found if b["type"] == "cover"]
        one = None                                       # a photo for a Review item is one record: the one that played
        for n, b in enumerate(found, 1):
            iid = self.store.ins("INSERT INTO items (photo_id, n, type, box, rotation, status, at) VALUES (?,?,?,?,?,?,?)",
                                 pid, n, b["type"], json.dumps(b["box"] if not b.get("whole") else None), b["rotation"], "reading", now_iso())
            self._crop(iid)
            rid = one or self.store.ins("INSERT INTO records (at, status, kind, review) VALUES (?,?,?,?)", now_iso(), "reading",
                                        cover_kind(b["box"], found, img.size) if b["type"] == "cover"
                                        else (kinds[0] if review and kinds else '7"'), review)
            one = rid if review else None
            self.store.q("UPDATE items SET record_id=? WHERE id=?", rid, iid)
            self.jobs.put(("item", iid))
        self.store.q("UPDATE photos SET status='read', found=? WHERE id=?", 0 if found[0].get("whole") else len(found), pid)

    def _crop(self, iid):
        """(Re)cut an item's crop from its photo at full resolution, turned by its rotation."""
        from PIL import Image
        it = self.store.one("SELECT * FROM items WHERE id=?", iid)
        img = self._image(it["photo_id"])
        W, H = img.size
        box = json.loads(it["box"]) if it["box"] else None
        if box:
            x1, y1, x2, y2 = box[0] * W / 1000, box[1] * H / 1000, box[2] * W / 1000, box[3] * H / 1000
            if it["type"] == "label":                    # a round label: a square around it, a little margin
                cx, cy, r = (x1 + x2) / 2, (y1 + y2) / 2, max(x2 - x1, y2 - y1) / 2 * 1.06
                x1, y1, x2, y2 = cx - r, cy - r, cx + r, cy + r
            else:
                px, py = (x2 - x1) * 0.02, (y2 - y1) * 0.02
                x1, y1, x2, y2 = x1 - px, y1 - py, x2 + px, y2 + py
            img = img.crop(tuple(int(v) for v in (x1, y1, x2, y2)))
        if it["rotation"]:
            img = img.rotate(-it["rotation"], expand=True)    # rotation is clockwise; PIL turns counter-clockwise
        img.thumbnail((CROP_MAX, CROP_MAX), Image.LANCZOS)
        name = f"{iid}-r{it['rotation']}.jpg"
        img.save(self.dir / "crops" / name, "JPEG", quality=88)
        if it["crop"] and it["crop"] != name:
            (self.dir / "crops" / it["crop"]).unlink(missing_ok=True)
        self.store.q("UPDATE items SET crop=? WHERE id=?", name, iid)
        return img

    def read_item(self, iid):
        from PIL import Image
        it = self.store.one("SELECT * FROM items WHERE id=?", iid)
        if it is None:
            return
        self.store.q("UPDATE items SET status='reading', error=NULL WHERE id=?", iid)
        img = Image.open(self.dir / "crops" / it["crop"]).convert("RGB")
        try:
            got, secs = timed(self.reader.read, img, it["type"])
        except ReaderError as e:
            self.store.q("UPDATE items SET status='failed', error=? WHERE id=?", str(e)[:300], iid)
            self._settle(it["record_id"])
            return
        self.store.q("UPDATE items SET status='read', read=?, secs=?, title=COALESCE(?, title), side=COALESCE(side, ?) WHERE id=?",
                     json.dumps(got), round(secs, 2), got.get("title") if it["type"] == "label" else None, got.get("side"), iid)
        rec = self.store.one("SELECT * FROM records WHERE id=?", it["record_id"])
        if rec and not rec["edited"]:
            self.store.q("UPDATE records SET artist=COALESCE(artist, ?), label=COALESCE(label, ?), catno=COALESCE(catno, ?), "
                         "title=COALESCE(title, ?) WHERE id=?", got.get("artist"), got.get("label"), got.get("catno"),
                         got.get("title") if it["type"] == "cover" else None, rec["id"])
        self._pair(iid)
        self._settle(self.store.one("SELECT record_id FROM items WHERE id=?", iid)["record_id"])

    def _pair(self, iid):
        """Put a just-read label or sleeve with the rest of its record, if that's here already (decision 93):

        - the other side of a single: one label each, from different photos, different songs, the same artist (a
          letter or two misread is the same), and the same or nearly the same catalog number - or, when the catalog
          numbers were misread, the same record company, as long as only one record fits (a promo with the same
          song on both sides, or one side stereo and one mono, is one record too);
        - a picture sleeve and its record: the same artist and the same catalog number or the same song;
        - a sleeve's front and back: different photos, the same catalog number, the same artist or title.

        Nothing joins a record you edited, one for a Review item, or one from before [intake] pair_window_h."""
        it = self.store.one("SELECT * FROM items WHERE id=?", iid)
        mine = self.store.one("SELECT * FROM records WHERE id=?", it["record_id"]) if it else None
        if not mine or mine["edited"] or mine["review"]:
            return
        cut = datetime.fromtimestamp(self.clock() - self.pair_window_s, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        mi = self.store.q("SELECT * FROM items WHERE record_id=?", mine["id"])
        fits = []
        for r in self.store.q("SELECT * FROM records WHERE status IN ('open','reading') AND id<>? AND at>=? AND edited=0 "
                              "AND review IS NULL ORDER BY id", mine["id"], cut):
            how = self._fits(mine, mi, r, self.store.q("SELECT * FROM items WHERE record_id=?", r["id"]))
            if how:
                fits.append((how, r))
        if not fits:
            return
        best = max(h for h, _ in fits)
        top = [r for h, r in fits if h == best]
        if len(top) != 1:
            return                                       # two records fit as well: leave it to you
        other = top[0]
        if mine["kind"] != "LP" and any(i["type"] == "label" for i in mi) and not any(
                i["type"] == "label" for i in self.store.q("SELECT * FROM items WHERE record_id=?", other["id"])):
            src, dst = other, mine                       # a sleeve joins its record, not the other way round
        else:
            src, dst = mine, other
        self.store.q("UPDATE items SET record_id=? WHERE record_id=?", dst["id"], src["id"])
        self.store.q("UPDATE records SET artist=COALESCE(artist, ?), label=COALESCE(label, ?), catno=COALESCE(catno, ?), "
                     "title=COALESCE(title, ?) WHERE id=?", src["artist"], src["label"], src["catno"], src["title"], dst["id"])
        if any(i["type"] == "label" for i in self.store.q("SELECT * FROM items WHERE record_id=?", dst["id"])):
            self.store.q("UPDATE records SET kind=? WHERE id=? AND kind='LP'", '7"', dst["id"])
        self._drop_record(src["id"], into=dst["id"])
        self._sides(dst["id"])
        if src["id"] != mine["id"]:
            self._settle(dst["id"])

    @staticmethod
    def _fits(r, ri, o, oi):
        """How well record o's photos go with record r's: 0 = not the same record; higher = surer."""
        rl, ol = [i for i in ri if i["type"] == "label"], [i for i in oi if i["type"] == "label"]
        rc, oc = [i for i in ri if i["type"] == "cover"], [i for i in oi if i["type"] == "cover"]
        artist = _alike(norm(r["artist"]), norm(o["artist"]))
        cat = _near(catno_core(r["catno"]), catno_core(o["catno"]))
        if rl and ol:                                    # two labels: the two sides of a single
            if len(rl) != 1 or len(ol) != 1 or rl[0]["photo_id"] == ol[0]["photo_id"] or not artist:
                return 0
            a, b = rl[0], ol[0]
            if (a["title"] or "").strip().lower() == (b["title"] or "").strip().lower():
                ra, rb = json.loads(a["read"] or "{}"), json.loads(b["read"] or "{}")
                one = (ra.get("promo") and rb.get("promo")) or {ra.get("sound"), rb.get("sound")} == {"stereo", "mono"}
                mx = _near(catno_core(ra.get("matrix") or ra.get("catno")), catno_core(rb.get("matrix") or rb.get("catno")))
                return 3 if one and (cat or mx) else 0   # a promo's same song both sides (stereo/mono); else two copies
            if a["side"] and a["side"] == b["side"] and json.loads(a["read"] or "{}").get("side") \
                    and json.loads(b["read"] or "{}").get("side"):
                return 0                                 # both say they're side A: two singles
            if cat:
                return 3
            return 1 if _alike(company(r["label"]), company(o["label"]), least=5) else 0
        if rl or ol:                                     # a sleeve and its record
            lab, sl = (r, o) if rl else (o, r)
            labs, covers = (rl, oc) if rl else (ol, rc)
            if len(covers) + len([i for i in (ri if rl else oi) if i["type"] == "cover"]) > 2 or not artist:
                return 0
            if cat:
                return 3
            titles = [sl["title"]] + [json.loads(i["read"] or "{}").get("title") for i in covers]
            return 2 if any(same_title(t, x["title"]) for t in titles if t for x in labs) else 0
        if len(rc) == 1 and len(oc) == 1 and rc[0]["photo_id"] != oc[0]["photo_id"] and cat:
            return 2 if artist or same_title(r["title"], o["title"]) else 0     # a sleeve's front and back
        return 0

    def unsleeve(self):
        """Once, for what's still open and unedited (decision 94): drop the 'covers' that are a record's own sleeve,
        set each picture sleeve's kind from its size, refill what the drops took and look again."""
        touched = set()
        for ph in self.store.q("SELECT DISTINCT photo_id FROM items WHERE type='cover' AND box IS NOT NULL AND record_id IN "
                               "(SELECT id FROM records WHERE status='open' AND edited=0 AND review IS NULL)"):
            its = self.store.q("SELECT * FROM items WHERE photo_id=? AND box IS NOT NULL ORDER BY n", ph["photo_id"])
            found = [{"box": json.loads(i["box"]), "type": i["type"]} for i in its]
            mine = own_sleeves(found)
            try:
                size = self._image(ph["photo_id"]).size
            except Exception:
                continue
            for n, i in enumerate(its):
                r = self._rec(i["record_id"])
                if not r or r["status"] != "open" or r["edited"] or r["review"]:
                    continue
                if n in mine:
                    self._drop_item(i["id"])
                    touched.add(i["record_id"])
                elif i["type"] == "cover":
                    k = cover_kind(found[n]["box"], [f for m, f in enumerate(found) if m not in mine], size)
                    if k != r["kind"]:
                        self.store.q("UPDATE records SET kind=? WHERE id=?", k, r["id"])
                        touched.add(r["id"])
        for rid in sorted(touched):
            if self._rec(rid):
                self._refill(rid)
                self._settle(rid)
        return len(touched)

    def _refill(self, rid):
        """A record's artist/label/catno/title again from its items' reads (after an item went)."""
        self.store.q("UPDATE records SET artist=NULL, label=NULL, catno=NULL, title=NULL WHERE id=? AND edited=0", rid)
        for i in self.store.q("SELECT * FROM items WHERE record_id=? AND status='read' ORDER BY id", rid):
            got = json.loads(i["read"] or "{}")
            self.store.q("UPDATE records SET artist=COALESCE(artist, ?), label=COALESCE(label, ?), catno=COALESCE(catno, ?), "
                         "title=COALESCE(title, ?) WHERE id=? AND edited=0", got.get("artist"), got.get("label"),
                         got.get("catno"), got.get("title") if i["type"] == "cover" else None, rid)

    def regroup(self):
        """Pair what's still open, once (after an upgrade that pairs more): each record's first read item."""
        for r in self.store.q("SELECT id FROM records WHERE status='open' AND edited=0 AND review IS NULL ORDER BY id"):
            if self.store.one("SELECT 1 FROM records WHERE id=?", r["id"]):
                it = self.store.one("SELECT id FROM items WHERE record_id=? AND status='read' ORDER BY id LIMIT 1", r["id"])
                if it:
                    self._pair(it["id"])

    def _sides(self, rid):
        """Side letters for a record's labels: as read; else from the catalog number's last letter; else in order."""
        items = self.store.q("SELECT * FROM items WHERE record_id=? AND type='label' ORDER BY id", rid)
        if len(items) < 2:
            return
        used = set()
        for it in items:
            s = it["side"]
            if not s:
                cat = json.loads(it["read"] or "{}").get("catno") or ""
                m = re.search(r"\d\s*-?\s*([ABab])\s*$", cat)
                s = m.group(1).upper() if m else None
            if s in used:
                s = None
            if s:
                used.add(s)
            self.store.q("UPDATE items SET side=? WHERE id=?", s, it["id"])
        for it in self.store.q("SELECT * FROM items WHERE record_id=? AND type='label' AND side IS NULL ORDER BY id", rid):
            s = next(x for x in "ABCDEFGH" if x not in used)
            used.add(s)
            self.store.q("UPDATE items SET side=? WHERE id=?", s, it["id"])

    def _settle(self, rid):
        """A record is 'reading' while any of its items is; then open."""
        busy = self.store.one("SELECT COUNT(*) n FROM items WHERE record_id=? AND status='reading'", rid)["n"]
        self.store.q("UPDATE records SET status=? WHERE id=? AND status IN ('open','reading')", "reading" if busy else "open", rid)
        if not busy:
            self._sides(rid)
            self._lookup(rid)

    # ---------- lookups: the catalog finds what was read (decision 73) ----------
    def lookup_body(self, r):
        """What the catalog's lookupRecord is asked (None: nothing read to look up by yet)."""
        items = self.store.q("SELECT * FROM items WHERE record_id=? ORDER BY side IS NULL, side, id", r["id"])
        if any(i["status"] == "reading" for i in items):
            return None
        b = {"for": f"review:{r['review']}" if r["review"] else f"intake:{r['id']}", "intake": r["id"], "kind": r["kind"]}
        if r["review"]:
            b["item"] = r["review"]
        for k in ("artist", "title", "label", "catno"):
            if r[k]:
                b[k] = r[k]
        songs = [i["title"] for i in items if i["type"] == "label" and i["title"] and r["kind"] != "LP"]
        if r["kind"] != "LP":                            # a 7" picture sleeve's title is a song (often both sides')
            for i in items:
                t = json.loads(i["read"] or "{}").get("title") if i["type"] == "cover" else None
                songs += [x.strip() for x in re.split(r"\s+/\s+", t or "") if x.strip() and x.strip() not in songs]
        if songs:
            b["songs"] = songs[:8]
        nums = []
        for i in items:
            got = json.loads(i["read"] or "{}")
            nums += [got[k][:100] for k in ("catno", "matrix") if got.get(k) and got[k][:100] not in nums]
        if nums:
            b["numbers"] = nums[:8]
        face = next((i for i in items if i["type"] == "cover"), None) or next((i for i in items if i["side"] == "A"), None) \
            or (items[0] if items else None)
        if face is not None and face["crop"]:
            b["photo"] = {"file": face["crop"]}
        if not (r["review"] or songs or any(r[k] for k in ("artist", "title", "catno"))):
            return None
        return b

    def _lookup(self, rid):
        """Ask the catalog to look the record up, when what it would be looked up by changed since the last time."""
        r = self._rec(rid)
        if self.lookup is None or r is None or r["status"] != "open":
            return
        b = self.lookup_body(r)
        sig = json.dumps(b, sort_keys=True) if b else None
        if b is None or sig == r["looked"]:
            return
        try:
            code, out = self.lookup(b)
        except Exception as e:                            # the catalog down: the card offers the old File button
            print(f"intake: lookup for record {rid}: {type(e).__name__}: {e}", flush=True)
            return
        if code in (202, 409):                            # 409: nothing to look up by, or the catalog's lookups are off
            self.store.q("UPDATE records SET looked=? WHERE id=?", sig, rid)
        else:
            print(f"intake: lookup for record {rid}: {code} {(out or {}).get('error')}", flush=True)

    def _drop_item(self, iid):
        it = self.store.one("SELECT * FROM items WHERE id=?", iid)
        if it and it["crop"]:
            (self.dir / "crops" / it["crop"]).unlink(missing_ok=True)
        self.store.q("DELETE FROM items WHERE id=?", iid)
        if it and not self.store.one("SELECT 1 FROM items WHERE record_id=?", it["record_id"]):
            self._drop_record(it["record_id"])

    def _drop_record(self, rid, into=None):
        """A record goes, with the tracks typed for it; merged into another, those go with it (the other's own kept
        if it has some). Ids are never reused (AUTOINCREMENT), so nothing of it can turn up on a later record."""
        with self.store.lock:
            if into is not None:
                self.store.q("INSERT OR IGNORE INTO typed (record_id, sides) SELECT ?, sides FROM typed WHERE record_id=?",
                             into, rid)
            self.store.q("DELETE FROM typed WHERE record_id=?", rid)
            self.store.q("DELETE FROM records WHERE id=?", rid)

    # ---------- documents ----------
    def record_doc(self, r):
        items = self.store.q("SELECT * FROM items WHERE record_id=? ORDER BY side IS NULL, side, id", r["id"])
        sides = []
        for it in items:
            s = {"item": it["id"], "photo": it["photo_id"], "type": it["type"], "status": it["status"], "rotation": it["rotation"]}
            for k in ("side", "title", "crop", "error"):
                if it[k]:
                    s[k] = it[k]
            if it["read"]:
                s["read"] = json.loads(it["read"])
            sides.append(s)
        out = {"id": r["id"], "status": r["status"], "kind": r["kind"], "at": r["at"], "sides": sides}
        for k in ("artist", "title", "label", "catno", "shelf", "error", "filed_at", "review"):
            if r[k]:
                out[k] = r[k]
        if r["result"]:
            out["result"] = json.loads(r["result"])
        typed = self._typed(r["id"])
        if typed:
            out["tracks"] = typed
        return out

    def _typed(self, rid):
        """Each side's tracks as you typed them (api#/$defs/manual_side), or []."""
        row = self.store.one("SELECT sides FROM typed WHERE record_id=?", rid)
        return json.loads(row["sides"]) if row else []

    def _rec(self, rid):
        return self.store.one("SELECT * FROM records WHERE id=?", int(rid)) if str(rid).isdigit() else None

    def _item(self, iid):
        return self.store.one("SELECT * FROM items WHERE id=?", int(iid)) if str(iid).isdigit() else None

    # ---------- operations ----------
    def uploadIntakePhoto(self, data, ctype=None, review=None, **_):
        from PIL import Image, ImageOps, UnidentifiedImageError
        if not data:
            return err(422, "send the photo as the request body")
        try:
            img = Image.open(io.BytesIO(data))               # the header only: nothing decoded yet
            w, h = img.size
            if w * h > MAX_PIXELS:
                return err(413, f"that photo is {w}x{h} pixels; photos up to {MAX_PIXELS // 1_000_000} megapixels")
            img.draft("RGB", (PHOTO_MAX, PHOTO_MAX))         # a JPEG decodes at a reduced scale when it's bigger
            img = ImageOps.exif_transpose(img).convert("RGB")
        except Image.DecompressionBombError as e:
            return err(413, f"that photo is too big to open: {e}")
        except (UnidentifiedImageError, OSError, ValueError) as e:
            return err(415, f"not a photo this can read (JPEG, PNG or WebP): {e}")
        if review is not None and not re.fullmatch(r"[A-Za-z0-9:._-]{1,200}", review):
            return err(422, "review: a Review item id")
        img.thumbnail((PHOTO_MAX, PHOTO_MAX), Image.LANCZOS)
        pid = self.store.ins("INSERT INTO photos (at, status, review) VALUES (?, 'queued', ?)", now_iso(), review or None)
        name = f"{pid}.jpg"
        img.save(self.dir / "photos" / name, "JPEG", quality=90)
        self.store.q("UPDATE photos SET file=? WHERE id=?", name, pid)
        self.jobs.put(("photo", pid))
        return 202, {"photo_id": pid, "status": "queued", "reader": self.reader.name}

    def listIntake(self, **_):
        day = datetime.fromtimestamp(self.clock() - 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        week = datetime.fromtimestamp(self.clock() - 7 * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        photos = [{"id": p["id"], "at": p["at"], "status": p["status"], **({"found": p["found"]} if p["found"] is not None else {}),
                   **({"error": p["error"]} if p["error"] else {}), **({"review": p["review"]} if p["review"] else {})}
                  for p in self.store.q("SELECT * FROM photos WHERE status<>'read' OR at>=? ORDER BY id DESC LIMIT 50", day)]
        open_ = self.store.q("SELECT * FROM records WHERE status IN ('reading','open') ORDER BY id")
        done = self.store.q("SELECT * FROM records WHERE status='filed' AND filed_at>=? ORDER BY filed_at DESC LIMIT 100", week)
        return 200, {"reader": self.reader.name, "photos": photos, "records": [self.record_doc(r) for r in list(open_) + list(done)]}

    def getIntakeCrop(self, file, **_):
        if not re.fullmatch(r"[0-9]+-r[0-9]{1,3}\.jpg", file or ""):
            return err(404, "no such crop")
        p = self.dir / "crops" / file
        if not p.exists():
            return err(404, "no such crop")
        return 200, (p.read_bytes(), "image/jpeg")

    def _apply(self, r, body):
        sets, args = [], []
        for k in ("artist", "title", "label", "catno", "shelf", "kind"):
            if k in body:
                v = body[k].strip() if isinstance(body[k], str) else body[k]
                sets.append(f"{k}=?")
                args.append(v or None)
        if sets:
            self.store.q(f"UPDATE records SET {', '.join(sets)}, edited=1 WHERE id=?", *args, r["id"])
        if "tracks" in body:
            if body["tracks"]:
                self.store.q("INSERT OR REPLACE INTO typed (record_id, sides) VALUES (?, ?)", r["id"], json.dumps(body["tracks"]))
            else:
                self.store.q("DELETE FROM typed WHERE record_id=?", r["id"])
            self.store.q("UPDATE records SET edited=1 WHERE id=?", r["id"])
        for s in body.get("sides", []):
            it = self.store.one("SELECT * FROM items WHERE id=? AND record_id=?", s["item"], r["id"])
            if it is None:
                return err(409, f"item {s['item']} isn't part of record {r['id']}")
            self.store.q("UPDATE items SET side=COALESCE(?, side), title=COALESCE(?, title) WHERE id=?",
                         s.get("side"), (s.get("title") or "").strip() or None, it["id"])
            self.store.q("UPDATE records SET edited=1 WHERE id=?", r["id"])
        return None

    def updateIntake(self, id, body, **_):
        r = self._rec(id)
        if r is None or r["status"] == "dismissed":
            return err(404, f"no intake record {id}")
        if r["status"] == "filed":
            return err(409, "already filed: change it in the catalog now")
        if r["status"] == "filing":
            return err(409, "being filed right now")
        e = self._apply(r, body)
        if e:
            return e
        self._lookup(r["id"])                             # what it's looked up by may have changed
        return 200, self.record_doc(self._rec(id))

    def rotateIntakeItem(self, id, body, **_):
        it = self._item(id)
        if it is None:
            return err(404, f"no intake item {id}")
        self.store.q("UPDATE items SET rotation=? WHERE id=?", (it["rotation"] + body["by"]) % 360, it["id"])
        self._crop(it["id"])
        return 200, self.record_doc(self._rec(it["record_id"]))

    def readIntakeItem(self, id, **_):
        it = self._item(id)
        if it is None:
            return err(404, f"no intake item {id}")
        self.store.q("UPDATE items SET status='reading', title=NULL, side=NULL WHERE id=?", it["id"])
        self.store.q("UPDATE records SET status='reading' WHERE id=? AND status IN ('open','reading')", it["record_id"])
        alone = self.store.one("SELECT COUNT(*) n FROM items WHERE record_id=?", it["record_id"])["n"] == 1
        if alone:                                         # its only side: what was read from it before goes (not your edits)
            self.store.q("UPDATE records SET artist=NULL, label=NULL, catno=NULL, title=CASE WHEN kind='LP' THEN NULL ELSE title END "
                         "WHERE id=? AND edited=0", it["record_id"])
        self.jobs.put(("item", it["id"]))
        return 202, self.record_doc(self._rec(it["record_id"]))

    def mergeIntake(self, id, body, **_):
        r, o = self._rec(id), self._rec(body["with"])
        if r is None or o is None or r["id"] == o["id"]:
            return err(404, "merge two different intake records")
        if {"filed", "filing"} & {r["status"], o["status"]}:
            return err(409, "a filed record can't be merged")
        self.store.q("UPDATE items SET record_id=? WHERE record_id=?", r["id"], o["id"])
        self.store.q("UPDATE records SET artist=COALESCE(artist, ?), label=COALESCE(label, ?), catno=COALESCE(catno, ?), edited=1 WHERE id=?",
                     o["artist"], o["label"], o["catno"], r["id"])
        self._drop_record(o["id"], into=r["id"])
        self._sides(r["id"])
        self._settle(r["id"])
        return 200, self.record_doc(self._rec(r["id"]))

    def splitIntakeItem(self, id, **_):
        it = self._item(id)
        if it is None:
            return err(404, f"no intake item {id}")
        r = self._rec(it["record_id"])
        if self.store.one("SELECT COUNT(*) n FROM items WHERE record_id=?", r["id"])["n"] < 2:
            return err(409, "that's the record's only side")
        nid = self.store.ins("INSERT INTO records (at, status, kind, artist, label, edited) VALUES (?,?,?,?,?,1)",
                             now_iso(), "open" if it["status"] != "reading" else "reading", r["kind"], r["artist"], r["label"])
        self.store.q("UPDATE items SET record_id=?, side=NULL WHERE id=?", nid, it["id"])
        self.store.q("UPDATE records SET edited=1 WHERE id=?", r["id"])
        return 200, self.record_doc(self._rec(nid))

    def dismissIntake(self, id, **_):
        r = self._rec(id)
        if r is None or r["status"] == "dismissed":
            return err(404, f"no intake record {id}")
        if r["status"] == "filing":
            return err(409, "being filed right now")
        self.store.q("UPDATE records SET status='dismissed' WHERE id=? AND status<>'filing'", r["id"])
        return 200, self.record_doc(self._rec(id))

    def retryIntakePhoto(self, id, **_):
        p = self.store.one("SELECT * FROM photos WHERE id=?", int(id)) if str(id).isdigit() else None
        if p is None:
            return err(404, f"no photo {id}")
        self.store.q("UPDATE photos SET status='queued', error=NULL WHERE id=?", p["id"])
        self.jobs.put(("photo", p["id"]))
        return 202, {"photo_id": p["id"], "status": "queued", "reader": self.reader.name}

    def proposal(self, r, ref=None):
        """What the catalog is asked to add (proposeRecord), or (None, why not). ref = what it is, picked from its lookup."""
        items = self.store.q("SELECT * FROM items WHERE record_id=? ORDER BY side IS NULL, side, id", r["id"])
        if any(i["status"] == "reading" for i in items):
            return None, "still reading"
        picked = ref and ref != "printed"
        if not r["artist"] and not picked:
            return None, "say who the artist is first"
        sides = [{"side": i["side"] or "A", "title": i["title"]} for i in items if i["type"] == "label" and i["title"]]
        typed = self._typed(r["id"])
        if (r["kind"] in ("LP", '12"') or not sides) and not picked:
            if not r["title"] and not (typed and r["kind"] not in ("LP", '12"')):
                return None, "say what the album is called first" if r["kind"] == "LP" else "say what's on it first (a side's song)"
        if ref == "printed" and not sides and not typed:
            return None, "type each side's tracks first: a record can't be made from its sleeve alone"
        p = {"kind": r["kind"], "sides": sides, **({"artist": r["artist"]} if r["artist"] else {})}
        if typed:
            p["tracks"] = typed
        if ref:
            p["ref"] = ref
        if r["review"]:
            p["review"] = r["review"]
        for k in ("title", "label", "catno", "shelf"):
            if r[k]:
                p[k] = r[k]
        face = next((i for i in items if i["type"] == "cover"), None) or next((i for i in items if i["side"] == "A"), None) \
            or (items[0] if items else None)
        if face is not None and face["crop"]:
            p["photo"] = {"file": face["crop"]}
        return p, None

    def fileIntake(self, id, body=None, **_):
        """File the record with the catalog. It is claimed first (status 'filing', one atomic UPDATE), so two files of
        the same record at once make one catalog record: the second gets a 409. Any failure releases the claim."""
        r = self._rec(id)
        if r is None or r["status"] == "dismissed":
            return err(404, f"no intake record {id}")
        if r["status"] in ("filed", "filing"):
            return err(409, "already filed" if r["status"] == "filed" else "being filed right now")
        with self.store.lock:
            claimed = self.store.db.execute("UPDATE records SET status='filing' WHERE id=? AND status NOT IN "
                                            "('filed','filing','dismissed')", (r["id"],)).rowcount
        if claimed != 1:
            now = self._rec(id)
            return err(409, "already filed" if now and now["status"] == "filed" else "being filed right now")
        done, was = False, r["status"]
        try:
            body = dict(body or {})
            ref, played = body.pop("ref", None), body.pop("played_side", None)
            if body:
                e = self._apply(r, body)
                if e:
                    return e
                r = self._rec(id)
            p, why = self.proposal(r, ref)
            if p is not None and played and r["review"]:
                p["side"] = played
            if p is None:
                return err(409, why)
            if self.propose is None:
                return err(503, "no catalog to file with")
            code, out = self.propose(p)
            if code != 200:
                self.store.q("UPDATE records SET error=? WHERE id=?", (out or {}).get("error", f"catalog said {code}")[:300], r["id"])
                return code if code in (404, 409, 422, 502) else 502, {"error": (out or {}).get("error", f"the catalog said {code}")}
            self.store.q("UPDATE records SET status='filed', result=?, error=NULL, filed_at=? WHERE id=?", json.dumps(out),
                         now_iso(), r["id"])
            done = True
        finally:
            if not done:                                  # not filed: back to what it was, for another try
                self.store.q("UPDATE records SET status=? WHERE id=? AND status='filing'", was, r["id"])
        return 200, self.record_doc(self._rec(id))
