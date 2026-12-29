"""The fingerprint store's operations (docs/prints.md): each returns (HTTP status, body)."""
from __future__ import annotations

import json
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import needlestack.contracts as vc
from needlestack.identifier.titles import artist_key, hit, key, keys as title_keys

from .store import PrintStore, Refused

CATALOG_TTL_S = 60
MISSING_FETCHES = 2          # a record gone from this many catalog fetches in a row is detached (not one: a hiccup)


def err(code, msg):
    return code, {"error": msg}


def http_catalog(base, timeout=10):
    def fetch():
        with urllib.request.urlopen(base.rstrip("/") + "/catalog.json", timeout=timeout) as r:
            return json.load(r)
    return fetch


class PrintsService:
    def __init__(self, cfg, store=None, catalog_fetch=None, add_record=None, outbox_send=None, clock=time.time):
        p = cfg["prints"]
        self.cfg, self.clock = cfg, clock
        if store is None:
            Path(p["data"]).mkdir(parents=True, exist_ok=True)
            store = PrintStore(Path(p["data"]) / "prints.sqlite3", engine=p["engine"], keep=p["keep_per_side"],
                               retain_days=p["retain_days"], pending_days=p["pending_days"], clock=clock,
                               events=p["events"], speed_prior=p["speed_prior"], speed_prior_min=p["speed_prior_min"],
                               speed_prior_share=p["speed_prior_share"], segment_s=p["segment_s"])
        self.store = store
        self.catalog_fetch = catalog_fetch or http_catalog(cfg["urls"]["catalog"])
        self.add_record = add_record          # body -> (status, record_ref): the catalog's addRecord
        self.outbox_send = outbox_send
        self._cat = {"at": None, "albums": None, "error": None}
        self._missing = {}

    # ---------- the catalog ----------
    def albums(self, fresh=False):
        c = self._cat
        if fresh or c["at"] is None or self.clock() - c["at"] >= CATALOG_TTL_S:
            try:
                c["albums"], c["error"] = self.catalog_fetch()["albums"], None
            except Exception as e:                       # keep the last good copy
                c["error"] = f"{type(e).__name__}: {e}"[:200]
            c["at"] = self.clock()
        return c["albums"] or []

    def record(self, record_id):
        rid = str(record_id)
        for fresh in (False, True):
            r = next((a for a in self.albums(fresh) if str(a.get("id")) == rid), None)
            if r is not None:
                return r
        return None

    def _by_name(self, artist, title):
        a, t = artist_key(artist), key(title)
        return next((r for r in self.albums() if key(r.get("title")) == t and a and a in key(r.get("artist"))), None)

    def _resolve(self, choice):
        """record_choice -> a catalog album (added to the catalog first when new), or Refused."""
        if "record_id" in choice:
            rec = self.record(choice["record_id"])
            if rec is None:
                raise Refused(404, f"{choice['record_id']} isn't in the catalog")
            return rec
        if "artist" in choice:
            rec = self._by_name(choice["artist"], choice["title"])
            body = {"artist": choice["artist"], "title": choice["title"]}
        else:
            ref = choice["ref"]
            rec = self.record(ref) if not ref.startswith("http") else None
            body = {"url": ref} if ref.startswith("https://") else None
        if rec is not None:
            return rec
        if body is None or self.add_record is None:
            raise Refused(409, "that record isn't in the catalog: answer through the catalog to add it")
        code, ref = self.add_record(body)
        if code >= 300:
            raise Refused(409, f"the catalog couldn't add it ({code}: {ref.get('error', '')})")
        rec = self.record(ref["record_id"])
        if rec is None:
            raise Refused(409, "the catalog added it, but it isn't in the catalog yet: try again")
        return rec

    # ---------- operations ----------
    def _do(self, fn, *a, **kw):
        try:
            out = fn(*a, **kw)
        except Refused as e:
            return err(e.code, str(e))
        return 200, out

    def openPlay(self, body):
        started = datetime.fromisoformat(body["started"].replace("Z", "+00:00")).timestamp()
        return self._do(self.store.open_play, body["key"], started, body["engine"])

    def addPrints(self, id, body):
        return self._do(self.store.add_prints, int(id), body["seq"], body["prints"])

    def closePlay(self, id, body):
        rec = self.record(body["record_id"]) if body.get("record_id") else None
        return self._do(self.store.close_play, int(id), body["duration_s"], body["marks"], rec, body.get("side"),
                        body.get("how"), body.get("reason"))

    def queryPrints(self, body):
        return self._do(self.store.query, body["prints"], body.get("record_id"), body.get("exclude_play"),
                        body.get("learn", True), body.get("min_rare"))

    def listPlays(self, status=None, record_id=None):
        return 200, self.store.list_plays(status, record_id=record_id)

    def labelPlay(self, id, body):
        try:
            rec = self._resolve(body)
            out = self.store.label_play(int(id), rec, body.get("side"))
        except Refused as e:
            return err(e.code, str(e))
        return 200, {"play_id": out["play_id"], "record_id": str(rec["id"]),
                     "side": out.get("side") or body.get("side") or "?1", "how": "manual"}

    def rejectPlay(self, id, body=None):
        return self._do(self.store.reject, int(id), (body or {}).get("reason"))

    def restorePlay(self, id):
        return self._do(self.store.restore, int(id))

    def joinPlays(self, id, body):
        """Later plays become part of play id (decision 82), which is then filed: under the record given, else the
        one it had, else left pending (attribute() files it once its songs fit a record)."""
        try:
            out = self.store.join(int(id), [int(x) for x in body["plays"]])
            if out.get("again"):
                p = next((x for x in self.store.list_plays(limit=100000)["plays"] if x["play_id"] == out["play_id"]), {})
                return 200, {"play_id": out["play_id"], "joined": out["joined"], "duration_s": out["duration_s"],
                             "status": p.get("status", "pending"),
                             **({"record_id": p["record_id"], "side": p["side"]} if p.get("record_id") else {})}
            choice = {k: body[k] for k in ("record_id",) if body.get(k)} or \
                ({"record_id": out["was"]["record_id"]} if out["was"] else None)
            res = {"play_id": out["play_id"], "joined": out["joined"], "duration_s": out["duration_s"], "status": "pending"}
            if choice:
                rec = self._resolve(choice)
                side = body.get("side") or (out["was"] or {}).get("side") if not body.get("record_id") else body.get("side")
                r = self.store.label_play(out["play_id"], rec, side)
                res.update(status=r["status"], record_id=str(rec["id"]))
                if r.get("side"):
                    res["side"] = r["side"]
        except Refused as e:
            return err(e.code, str(e))
        return 200, res

    def splitPlay(self, id, body):
        return self._do(self.store.split, int(id), body["at_s"])

    def getArchiveIndex(self):
        return 200, self.store.archive_index()

    def listSides(self, record_id):
        return 200, self.store.sides(record_id)

    def logIdentifications(self, body):
        return 200, self.store.log_ids(body["entries"])

    @property
    def backups(self):
        """The library's daily backup (decision 86): needlestack.backup, like every component that keeps data."""
        if getattr(self, "_backups", None) is None:
            from needlestack.backup import for_component
            p = self.cfg["prints"]
            self._backups = for_component("prints", p, p["data"], dbs=[("prints", str(Path(p["data"]) / "prints.sqlite3"))],
                                          before=self.store.flush_stats)
        return self._backups

    def backup(self):
        return self.backups.run()

    def record_for(self, marks):
        """The record a pending play's named songs belong to: most distinct titles on it (at least 2, or the only
        one named), a unique best; None when unsure (the prototype's rule)."""
        titles = {key(m["title"]): m["title"] for m in marks if m.get("title")}
        if not titles:
            return None
        need, scored = min(2, len(titles)), []
        for a in self.albums():
            ks = [title_keys(t.get("title")) for t in a.get("tracks") or []]
            n = sum(1 for t in titles.values() if any(hit(t, against=k) for k in ks))
            if n >= need:
                scored.append((n, a))
        if not scored:
            return None
        top = max(n for n, _ in scored)
        best = [a for n, a in scored if n == top]
        return best[0] if len(best) == 1 else None

    def join_runs(self):
        """Decision 82: pending plays, back to back, whose songs fit one side in order: joined into the first, then
        filed under that side, as attribute() files a single play. Plays set aside by hand are left alone.
        -> [(play id, [joined ids], record id, status)]."""
        from needlestack.identifier import joins
        with self.store.lock:
            rows = self.store.c.execute(
                "SELECT id, started, duration_s, marks FROM takes WHERE status = 'pending' AND side_id IS NULL "
                "AND joined_into IS NULL AND fp_count > 0 ORDER BY started").fetchall()
        iso = lambda ts: datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")   # noqa: E731
        plays = [{"take": str(r["id"]), "why": "waiting", "recorded": iso(r["started"]),
                  "ended": iso(r["started"] + (r["duration_s"] or 0.0)),
                  "marks": [{"t": m["t"], "title": m["title"], "artist": m.get("artist") or ""}
                            for m in json.loads(r["marks"] or "[]") if m.get("title")]} for r in rows]
        out = []
        for s in joins.suggest(plays, self.albums()):
            first, rest = int(s["takes"][0]), [int(x) for x in s["takes"][1:]]
            rec = self.record(s["record_id"])
            if rec is None:
                continue
            try:
                self.store.join(first, rest)
                r = self.store.label_play(first, rec, s["side"], how="attributed")
            except Refused:
                continue
            out.append((first, rest, s["record_id"], r["status"]))
        return out

    def attribute(self):
        """File pending plays whose record is now in the catalog. -> [(play id, record id, status)]."""
        out = []
        for pid, marks in self.store.unattributed():
            rec = self.record_for(marks)
            if rec is None:
                continue
            try:
                r = self.store.label_play(pid, rec, how="attributed")
            except Refused:
                continue
            out.append((pid, str(rec["id"]), r["status"]))
        return out

    def detachRecord(self, body):
        return self._do(self.store.detach, body["record_id"], body.get("reason") or "left the catalog")

    # ---------- background ----------
    def sweep(self):
        """Records with plays that left the catalog (MISSING_FETCHES fetches in a row): detach their plays."""
        albums = self.albums(fresh=True)
        if self._cat["error"] or not albums:
            return []
        have = {str(a.get("id")) for a in albums}
        stored = {r[0] for r in self.store.c.execute(
            "SELECT DISTINCT s.record_id FROM sides s JOIN takes k ON k.side_id = s.id "
            "AND k.status IN ('labelled', 'pending')")}
        gone = []
        for rid in stored - have:
            self._missing[rid] = self._missing.get(rid, 0) + 1
            if self._missing[rid] >= MISSING_FETCHES:
                self.store.detach(rid, "left the catalog")
                gone.append(rid)
                self._missing.pop(rid)
        for rid in list(self._missing):
            if rid in have:
                self._missing.pop(rid)
        return gone

    def flush(self):
        """Write what lookups taught (speeds, chances / wins); deliver queued events in order, stop at the first failure."""
        self.store.flush_stats()
        if self.outbox_send is None:
            return 0
        n = 0
        for oid, ev in self.store.outbox_peek():
            try:
                vc.validate("api#/$defs/event_in", ev)
            except vc.ContractError as e:                  # never block the queue on one bad event
                print(f"prints: dropping an event that breaks the contract: {e}", flush=True)
                self.store.outbox_done(oid)
                continue
            try:
                self.outbox_send(ev)
            except Exception:
                return n
            self.store.outbox_done(oid)
            n += 1
        return n
