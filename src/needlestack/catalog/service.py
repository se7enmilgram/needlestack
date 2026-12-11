"""The catalog's operations (contracts/api/openapi.json, x-component = catalog) as plain methods: each takes the
request (path params, query, JSON body) and returns (status, body). The HTTP layer (server.py) only routes, checks
the admin token and validates bodies; everything here is testable without a socket.

Events go to web-api through an outbox in the catalog's own database, so a web-api restart loses nothing."""
from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

import needlestack.contracts as vc

from . import feed as feedmod
from .build import build_catalog
from .plays import plays_from_events
from .resolve import Resolver, to_record
from .sources import SourceError, parse_ref, ref_of, source_of
from .store import CatalogStore, Exists, NotFound, album_doc
from .text import main_artist, same, title_tier

COVER = re.compile(r"^[0-9a-f]{12}\.(jpg|png|webp)$")
CTYPE = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}
NOT_BUILT = {"undoRecord"}                                          # auto-commit undo: step 6


class Retry(Exception):
    """A delivery that failed for now (component down): keep it queued."""


def err(code, msg, details=None):
    return code, {"error": msg, **({"details": [str(d) for d in details]} if details else {})}


class CatalogService:
    def __init__(self, cfg, store=None, resolver=None, outbox_send=None, label_send=None, clock=time.time):
        self.cfg, self.clock = cfg, clock
        c = cfg["catalog"]
        self.store = store or CatalogStore(c["db"], clock=clock)
        self.covers = Path(c["covers"])
        self.resolver = resolver or Resolver(c, store=self.store, covers_dir=self.covers,
                                             discogs_token=os.environ.get("NEEDLESTACK_DISCOGS_TOKEN") or None)
        self.outbox_send = outbox_send
        self.label_send = label_send           # (play_id, record_choice) -> None; raises Retry to try again later
        self._lock = threading.RLock()
        self._doc = None

    # ---------- derived documents ----------
    def plays(self):
        return plays_from_events(self.store.feed_all(), {"albums": [album_doc(r) for r in self.store.list()]},
                                 tz=self.cfg["site"]["timezone"])

    def catalog(self):
        with self._lock:
            if self._doc is None:
                self._doc = build_catalog(self.store, self.plays())
            return self._doc

    def plays_changed(self):
        """Play stats are part of catalog.json: announce the new etag when they moved it."""
        with self._lock:
            old = self._doc["etag"] if self._doc else None
            self._doc = None
            doc = self.catalog()
            if doc["etag"] != old:
                self.emit("catalog.updated", {"count": doc["count"], "etag": doc["etag"]})

    # ---------- the feed ----------
    def on_event(self, ev):
        """One event from web-api's feed. -> True if play stats may have changed."""
        t, d = ev["type"], ev["data"]
        if t in feedmod.KEEP:
            self.store.feed_put(ev)
        if t == "play.ended" and d.get("status") == "pending" and not self.store.questions("open", d["play_id"]):
            evs = self.store.feed_play(d["play_id"])
            started = next((e["ts"] for e in evs if e["type"] == "play.started"), ev["ts"])
            if not any(e["type"] == "play.labelled" for e in evs):
                ntr = sum(e["type"] == "track.started" for e in evs)
                q = self.store.question_add("what_record", feedmod.prompt_for(started, ntr, d["duration_s"],
                                                                                self.cfg["site"]["timezone"]), d["play_id"])
                self.emit("question.asked", self.question_doc(q))
        if t == "play.labelled":
            for q in self.store.questions("open", d["play_id"]):       # the identifier named it after all
                try:
                    r = self.store.get(d["record_id"])
                    rec = {**self.ref(r), "side": d["side"]}
                except NotFound:
                    rec = None
                self.store.question_set(q["id"], "answered" if rec else "closed", rec)
                if rec:
                    self.emit("question.answered", {"question_id": q["id"], "answer": "record", "record": rec})
        return t in feedmod.PLAY_STATS

    @staticmethod
    def question_doc(q):
        return {"question_id": q["id"], "kind": q["kind"], "prompt": q["prompt"],
                **({"play_id": q["play_id"]} if q["play_id"] is not None else {})}

    def _changed(self, *events):
        """Record events, then catalog.updated with the new etag; all through the outbox."""
        with self._lock:
            self._doc = None
            doc = self.catalog()
            for typ, data in events:
                self.emit(typ, data)
            self.emit("catalog.updated", {"count": doc["count"], "etag": doc["etag"]})

    # ---------- outbox ----------
    def emit(self, typ, data):
        ev = {"v": 1, "type": typ, "source": "catalog", "data": data}
        vc.validate("api#/$defs/event_in", ev)
        self.store.outbox_put(ev)

    def flush(self):
        """Deliver queued events in order, then queued label calls; stop at the first failure (retried later).
        -> number delivered."""
        return self._flush_events() + self._flush_labels()

    def _flush_labels(self):
        n = 0
        for oid, play_id, body in self.store.label_peek() if self.label_send else []:
            try:
                self.label_send(play_id, body)
            except Retry:
                return n
            except Exception as e:                          # the identifier refused it (no such play, ...): drop it
                print(f"catalog: label play {play_id} refused: {e}", flush=True)
            self.store.label_done(oid)
            n += 1
        return n

    def _flush_events(self):
        if self.outbox_send is None:
            return 0
        n = 0
        for oid, ev in self.store.outbox_peek():
            try:
                self.outbox_send(ev)
            except Exception:                  # web-api down / refused: keep it, try again later
                return n
            self.store.outbox_done(oid)
            n += 1
        return n

    # ---------- helpers ----------
    @staticmethod
    def ref(r):
        return {"record_id": r["id"], "artist": r["artist"], "title": r["title"]}

    def _same_album(self, draft):
        """An owned record that is this album under another id (added once by link, once by name / import)."""
        for r in self.store.list():
            if r["id"] == draft.get("id") or (draft.get("release") and r.get("release") == draft["release"]):
                return r
            if title_tier(r["title"], draft["title"]) == 2 and same(main_artist(r["artist"]), main_artist(draft["artist"])):
                return r
        return None

    def _add_resolved(self, res, **extra):
        rec = to_record(res, **extra)
        r = self.store.add(rec)
        return r

    # ---------- operations ----------
    def getCatalog(self, **_):
        return 200, self.catalog()

    def getPlays(self, **_):
        return 200, self.plays()

    def addRecord(self, body, **_):
        res = self.resolver.resolve(body)
        if res["status"] == "notfound":
            return err(404, "no record found by that name", res["notes"])
        if res["status"] == "error":
            return err(502, res["reason"], res["notes"])
        d = res["draft"]
        if res["status"] == "review":
            link = d.get("musicbrainz") or d.get("url") or d["id"]
            return err(409, f"found {d['artist']} - {d['title']}, but {res['reason']}",
                       [f"to add it anyway: needlestack add {link}"])
        have = self._same_album(d)
        if have:
            return err(409, f"already in the catalog as {have['id']}", [f"{have['artist']} - {have['title']}"])
        try:
            r = self._add_resolved(res)
        except vc.ContractError as e:
            return err(422, "the source's data doesn't fit the catalog", e.errors)
        self._changed(("record.added", self.ref(r)))
        return 201, self.ref(r)

    def _import(self, refs):
        added, skipped, unresolved, new = 0, 0, [], []
        for ref in refs:
            if self.store.find_release(ref) or self.store.exists(ref):
                skipped += 1
                continue
            res = self.resolver.resolve({"ref": ref})
            if res["status"] != "found":
                unresolved.append(f"{ref}: {res['reason'] or res['status']}")
                continue
            if self._same_album(res["draft"]):
                skipped += 1
                continue
            try:
                r = self._add_resolved(res)
            except vc.ContractError as e:
                unresolved.append(f"{ref}: {e.errors[0]}")
                continue
            added += 1
            new.append(("record.added", self.ref(r)))
        if new:
            self._changed(*new)
        return 200, {"added": added, "skipped": skipped, "unresolved": unresolved}

    def importDiscogs(self, body, **_):
        src = self.resolver.sources["discogs"]
        try:
            refs = list(src.collection(body["username"]))
        except SourceError as e:
            return err(404 if "no public collection" in str(e) else 502, str(e))
        return self._import(refs)

    def importMusicbrainz(self, body, **_):
        cid = body["collection"].rstrip("/").rsplit("/", 1)[-1]
        try:
            refs = list(self.resolver.sources["musicbrainz"].collection(cid))
        except SourceError as e:
            return err(502, str(e))
        if not refs:
            return err(404, f"collection {cid} is empty or not public")
        return self._import(refs)

    def getRecord(self, id, **_):
        try:
            r = self.store.get(id)
        except NotFound:
            return err(404, f"no record {id}")
        if r["status"] != "confirmed":
            return err(404, f"{id} is a {r['status']}, not in the catalog")
        return 200, album_doc(r, self.plays()["records"].get(id))

    def updateRecord(self, id, body, **_):
        try:
            r = self.store.get(id)
        except NotFound:
            return err(404, f"no record {id}")
        fields, tracks = dict(body), None
        if "release" in fields and fields["release"] != r.get("release"):
            kind, rid = parse_ref(fields["release"])
            try:
                d = self.resolver.sources[source_of(kind)].draft(ref_of(kind, rid))
            except SourceError as e:
                return err(502, str(e))
            if d["id"] != r["id"] and not (title_tier(d["title"], r["title"]) == 2 and same(main_artist(d["artist"]), main_artist(r["artist"]))):
                return err(409, f"{fields['release']} is {d['artist']} - {d['title']}, a different album")
            tracks = d["tracks"]
        try:
            r = self.store.update(id, tracks=tracks, **fields)
        except vc.ContractError as e:
            return err(422, "that change doesn't fit the catalog", e.errors)
        self._changed()
        return 200, album_doc(r, self.plays()["records"].get(id))

    def deleteRecord(self, id, **_):
        try:
            gone = self.store.delete(id)
        except NotFound:
            return err(404, f"no record {id}")
        self._changed(("record.removed", gone))
        return 200, gone

    def listCandidates(self, **_):
        cands = [{"id": r["id"], "artist": r["artist"], "title": r["title"], "status": "candidate",
                  "evidence": r["evidence"], "heard": r["heard"], **({"first_heard": r["first_heard"]} if r["first_heard"] else {})}
                 for r in self.store.list("candidate")]
        return 200, {"candidates": cands}

    def _candidate(self, id):
        try:
            r = self.store.get(id)
        except NotFound:
            return None, err(404, f"no candidate {id}")
        if r["status"] != "candidate":
            return None, err(409, f"{id} is {r['status']}, not a candidate")
        return r, None

    def confirmCandidate(self, id, **_):
        r, e = self._candidate(id)
        if e:
            return e
        try:
            r = self.store.set_status(id, "confirmed")
        except vc.ContractError as ex:
            return err(409, "the candidate doesn't fit the catalog yet", ex.errors)
        self._changed(("record.added", self.ref(r)))
        return 200, self.ref(r)

    def rejectCandidate(self, id, **_):
        r, e = self._candidate(id)
        if e:
            return e
        self.store.set_status(id, "rejected")
        return 200, self.ref(r)

    def listQuestions(self, **_):
        return 200, {"questions": [self.question_doc(q) for q in self.store.questions("open")]}

    def answerQuestion(self, id, body, **_):
        try:
            q = self.store.question(id)
        except NotFound:
            return err(404, f"no question {id}")
        if q["status"] != "open":
            return err(409, f"{id} is already {q['status']}")
        a = body["answer"]
        if a == "undo":
            return err(409, "undo answers questions about automatic commits; this one asks what was playing")
        if a in ("guest", "skip"):
            self.store.question_set(id, "answered", {"answer": a})
            self.emit("question.answered", {"question_id": id, "answer": a})
            return 200, {"question_id": id, "answer": a}
        choice = body["record"]
        side = choice.get("side", "A")
        added = None
        if "record_id" in choice:
            try:
                r = self.store.get(choice["record_id"])
            except NotFound:
                return err(404, f"no record {choice['record_id']}")
        else:
            r, added = self._record_for_answer(choice["artist"], choice["title"], q, side)
            if r is None:
                return added
        rec = {**self.ref(r), "side": side}
        self.store.question_set(id, "answered", rec)
        out = {"question_id": id, "answer": "record", "record": rec}
        self._changed(*([("record.added", self.ref(r))] if added else []), ("question.answered", out))
        if q["play_id"] is not None:
            self.store.label_put(q["play_id"], {"record_id": r["id"], "side": side})
        return 200, out

    def _record_for_answer(self, artist, title, q, side):
        """The zero-setup path: an owned record by that name, else one added by name, else (offline / unknown) a
        local: record whose tracks come from the play's gaps. -> (record, added?) or (None, error response)."""
        probe = {"id": "", "artist": artist, "title": title}
        have = self._same_album(probe)
        if have:
            return have, False
        res = self.resolver.resolve({"artist": artist, "title": title})
        if res["status"] in ("found", "review"):                   # a person said so: trust the name
            d = res["draft"]
            have = self._same_album(d)
            if have:
                return have, False
            try:
                return self._add_resolved(res), True
            except vc.ContractError:
                pass
        tracks = feedmod.local_tracks(self.store.feed_play(q["play_id"]) if q["play_id"] is not None else [], side)
        try:
            return self.store.add({"id": self.store.next_local_id(), "artist": artist, "title": title, "tracks": tracks}), True
        except vc.ContractError as e:
            return None, err(422, "couldn't make a record of that answer", e.errors)

    def getCover(self, file, **_):
        if not COVER.match(file or ""):
            return err(404, "no such cover")
        p = self.covers / file
        if not p.is_file():
            return err(404, "no such cover")
        return 200, (p.read_bytes(), CTYPE[file.rsplit(".", 1)[1]])
