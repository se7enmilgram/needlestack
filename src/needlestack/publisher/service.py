"""The publisher's work: catalog -> rules -> targets. No HTTP server here (``__main__`` serves the component)."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import rules
from .targets import make

RED_AFTER_S = 600       # the catalog unreadable this long: red


def http_get(url, headers=None, timeout=30):
    """-> (status, body bytes, headers dict)."""
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def http_purge(status_url, token, timeout=30):
    """Run another component's purge action (decision 79: the writer triggers it). -> its message."""
    req = urllib.request.Request(status_url.rstrip("/") + "/component/actions/purge", data=b"", method="POST",
                                 headers={"Authorization": f"Bearer {token}"} if token else {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r).get("message") or "purged"


SHIPPED_PAGE = Path(__file__).resolve().parent / "page"    # the reference page (docs/page.md), inside the package


def page_dir(page):
    """[publisher] page -> the directory to publish: "" = the page Needlestack ships, "none" = no page (each target
    keeps its own), else the directory named."""
    if page == "none":
        return None
    return Path(page).expanduser() if page else SHIPPED_PAGE


def page_files(page):
    """The page bundle: every file under the page directory (relative path, bytes); [] with page = "none"."""
    root = page_dir(page)
    if root is None:
        return []
    return [(str(p.relative_to(root)), p.read_bytes()) for p in sorted(root.rglob("*"))
            if p.is_file() and not any(part.startswith(".") for part in p.relative_to(root).parts)]


class Publisher:
    def __init__(self, cfg, targets=None, get=http_get, purge=None, clock=time.time, log=print):
        p = cfg["publisher"]
        self.cfg, self.p, self.get, self.clock, self.log = cfg, p, get, clock, log
        self.cat = cfg["urls"]["catalog"].rstrip("/")
        self.targets = targets if targets is not None else [make(t) for t in p["targets"]]
        self.purge = purge
        self.data = Path(p["data"])
        self.doc, self.tag = None, None                 # the catalog as last read, and its ETag
        self.read_error, self.read_error_since, self.read_at = None, None, None
        self.results = {}                               # target name -> (when, ok, text)
        self.last = None                                # (when, what, text) of the last run that did something
        st = self._state()
        self.published_at = st.get("published_at")
        self.published_etag = st.get("etag")

    # ---------- state ----------
    def _state(self):
        try:
            return json.loads((self.data / "state.json").read_text())
        except (OSError, ValueError):
            return {}

    def _save(self, doc):
        self.data.mkdir(parents=True, exist_ok=True)
        for name, body in (("published.json", doc), ("state.json", {"published_at": self.published_at,
                                                                     "etag": self.published_etag})):
            tmp = self.data / f".{name}.tmp"
            tmp.write_text(json.dumps(body, ensure_ascii=False))
            os.replace(tmp, self.data / name)

    def published(self):
        """What was last published: our copy, else the first target's catalog.json (a target published before)."""
        try:
            return json.loads((self.data / "published.json").read_text())
        except (OSError, ValueError):
            pass
        for t in self.targets:
            raw = t.read("catalog.json")
            if raw:
                if self.published_at is None:
                    self.published_at = t.mtime("catalog.json")
                try:
                    return json.loads(raw)
                except ValueError:
                    return None
        return None

    # ---------- the catalog ----------
    def read(self, fresh=False):
        """Ask the catalog (If-None-Match with the version we have). -> True if it changed."""
        hdrs = {"If-None-Match": self.tag} if self.tag and not fresh else {}
        try:
            st, body, h = self.get(self.cat + "/catalog.json", hdrs)
        except OSError as e:
            st, body, h = None, None, {}
            err = str(e)
        else:
            err = None if st in (200, 304) else f"answered {st}"
        if err:
            self.read_error = err[:200]
            self.read_error_since = self.read_error_since or self.clock()
            return False
        self.read_error, self.read_error_since, self.read_at = None, None, self.clock()
        if st == 304:
            return False
        self.doc, self.tag = json.loads(body), h.get("ETag")
        return True

    # ---------- a run ----------
    def step(self, force=False, dry=False):
        """-> (what, text). force: publish even if the catalog looks unchanged: every file on every target is checked
        and any that differs is rewritten (then committed and pushed for git)."""
        self.read(fresh=force or dry)
        cat = rules.private(self.doc, self.p["private_fields"]) if self.doc is not None else None
        if cat is None:
            return "unread", f"the catalog hasn't been read ({self.read_error or 'not yet'})"
        if not cat.get("albums"):
            return "refused", "the catalog is empty: refusing to publish it"
        old = self.published()
        age = self.clock() - self.published_at if self.published_at else 1e12
        what = "publish" if force else rules.decide(old, cat, age, self.p["play_refresh_h"] * 3600)
        if what in ("unchanged", "plays-later") and self._page_changed():
            what = "publish"                            # the page was edited: it goes out now
        covers = sorted({a["cover"] for a in cat["albums"] if _cover_ok(a.get("cover"))})
        if dry:
            before = {x["id"] for x in (old or {}).get("albums", [])}
            after = {x["id"] for x in cat["albums"]}
            missing = sum(1 for c in covers if any(not t.has(c) for t in self.targets))
            return what, (f"would {_say(what)}: {cat['count']} records ({len(after - before)} new, "
                          f"{len(before - after)} gone), {missing} cover(s) to copy; writes nothing")
        retry = any(not ok for _, ok, _ in self.results.values())
        if what in ("unchanged", "plays-later") and not retry:
            return what, "catalog unchanged" if what == "unchanged" else "only play data changed: served live by public"
        return self.publish(cat, covers, what)

    def _page_changed(self):
        page = page_files(self.p["page"])
        return any(t.read(rel) != data for t in self.targets for rel, data in page)

    def publish(self, cat, covers, what):
        body = (json.dumps(cat, indent=1, ensure_ascii=False) + "\n").encode()
        page = page_files(self.p["page"])
        msg = f"Catalog: {cat['count']} records" + (" (daily play refresh)" if what == "plays-refresh" else "")
        fetched, ok_all, wrote, covers_written = {}, True, [], 0
        for t in self.targets:
            try:
                for c in covers:                    # every one: a cover replaced in the catalog keeps its name
                    if c not in fetched:
                        st, raw, _ = self.get(f"{self.cat}/{c}", {})
                        if st != 200:
                            raise RuntimeError(f"cover {c}: the catalog answered {st}")
                        fetched[c] = raw
                    covers_written += t.write(c, fetched[c])     # written only if its bytes changed
                for rel, data in page:
                    t.write(rel, data)
                t.write("catalog.json", body)
                text = t.finish(msg)
                self.results[t.name] = (self.clock(), True, text)
                if text != "no changes":
                    wrote.append(t.name)
            except Exception as e:  # noqa: BLE001 - one target failing never stops the others
                ok_all = False
                self.results[t.name] = (self.clock(), False, f"{type(e).__name__}: {e}"[:300])
                self.log(f"publisher: {t.name}: {e}")
        if ok_all:
            self.published_at, self.published_etag = self.clock(), cat.get("etag")
            self._save(cat)
        purged = None
        if wrote and self.purge:
            try:
                purged = self.purge()
            except Exception as e:  # noqa: BLE001 - a purge never fails a publish (decision 79)
                purged = f"purge failed: {e}"
                self.log(f"publisher: {purged}")
        text = (f"published {cat['count']} records to {', '.join(wrote)}" if wrote else "nothing to change on the targets") + \
            (f" ({covers_written} cover(s) written)" if covers_written else "") + (f"; {purged}" if purged else "")
        if not ok_all:
            text += "; a target failed (retried on the next run)"
        self.last = (self.clock(), what, text)
        self.log(f"publisher: {text}")
        return what, text

    def run(self):
        while True:
            try:
                self.step()
            except Exception as e:  # noqa: BLE001
                self.log(f"publisher: run failed: {type(e).__name__}: {e}")
            time.sleep(self.p["every_s"])

    # ---------- status ----------
    def active(self):
        det = [("catalog", self.cat + (f": {self.read_error}" if self.read_error else ""),
                "yellow" if self.read_error else "green"),
               ("published", time.strftime("%Y-%m-%d %H:%M", time.localtime(self.published_at))
                if self.published_at else "not yet")]
        for t in self.targets:
            when, ok, text = self.results.get(t.name, (None, True, "not run yet"))
            det.append((t.name, text + (time.strftime(" (%H:%M)", time.localtime(when)) if when else ""),
                        "green" if ok else "yellow"))
        if self.last:
            det.append(("last change", self.last[2]))
        if self.read_error and self.clock() - (self.read_error_since or self.clock()) > RED_AFTER_S:
            return "red", f"the catalog can't be read ({self.read_error})", det
        bad = [n for n, (_, ok, _) in self.results.items() if not ok]
        if bad:
            return "yellow", f"publishing to {', '.join(bad)} is failing (retried every {self.p['every_s']:g} s)", det
        if self.doc is None:
            return "yellow", "starting: the catalog hasn't been read yet", det
        return "green", f"{self.doc.get('count', 0)} records published", det


def _cover_ok(c):
    return bool(c) and c.startswith("covers/") and "/" not in c[len("covers/"):] and ".." not in c


def _say(what):
    return {"publish": "publish", "plays-refresh": "publish (daily play refresh)", "unchanged": "do nothing (unchanged)",
            "plays-later": "wait (only play data changed)"}.get(what, what)
