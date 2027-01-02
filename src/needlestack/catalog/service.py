"""The catalog's operations (contracts/api/openapi.json, x-component = catalog) as plain methods: each takes the
request (path params, query, JSON body) and returns (status, body). The HTTP layer (server.py) only routes, checks
the admin token and validates bodies; everything here is testable without a socket.

Events go to web-api through an outbox in the catalog's own database, so a web-api restart loses nothing."""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import hashlib
import json

import os
import re
import threading
import time
from pathlib import Path

import needlestack.contracts as vc
from needlestack import durable, feeds

from . import commit as rules
from . import feed as feedmod
from . import manual
from . import rank
from .build import build_catalog
from .plays import plays_from_events
from .resolve import OFF, Resolver, to_record
from .sources import SourceError, parse_ref, ref_of, source_of
from .store import CatalogStore, Exists, NotFound, album_doc
from .text import main_artist, norm, same, title_tier

COVER = re.compile(r"^[0-9a-f]{12}\.(jpg|png|webp)$")
CTYPE = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}
NOT_BUILT = set()


class Retry(Exception):
    """A delivery that failed for now (component down): keep it queued."""


FLIP_GAP_S = 20 * 60          # the other side of a record: the play just before or after, this close (decision 73)
LOOKUP_KEEP_S = 7 * 86400     # finished lookups are listed this long
PRINTED = "printed"           # proposeRecord ref: make it from what's printed, don't look it up


def err(code, msg, details=None):
    return code, {"error": msg, **({"details": [str(d) for d in details]} if details else {})}



def _epoch(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def _iso_of(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


VARIOUS = "Various Artists"


def _album_named(heard, various):
    """The album the recognizer named most (full name, parentheses and all). For a compilation, the album named for
    the most different artists wins: one artist's own album is where only that song is from."""
    by = {}
    for title, artist, album, _ in heard:
        if not album:
            continue
        s = by.setdefault(norm(album), [0, set(), album])
        s[0] += 1
        s[1].add(norm(main_artist(artist or "")))
        if len(album) > len(s[2]):
            s[2] = album
    if not by:
        return None
    return max(by.values(), key=lambda s: ((len(s[1]) if various else 0), s[0], s[2]))[2]


def ref_url(ref):
    kind, _, rid = ref.partition(":")
    return {"rg": f"https://musicbrainz.org/release-group/{rid}", "mb": f"https://musicbrainz.org/release/{rid}",
            "discogs": f"https://www.discogs.com/release/{rid}", "discogs-master": f"https://www.discogs.com/master/{rid}"}.get(kind)


def ref_thumb(ref):
    kind, _, rid = ref.partition(":")
    return f"https://coverartarchive.org/release-group/{rid}/front-250" if kind == "rg" else None


def _match_lengths(mine, theirs):
    """{my track n: seconds} for my tracks a source track matches by title (or, with the same number of tracks and no
    title matches at all, by position)."""
    out = {}
    for t in mine:
        hit = next((x for x in theirs if x.get("len") and same(x.get("title") or "", t["title"])), None)
        if hit:
            out[t["n"]] = round(float(hit["len"]), 1)
    if not out and len(mine) == len(theirs):
        out = {t["n"]: round(float(x["len"]), 1) for t, x in zip(mine, theirs) if x.get("len")}
    return {n: s for n, s in out.items() if 10 <= s <= 3600}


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
        self._lookup_threads, self._lookup_gen = [], {}
        for k, v in self.store.kv_prefix("lookup:"):            # running when the catalog stopped: it never finished
            d = json.loads(v)
            if d.get("status") == "running":
                self.store.kv_set(k, json.dumps({**d, "status": "failed", "error": "interrupted (the catalog restarted): look it up again"}))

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
        self.catch_up()

    def catch_up(self):
        """Announce catalog.json if it isn't what was last announced. Run at start, it covers anything written to
        the database while the service was down (a migration, `import`, a restored backup)."""
        with self._lock:
            self._doc = None
            doc = self.catalog()
            if doc["etag"] != self.store.kv_get("announced_etag"):
                self._announce(doc)

    # ---------- the feed ----------
    def on_event(self, ev):
        """One event from web-api's feed. -> True if play stats may have changed."""
        t, d = ev["type"], ev["data"]
        if t in feedmod.KEEP:
            self.store.feed_put(ev)
        if t == "play.ended" and d.get("status") == "pending" and not any(    # asked once, even on a replayed feed
                q["status"] == "open" or q["kind"] == "what_record" for q in self.store.questions(None, d["play_id"])):
            evs = self.store.feed_play(d["play_id"])
            started = next((e["ts"] for e in evs if e["type"] == "play.started"), ev["ts"])
            if not any(e["type"] == "play.labelled" for e in evs):
                ntr = sum(e["type"] == "track.started" for e in evs)
                q = self.store.question_add("what_record", feedmod.prompt_for(started, ntr, d["duration_s"],
                                                                                self.cfg["site"]["timezone"]), d["play_id"])
                self.emit("question.asked", self.question_doc(q))
        if t == "track.identified" and d.get("method") == "recognizer":
            self.consider(d["play_id"])
        if t == "play.ended":
            self.consider_single(d["play_id"])
        if t == "play.labelled" and d.get("how") in ("recognizer", "attributed", "announced"):
            self._ask_which_side(d["play_id"], d["record_id"], d["side"])
        if t == "play.labelled":
            for q in self.store.questions("open", d["play_id"]):       # the identifier named it after all
                if q["kind"] != "what_record":
                    continue
                try:
                    r = self.store.get(d["record_id"])
                    rec = {**self.ref(r), "side": d["side"]}
                except NotFound:
                    rec = None
                self.store.question_set(q["id"], "answered" if rec else "closed", rec)
                if rec:
                    self.emit("question.answered", {"question_id": q["id"], "answer": "record", "record": rec})
        return t in feedmod.PLAY_STATS

    def question_doc(self, q):
        doc = {"question_id": q["id"], "kind": q["kind"], "prompt": q["prompt"],
               **({"play_id": q["play_id"]} if q["play_id"] is not None else {})}
        if q.get("record_id"):
            try:
                doc["candidates"] = [self.ref(self.store.get(q["record_id"]))]
            except NotFound:
                pass
        if q["kind"] == "which_side":
            doc["sides"] = json.loads(self.store.kv_get(f"which_side:{q['id']}", "[]"))
        return doc

    # ---------- automatic commits (opt-in) ----------
    def consider(self, play_id):
        """A recognizer named a song: does this play name a record that isn't in the catalog?"""
        heard = self.store.recognized(play_id)
        owned = {r["id"] for r in self.store.list()}
        if not heard or all(rid in owned for *_, rid in heard):
            return                                                    # every song already named a record you own
        titles = [h[0] for h in heard]
        artists = [main_artist(h[1]) for h in heard if h[1]]
        top = max(sorted(set(artists)), key=artists.count) if artists else ""
        various = len({norm(a) for a in artists}) >= 2 and artists.count(top) * 2 <= len(artists)
        artist = VARIOUS if various else top                         # no artist has most of the songs: a compilation
        if not artist or rules.owned_fit(self.store.list(), artist, titles):
            return                                                    # one of yours: the identifier attributes it
        albums = [re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", h[2] or "").strip() for h in heard]
        res = None
        album = _album_named(heard, various)
        if album:
            for title in dict.fromkeys([album, re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", album).strip()]):
                res = self.resolver.resolve({"artist": artist, "title": title}, heard=titles)
                if res["status"] in ("found", "review"):              # the full name first: "(Original Motion
                    break                                             # Picture Soundtrack)" is part of the title
        if (res is None or res["status"] not in ("found", "review")) and len(titles) > 1:
            res = self._better_fit(artist, titles, {"tracks": []}, various)      # no album named, or not found
        if res is None or res["status"] not in ("found", "review"):
            if len(titles) == 1:                                      # one song: whose record? (decision 50)
                alt, _ = self.resolver.release_with(artist, titles)
                if alt:
                    self._suggest(play_id, alt, titles, [f"{titles[0]} is on {alt['draft']['title']} (Discogs)"])
            return
        better = self._better_fit(artist, titles, res["draft"], various)
        if better:
            res = better
        d = res["draft"]
        try:
            existing = self.store.get(d["id"])
        except NotFound:
            existing = None
        if existing and existing["status"] in ("confirmed", "rejected"):
            return                                                    # owned already, or undone before: leave it
        c = self.cfg["catalog"]
        rule, evidence = rules.decide(c["commit_rule"], d, titles, albums, c["handful"])
        if not rule and not any(i is not None for i in rules.positions(d["tracks"], titles)):
            return                                                    # none of the songs heard is on it: not a guess
        if rule and res["status"] == "found":
            if existing:
                self.store.update(d["id"], tracks=d["tracks"])
                r = self.store.set_status(d["id"], "confirmed")
            else:
                r = self._add_resolved(res)
            self.store.mark_committed(r["id"], rule, play_id)
            q = self.store.question_add("confirm_record", f"Added {r['artist']} - {r['title']} automatically "
                                        f"({evidence[0]}). Right?", play_id, r["id"])
            self._changed(("record.committed", {**self.ref(r), "rule": rule, "evidence": evidence}),
                          ("question.asked", self.question_doc(q)))
        elif existing:
            self.store.set_candidate(d["id"], evidence, titles)
        else:
            self.store.add({**to_record(res), "evidence": evidence, "heard": titles,
                            "first_heard": self.store.feed_play(play_id)[0]["ts"]}, status="candidate")

    def _better_fit(self, artist, titles, draft, various=False):
        """Songs heard in order beat one song's album (decision 63). When the album the recognizer named doesn't carry
        every heard song in order (it named a compilation: the same recordings are on the original album), look for
        a record that carries more of them: Discogs by track, then the artist's MusicBrainz albums. -> resolve() | None."""
        from .resolve import in_order
        if len(titles) < 2 or various:
            return None
        have = in_order(rules.positions(draft["tracks"], titles))
        if have == len(titles):
            return None
        best, n = None, have
        for get in (lambda: self.resolver.release_with(artist, titles)[0], lambda: self.resolver.albums_with(artist, titles)):
            if n == len(titles):
                break
            res = get()
            if res and res.get("draft"):
                k = in_order(rules.positions(res["draft"]["tracks"], titles))
                if k > n:
                    best, n = res, k
        return best

    def _suggest(self, play_id, res, titles, evidence):
        """A candidate only, never committed: the owner confirms it."""
        d = res["draft"]
        try:
            existing = self.store.get(d["id"])
        except NotFound:
            existing = None
        if existing and existing["status"] in ("confirmed", "rejected"):
            return
        if existing:
            self.store.set_candidate(d["id"], evidence, titles)
        else:
            self.store.add({**to_record(res), "evidence": evidence, "heard": titles,
                            "first_heard": self.store.feed_play(play_id)[0]["ts"]}, status="candidate")

    # ---------- singles: both sides heard back to back (decision 49) ----------
    def _side_of_play(self, play_id):
        evs = self.store.feed_play(play_id)
        start = next((e for e in evs if e["type"] == "play.started"), None)
        end = next((e for e in evs if e["type"] == "play.ended"), None)
        if not start or not end:
            return None
        songs = []
        for e in evs:
            if e["type"] == "track.identified" and e["data"].get("method") == "recognizer":
                tr = e["data"]["track"]
                if not any(same(tr["title"], x[0]) for x in songs):
                    songs.append((tr["title"], tr.get("artist") or ""))
        return {"play_id": play_id, "start": _epoch(start["ts"]), "end": _epoch(end["ts"]), "secs": end["data"]["duration_s"],
                "tracks": sum(e["type"] == "track.started" for e in evs), "songs": songs,
                "labelled": any(e["type"] == "play.labelled" for e in evs)}

    @staticmethod
    def _single_side(p, max_s):
        """One side of a single: one song recognised, no gap between tracks, short (measured by the identifier)."""
        return p is not None and not p["labelled"] and len(p["songs"]) == 1 and p["tracks"] <= 1 and p["secs"] <= max_s

    def consider_single(self, play_id):
        """A play just ended. If it and the play before it are both one-song sides of the same artist's single, turned
        over within the flip window, they are that single: the source's if it has one with both songs, else a local:
        7" from what was heard (sides in play order). Same title on both sides = a vocal / instrumental single: the
        record is right, but which side each play was can't be heard from the title, so it is asked (which_side)."""
        c = self.cfg["catalog"]
        b = self._side_of_play(play_id)
        if not self._single_side(b, c["single_side_max_s"]):
            return
        prev = self.store.prev_play(play_id)
        a = self._side_of_play(prev) if prev is not None else None
        if not self._single_side(a, c["single_side_max_s"]) or b["start"] - a["end"] > c["flip_window_s"]:
            return
        (ta, aa), (tb, ab) = a["songs"][0], b["songs"][0]
        credited = (aa or ab).strip()                                 # the name on the record: "Kool & The Gang"
        artist = main_artist(credited)                                # for matching only: "Kool"
        if not artist or not same(main_artist(ab or aa), artist):
            return
        owned = self.store.list()
        if rules.owned_fit(owned, artist, [ta]) or rules.owned_fit(owned, artist, [tb]):
            return                                                    # sides of a record you own: not new
        twin = same(ta, tb)
        mins = round((a["secs"] + b["secs"]) / 60)
        evidence = [f"both sides of a single heard back to back: {ta}" + ("" if twin else f" / {tb}")
                    + f" ({mins} min{'; same title both sides' if twin else ''})"]
        res = self.resolver.resolve({"artist": artist, "title": ta}, heard=[ta] if twin else [ta, tb])
        d = res["draft"] if res["status"] == "found" else None
        if d and not all(any(same(t["title"], x) for t in d["tracks"]) for x in (ta, tb)):
            d = None                                                  # the source's record isn't this single
        if d is None:                                                 # a release carrying both songs (decision 50)
            alt, apart = self.resolver.release_with(artist, [ta] if twin else [ta, tb], single=True)
            if apart:
                return                                                # two different records, not one single
            if alt:
                res, d = alt, alt["draft"]
        if d:
            try:
                existing = self.store.get(d["id"])
            except NotFound:
                existing = None
            if existing and existing["status"] in ("confirmed", "rejected"):
                return
        sides = {}
        if d and not twin:
            for x in (ta, tb):
                i = next(i for i, t in enumerate(d["tracks"]) if same(t["title"], x))
                sides[x] = rules.side_of(d["tracks"][i]["n"]) or ("A" if x == ta else "B")
        else:
            sides = {ta: "A", tb: "B"} if not twin else {}
        if c["commit_rule"] == "never":
            rec = (to_record(res) if d else self._local_single(credited, ta, tb, twin))
            if d and existing:
                self.store.set_candidate(d["id"], evidence, [ta, tb])
            else:
                self.store.add({**rec, "evidence": evidence, "heard": [ta, tb] if not twin else [ta],
                                "first_heard": _iso_of(a["start"])}, status="candidate")
            return
        if d:
            if existing:
                self.store.update(d["id"], tracks=d["tracks"])
                r = self.store.set_status(d["id"], "confirmed")
            else:
                r = self._add_resolved(res)
        else:
            r = self.store.add(self._local_single(credited, ta, tb, twin))
        self.store.mark_committed(r["id"], "both_sides", play_id)
        q = self.store.question_add("confirm_record", f"Added {r['artist']} - {r['title']} automatically "
                                    f"({evidence[0]}). Right?", play_id, r["id"])
        evs = [("record.committed", {**self.ref(r), "rule": "both_sides", "evidence": evidence}),
               ("question.asked", self.question_doc(q))]
        if twin:
            for p_ in (a, b):
                q2 = self._which_side_question(p_["play_id"], r)
                if q2:
                    evs.append(("question.asked", self.question_doc(q2)))
        else:
            for p_, x in ((a, ta), (b, tb)):
                self.store.label_put(p_["play_id"], {"record_id": r["id"], "side": sides[x]})
        self._changed(*evs)

    def _local_single(self, artist, ta, tb, twin):
        return {"id": self.store.next_local_id(), "kind": '7"', "artist": artist, "title": ta if twin else f"{ta} / {tb}",
                "tracks": [{"n": "A", "title": ta}, {"n": "B", "title": f"{tb} (instrumental?)" if twin else tb}]}

    def _sides_with(self, r, title):
        """[(side, track title)] of every side of record r carrying a song called `title`."""
        out = []
        for t in r["tracks"]:
            s_ = rules.side_of(t["n"])
            if s_ and same(re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", t["title"]).strip() or t["title"], title) \
                    and all(x[0] != s_ for x in out):
                out.append((s_, t["title"]))
        return out

    def _which_side_question(self, play_id, r, title=None):
        """Ask which side a play was, when its song is on more than one side of r (and nobody asked yet)."""
        if any(q["kind"] == "which_side" for q in self.store.questions(None, play_id)):   # answered too: a replay
            return None
        if title is None:
            p_ = self._side_of_play(play_id)
            title = p_["songs"][0][0] if p_ and p_["songs"] else None
        opts = self._sides_with(r, re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", title or "").strip() or (title or ""))
        if len(opts) < 2:
            return None
        when = datetime.fromtimestamp(next((_epoch(e["ts"]) for e in self.store.feed_play(play_id)
                                            if e["type"] == "play.started"), 0), ZoneInfo(self.cfg["site"]["timezone"]))
        q = self.store.question_add("which_side", f"{r['artist']} - {r['title']}: which side was playing at "
                                    f"{when:%H:%M}? " + " or ".join(f"{s_} ({t})" for s_, t in opts), play_id, r["id"])
        self.store.kv_set(f"which_side:{q['id']}", json.dumps([{"side": s_, "title": t} for s_, t in opts]))
        return q

    def _ask_which_side(self, play_id, record_id, side):
        try:
            r = self.store.get(record_id)
        except NotFound:
            return
        q = self._which_side_question(play_id, r)
        if q:
            self.emit("question.asked", self.question_doc(q))

    def undoRecord(self, id, **_):
        try:
            r = self.store.get(id)
        except NotFound:
            return err(404, f"no record {id}")
        if not r.get("committed_rule") or r["status"] != "confirmed":
            return err(409, f"{id} wasn't committed automatically" if not r.get("committed_rule") else f"{id} is already {r['status']}")
        self.store.set_status(id, "rejected")                         # never committed again
        out = {"record_id": id, "artist": r["artist"], "title": r["title"]}
        evs = [("record.undone", out)]
        for q in self.store.questions("open"):
            if q.get("record_id") == id:
                self.store.question_set(q["id"], "answered", {"answer": "undo"})
                evs.append(("question.answered", {"question_id": q["id"], "answer": "undo"}))
        self._changed(*evs)
        return 200, out

    def _changed(self, *events):
        """Record events, then catalog.updated with the new etag; all through the outbox."""
        with self._lock:
            self._doc = None
            doc = self.catalog()
            for typ, data in events:
                self.emit(typ, data)
            self._announce(doc)

    def _announce(self, doc):
        self.emit("catalog.updated", {"count": doc["count"], "etag": doc["etag"]})
        self.store.kv_set("announced_etag", doc["etag"])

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
                self.store.get(body["record_id"])
            except NotFound:                                 # removed or replaced while the call waited
                print(f"catalog: label play {play_id} dropped: record {body['record_id']} is gone", flush=True)
                self.store.label_done(oid)
                continue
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

    # ---------- picking a record yourself (decision 61) ----------
    def _choice(self, body, keep=None, guest=False):
        """An answer naming a record by a source ref (picked from searchSources, or a pasted MusicBrainz / Discogs link):
        the record is added to the catalog first (or brought back, if it was a candidate or rejected), and the answer
        then names it by record_id. keep = the candidate being answered: picking it is the candidate's own path.
        guest = a guest's record: added (or brought back) as one, and one of your own records is refused.
        -> (body, None) | (None, error)."""
        ch = (body or {}).get("record") or {}
        if "ref" not in ch:
            return body, None
        try:
            parse_ref(ch["ref"])
        except ValueError as ex:
            return None, err(422, str(ex))
        if self.resolver.offline:
            return None, err(409, f"{OFF}: pick one of your records, or name it (artist and title)")
        res = self.resolver.resolve({"ref": ch["ref"]})
        if res["status"] == "notfound":
            return None, err(404, f"nothing found at {ch['ref']}", res["notes"])
        if res["status"] == "error":
            return None, err(502, res["reason"], res["notes"])
        d = res["draft"]
        try:
            have = self.store.get(d["id"])
        except NotFound:
            have = self._same_album(d)
        if guest and have and have["status"] == "confirmed" and have["id"] != keep and not have["visitor"]:
            return None, self._yours(have)
        extra = {"visitor": True} if guest else {}
        try:
            if have and have["status"] == "confirmed":
                r = have
            elif have and have["id"] == keep:
                r = have                                            # the candidate itself: answered as "it's mine"
            elif have:
                self.store.update(have["id"], tracks=d["tracks"] or None, **extra)
                r = self.store.set_status(have["id"], "confirmed")
                self._changed(("record.added", self.ref(r)))
            else:
                r = self._add_resolved(res, **extra)
                self._changed(("record.added", self.ref(r)))
        except vc.ContractError as ex:
            return None, err(422, "the source's data doesn't fit the catalog", ex.errors)
        pick = {"record_id": r["id"], **({"side": ch["side"]} if ch.get("side") else {})}
        return {**body, "record": pick}, None

    def searchSources(self, artist="", title="", **_):
        """Records by name from every lookup source (MusicBrainz release groups, Discogs masters), plus records you own
        by that artist, for picking one yourself."""
        artist, title = artist.strip(), title.strip()
        if not artist:
            return err(422, "say an artist (and an album title; blank = an album named after the artist)")
        title = title or artist
        a = main_artist(artist)
        mine = [{"ref": r["id"], "source": "catalog", "artist": r["artist"], "title": r["title"], "year": r.get("year"),
                 "type": r.get("kind"), "url": None, "thumb": r.get("cover"), "record_id": r["id"]}
                for r in self.store.list() if same(main_artist(r["artist"]), a)
                and (norm(a) not in ("various artists", "various") or set(norm(title).split()) <= set(norm(r["title"], keep_paren=True).split()))]
        out, notes = [], [f"{OFF}: only your records are searched"] if self.resolver.offline else []
        for n in self.resolver.lookups:
            try:
                src = self.resolver.sources[n]
                hits = src.search(artist, title, loose=True) if n == "musicbrainz" else src.search(artist, title)
            except SourceError as ex:
                notes.append(str(ex))
                continue
            for h in hits[:10]:
                owned = next((m["record_id"] for m in mine if m["record_id"] == h["ref"].replace("discogs-master:", "discogs:")), None)
                out.append({"ref": h["ref"], "source": n, "artist": h["artist"], "title": h["title"], "year": h.get("year"),
                            "type": " ".join([h.get("type") or "", *h.get("secondary", [])]).strip() or None,
                            "url": ref_url(h["ref"]), "thumb": h.get("thumb") or ref_thumb(h["ref"]), "record_id": owned})
        if not out and not notes:
            notes.append(f"nothing on {', '.join(self.resolver.lookups)} for {artist} - {title}: try another title, or paste a link")
        return 200, {"artist": artist, "title": title, "options": mine + out, "notes": notes}

    # ---------- track lengths (decision 61) ----------
    def _lengths_now(self, id):
        return {row["n"]: row["measured"] for row in self.store.db.execute("SELECT n, measured FROM tracks WHERE record_id = ?", (id,))}

    def _observed(self, r):
        """{track n: seconds} from plays that were one song start to end (one identified song, a clean ending): the
        median of those plays. An estimate: a needle dropped mid-song makes it short, so it's offered, never applied."""
        got = {}
        rows = self.store.db.execute("SELECT play_id, body FROM feed WHERE type = 'track.identified'").fetchall()
        by_play = {}
        for row in rows:
            by_play.setdefault(row["play_id"], []).append(json.loads(row["body"])["data"])
        for pid, ids in by_play.items():
            if len(ids) != 1 or not same(main_artist((ids[0].get("track") or {}).get("artist") or ""), main_artist(r["artist"])):
                continue
            t = next((t for t in r["tracks"] if same(t["title"], ids[0]["track"].get("title") or "")), None)
            if t is None:
                continue
            ended = next((e for e in self.store.feed_play(pid) if e["type"] == "play.ended"), None)
            if not ended or (ended["data"].get("quality") not in (None, "clean")):
                continue
            sec = float(ended["data"].get("duration_s") or 0)
            if 30 <= sec <= 1200:
                got.setdefault(t["n"], []).append(sec)
        import statistics
        return {n: round(statistics.median(v), 1) for n, v in got.items()}, {n: len(v) for n, v in got.items()}

    def _length_options(self, r):
        opts = []
        obs, count = self._observed(r)
        if obs:
            opts.append({"id": "plays", "kind": "observed", "label": "From your plays",
                         "detail": "plays that were just that song, start to end (median); approximate",
                         "lengths": obs, "counts": count})
        rg = r["id"][3:] if r["id"].startswith("rg:") else None
        if self.resolver.offline:
            return opts
        mb = self.resolver.sources.get("musicbrainz")
        if rg and mb:
            try:
                rels = mb.releases(rg)
            except SourceError:
                rels = []
            seen = set()
            for rel in rels:
                ts = [{"title": t.get("title") or (t.get("recording") or {}).get("title") or "", "len": (t.get("length") or 0) / 1000 or None,
                       "n": t.get("number")} for m in rel.get("media", []) for t in m.get("tracks", [])]
                ls = _match_lengths(r["tracks"], ts)
                key = tuple(sorted(ls.items()))
                if not ls or key in seen:
                    continue
                seen.add(key)
                fmt = ", ".join(sorted({m.get("format") or "?" for m in rel.get("media", [])}))
                opts.append({"id": f"mb:{rel['id']}", "kind": "public",
                             "label": f"MusicBrainz · {rel.get('date') or 'undated'} {rel.get('country') or ''} {fmt}".replace("  ", " ").strip(),
                             "detail": rel.get("title") or "", "url": ref_url(f"mb:{rel['id']}"), "lengths": ls})
                if len(opts) >= 12:
                    break
        dg = self.resolver.sources.get("discogs")
        refs = [x for x in (r["id"], r.get("release")) if x and x.startswith(("discogs:", "discogs-master:"))]
        if dg and getattr(dg, "token", None):
            for ref in dict.fromkeys(refs):
                try:
                    d = dg.draft(ref)
                except SourceError:
                    continue
                ls = _match_lengths(r["tracks"], d["tracks"])
                if ls:
                    opts.append({"id": ref, "kind": "public", "label": f"Discogs · {d.get('year') or ''} {d.get('title')}".strip(),
                                 "detail": "", "url": ref_url(ref), "lengths": ls})
        return opts

    def listLengthOptions(self, id, **_):
        try:
            r = self.store.get(id)
        except NotFound:
            return err(404, f"no record {id}")
        if r["status"] != "confirmed":
            return err(404, f"{id} is a {r['status']}, not in the catalog")
        m = self._lengths_now(id)
        tracks = [{"n": t["n"], "title": t["title"], "len": t.get("len"), "measured": bool(m.get(t["n"]))} for t in r["tracks"]]
        return 200, {"record_id": id, "artist": r["artist"], "title": r["title"], "tracks": tracks, "options": self._length_options(r)}

    def setLengths(self, id, body, **_):
        try:
            r = self.store.get(id)
        except NotFound:
            return err(404, f"no record {id}")
        if r["status"] != "confirmed":
            return err(404, f"{id} is a {r['status']}, not in the catalog")
        opt = next((o for o in self._length_options(r) if o["id"] == body["option"]), None)
        if opt is None:
            return err(404, f"no length option {body['option']} for {id} (see listLengthOptions)")
        replace = body.get("mode", "fill") == "replace"
        changed = self.store.set_lengths(id, opt["lengths"], measured=opt["kind"] == "observed", replace=replace)
        self._changed()
        r = self.store.get(id)
        return 200, {"record_id": id, "option": opt["id"], "mode": "replace" if replace else "fill", "changed": changed,
                     "record": album_doc(r, self.plays()["records"].get(id))}

    def _add_resolved(self, res, **extra):
        rec = to_record(res, **extra)
        r = self.store.add(rec)
        return r

    # ---------- operations ----------
    def getCatalog(self, **_):
        return 200, self.catalog()

    RECENT_SCAN = 2000      # the newest identifications looked at: plenty for the 50 shown after collapsing repeats

    def recent_tracks(self, limit=50):
        rows = self.store.db.execute("SELECT body FROM feed WHERE type = 'track.identified' ORDER BY n DESC LIMIT ?",
                                     (self.RECENT_SCAN,)).fetchall()
        tracks = feeds.recent_tracks([json.loads(r["body"]) for r in reversed(rows)], limit=limit)
        version = hashlib.sha1(json.dumps(tracks, sort_keys=True).encode()).hexdigest()[:16]
        return {"v": 1, "version": version, "tracks": tracks}

    def getRecentTracks(self, **_):
        return 200, self.recent_tracks()

    def getPlays(self, **_):
        return 200, self.plays()

    def addRecord(self, body, **_):
        if "sides" in body:
            return self._add_manual(body)
        if self.resolver.offline:
            return err(409, f"{OFF}: add it by hand (artist, title, kind and each side's tracks)",
                       ['needlestack add "ARTIST" "TITLE" --side A "Song 3:45" "Song" --side B "Song"'])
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

    def _add_manual(self, body):
        """A record typed by hand: made as you typed it, never looked up (local:N)."""
        probe = {"id": "", "artist": body["artist"].strip(), "title": body["title"].strip()}
        with self._lock:                  # the duplicate check and the add at once: two typed together make one
            have = self._same_album(probe)
            if have:
                return err(409, f"already in the catalog as {have['id']}", [f"{have['artist']} - {have['title']}"])
            try:
                rec = manual.record(body, self.store.next_local_id())
            except ValueError as e:
                return err(422, str(e))
            try:
                r = self.store.add({**rec, "evidence": ["added by hand"]})
            except Exists as e:
                return err(409, f"already in the catalog as {e.args[0]}")
            except vc.ContractError as e:
                return err(422, "that record doesn't fit the catalog", e.errors)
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
        if self.resolver.offline:
            return err(409, f"{OFF}: a collection can't be imported")
        src = self.resolver.sources["discogs"]
        try:
            refs = list(src.collection(body["username"]))
        except SourceError as e:
            return err(404 if "no public collection" in str(e) else 502, str(e))
        return self._import(refs)

    def importMusicbrainz(self, body, **_):
        if self.resolver.offline:
            return err(409, f"{OFF}: a collection can't be imported")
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
        lengths = fields.pop("lengths", None)
        sides = fields.pop("tracks", None)
        if sides is not None and "release" in fields:
            return err(422, "say a pressing (release) or the tracks, not both: a pressing brings its own track list")
        if sides is not None:
            try:
                new = manual.tracks(sides, fields.get("kind") or r["kind"])
            except ValueError as e:
                return err(422, str(e))
            tracks = self._with_sides(r, new)
        if "release" in fields and fields["release"] != r.get("release"):
            if self.resolver.offline:
                return err(409, f"{OFF}: a pressing's track list can't be read (change the tracks by hand)")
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
            if lengths and self.store.measure(id, lengths):
                r = self.store.get(id)
        except vc.ContractError as e:
            return err(422, "that change doesn't fit the catalog", e.errors)
        self._changed()
        return 200, album_doc(r, self.plays()["records"].get(id))

    def deleteRecord(self, id, **_):
        try:
            gone = self.store.delete(id)
        except NotFound:
            return err(404, f"no record {id}")
        self.sweep_questions()
        self._changed(("record.removed", gone))
        return 200, gone

    def sweep_questions(self):
        """Close questions about a record that is no longer in the catalog (removed, merged into another id, or back
        to a candidate): "Added X automatically. Right?" and "which side?" can't be answered about it. -> their ids."""
        closed = []
        for q in self.store.questions("open"):
            if q["kind"] not in ("confirm_record", "which_side") or not q.get("record_id"):
                continue
            try:
                ok = self.store.get(q["record_id"])["status"] == "confirmed"
            except NotFound:
                ok = False
            if not ok:
                self.store.question_set(q["id"], "closed", {"why": f"{q['record_id']} is no longer in the catalog"})
                closed.append(q["id"])
        return closed

    def listCandidates(self, **_):
        # a candidate stored without evidence (an import, a hand edit) still says so: one bad row must not make the
        # whole page invalid (the console refuses it) - 2026-12-20, local:1
        cands = [{"id": r["id"], "artist": r["artist"], "title": r["title"], "status": "candidate",
                  "evidence": r["evidence"] or ["no evidence recorded"], "heard": r["heard"],
                  **({"first_heard": r["first_heard"]} if r["first_heard"] else {})}
                 for r in self.store.list("candidate", order="heard")]
        return 200, {"candidates": cands}

    def sweep_candidates(self):
        """Candidates whose every heard song fits a record you own are plays of that record, not new records: one-song
        sides recorded before the record was owned, or carried over from an earlier install. Removes them."""
        owned, gone = self.store.list(), []
        for r in self.store.list("candidate"):
            if r.get("heard") and rules.owned_fit(owned, r["artist"], r["heard"]):
                self.store.delete(r["id"])
                gone.append(r["id"])
        return gone

    @staticmethod
    def tracks_from_heard(r):
        """A track list from the songs heard, for a candidate that has none: a single's sides are A, B, ...;
        other records are numbered without side letters (edit them later, or re-link the record to a source)."""
        heard = r.get("heard") or [r["title"]]
        single = r.get("kind") in ('7"', '10"') or len(heard) <= 2 and str(r["id"]).startswith("single:")
        return [{"n": (chr(65 + i) if single and i < 26 else str(i + 1)), "title": t} for i, t in enumerate(heard[:99])]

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
            if not r["tracks"]:
                self.store.update(id, tracks=self.tracks_from_heard(r))
            r = self.store.set_status(id, "confirmed")
        except vc.ContractError as ex:
            return err(409, "the candidate doesn't fit the catalog yet", ex.errors)
        self.sweep_candidates()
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
        guest = body.get("answer") == "guest" and "record" in body
        if guest and q["kind"] == "which_side":
            return err(409, "this asks which side of a record you named played: answer with the side; a guest answer "
                            "here takes no record")
        body, e = self._choice(body, keep=q["record_id"] if guest and q["kind"] == "confirm_record" else None, guest=guest)
        if e:
            return e
        a = body["answer"]
        if q["kind"] == "confirm_record":
            return self._confirm_answer(q, body)
        if q["kind"] == "which_side" and a == "record":
            ch = body["record"]
            sides = [x["side"] for x in json.loads(self.store.kv_get(f"which_side:{id}", "[]"))]
            if ch.get("record_id", q["record_id"]) != q["record_id"] or ch.get("side") not in sides:
                return err(409, f"answer with one of the sides asked about: {', '.join(sides)}")
        if a == "undo":
            return err(409, "undo answers questions about automatic commits; this one asks what was playing")
        if a == "skip" or (a == "guest" and not guest):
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
            if guest:
                if r["status"] == "confirmed" and not r["visitor"]:
                    return self._yours(r)
                if r["status"] != "confirmed":                      # heard, never added: it's the guest's record
                    try:
                        self.store.update(r["id"], visitor=True, **({} if r["tracks"] else {"tracks": self.tracks_from_heard(r)}))
                        r, added = self.store.set_status(r["id"], "confirmed"), True
                    except vc.ContractError as ex:
                        return err(409, "that record doesn't fit the catalog yet", ex.errors)
        else:
            r, added = self._record_for_answer(choice["artist"], choice["title"], q, side, visitor=guest)
            if r is None:
                return added
        if not added and q["kind"] == "what_record":
            r = self._side_from_play(r, q["play_id"], side)
        rec = {**self.ref(r), "side": side}
        self.store.question_set(id, "answered", {**rec, **({"answer": "guest"} if guest else {})})
        out = {"question_id": id, "answer": a, "record": rec}
        self._changed(*([("record.added", self.ref(r))] if added else []), ("question.answered", out))
        if q["play_id"] is not None:
            self.store.label_put(q["play_id"], {"record_id": r["id"], "side": side})
        return 200, out

    def _confirm_answer(self, q, body):
        """Answers to "Added X automatically. Right?": yes (record = it), undo, guest (a guest's record), skip."""
        a, rid = body["answer"], q["record_id"]
        if a == "undo":
            code, b = self.undoRecord(rid)                            # also answers this question
            return (200, {"question_id": q["id"], "answer": "undo"}) if code == 200 else (code, b)
        if a == "guest" and body.get("record") and not self._names(body["record"], rid):
            # a guest's record, but not the one added: undo the commit, then answer as "what was this?"
            ch = body["record"]
            try:
                mine = self.store.get(ch["record_id"]) if "record_id" in ch else self._same_album({"id": "", **ch})
            except NotFound:
                return err(404, f"no record {ch['record_id']}")
            if mine and mine["status"] == "confirmed" and not mine["visitor"]:
                return self._yours(mine)                              # refused before anything is undone
            self.store.question_set(q["id"], "closed")
            self.undoRecord(rid)
            q2 = self.store.question_add("what_record", q["prompt"], q["play_id"])
            return self.answerQuestion(q2["id"], body)
        if a in ("guest", "skip"):
            self.store.question_set(q["id"], "answered", {"answer": a})
            out = {"question_id": q["id"], "answer": a}
            if a == "guest":                                          # it's real, it's just not yours
                self.store.update(rid, visitor=True)
                self._changed(("question.answered", out))
            else:
                self.emit("question.answered", out)
            return 200, out
        ch = body["record"]
        r = self.store.get(rid)
        if self._names(ch, rid):
            rec = {**self.ref(r), **({"side": ch["side"]} if ch.get("side") else {})}
            self.store.question_set(q["id"], "answered", rec)
            out = {"question_id": q["id"], "answer": "record", "record": rec}
            self.emit("question.answered", out)
            return 200, out
        # it was something else: undo the commit, then answer as "what was this?"
        self.store.question_set(q["id"], "closed")
        self.undoRecord(rid)
        q2 = self.store.question_add("what_record", q["prompt"], q["play_id"])
        return self.answerQuestion(q2["id"], body)

    def _names(self, ch, rid):
        """Does this answer's record choice name record rid (by id, or by its artist and title)?"""
        r = self.store.get(rid)
        return ch.get("record_id", rid) == rid and ("artist" not in ch or (same(ch["artist"], r["artist"]) and same(ch["title"], r["title"])))

    def _with_sides(self, r, new):
        """r's tracks with the sides in `new` replaced; the other tracks keep their measured flags."""
        measured, typed = self._lengths_now(r["id"]), {id(t) for t in new}
        return [{**t, "measured": 0 if id(t) in typed else measured.get(t["n"], 0)} for t in manual.replace_sides(r["tracks"], new)]

    def _side_from_play(self, r, play_id, side):
        """A record you made by hand or from a play (local:N) that has nothing on `side` yet: that side's tracks come
        from this play's gaps, as the record's first side did. -> the record."""
        if not r["id"].startswith("local:") or play_id is None or any(rules.side_of(t["n"]) == side for t in r["tracks"]):
            return r
        new = feedmod.local_tracks(self.store.feed_play(play_id), side)
        try:
            return self.store.update(r["id"], tracks=self._with_sides(r, new))
        except vc.ContractError as e:                         # keep the answer; the side can be typed in later
            print(f"catalog: side {side} of {r['id']} from play {play_id}: {e}", flush=True)
            return r

    def _yours(self, r):
        return err(409, f"{r['artist']} - {r['title']} is one of your records ({r['id']}), not a guest's: answer with "
                        "the record to label the play with yours, or name the guest's record as a different one")

    def _record_for_answer(self, artist, title, q, side, visitor=False):
        """The zero-setup path: an owned record by that name, else one added by name, else (offline / unknown) a
        local: record whose tracks come from the play's gaps. visitor = a guest's record: added as one, and one of
        your own records by that name is refused. -> (record, added?) or (None, error response)."""
        def found(have):
            return (None, self._yours(have)) if visitor and not have["visitor"] else (have, False)
        extra = {"visitor": True} if visitor else {}
        probe = {"id": "", "artist": artist, "title": title}
        have = self._same_album(probe)
        if have:
            return found(have)
        res = self.resolver.resolve({"artist": artist, "title": title})
        if res["status"] in ("found", "review"):                   # a person said so: trust the name
            d = res["draft"]
            have = self._same_album(d)
            if have:
                return found(have)
            try:
                return self._add_resolved(res, **extra), True
            except vc.ContractError:
                pass
        tracks = feedmod.local_tracks(self.store.feed_play(q["play_id"]) if q["play_id"] is not None else [], side)
        with self._lock:                  # asked again at once (the lookup above took a while): one record
            have = self._same_album(probe)
            if have:
                return found(have)
            try:
                return self.store.add({"id": self.store.next_local_id(), "artist": artist, "title": title,
                                       "tracks": tracks, **extra}), True
            except vc.ContractError as e:
                return None, err(422, "couldn't make a record of that answer", e.errors)

    # ---------- review: one queue of "which record was that / is it yours" (decision 57) ----------
    def _play_evidence(self, play_id):
        """(heard, seconds, started ts) for a play: what a recognizer heard, and how long the play ran."""
        if play_id is None:
            return [], None, None
        evs = self.store.feed_play(play_id)
        end = next((e for e in evs if e["type"] == "play.ended"), None)
        start = next((e for e in evs if e["type"] == "play.started"), None)
        return (self.store.recognized(play_id), (end["data"].get("duration_s") if end else None),
                start["ts"] if start else None)

    def _review_pool(self):
        return [(r, True) for r in self.store.list()] + [(r, False) for r in self.store.list("candidate", order="heard")]

    def review_items(self):
        pool = self._review_pool()
        items = []
        for q in self.store.questions("open"):
            heard, secs, started = self._play_evidence(q["play_id"])
            doc = self.question_doc(q)
            it = {"id": q["id"], "kind": q["kind"], "prompt": q["prompt"],
                  **({"play_id": q["play_id"]} if q["play_id"] is not None else {}),
                  **({"when": started} if started else {}), "heard": [h[0] for h in heard],
                  **({"duration_s": secs} if secs else {})}
            sug = [q["record_id"]] if q.get("record_id") else []
            if q["kind"] == "which_side":
                it["sides"] = doc.get("sides", [])
                it["candidates"] = rank.rank([(r, o) for r, o in pool if r["id"] in sug], heard, secs, sug)
            else:
                it["candidates"] = rank.rank(pool, heard, secs, sug)
            items.append(it)
        owned = [(r, True) for r in self.store.list()]
        for c in self.store.list("candidate", order="heard"):
            heard = [(t, c["artist"], None, None) for t in c.get("heard") or []]
            cands = rank.rank(owned + [(c, False)], heard, None, [c["id"]])
            on = self.store.play_at(c.get("first_heard"))
            items.append({"id": f"cand-{c['id']}", "kind": "candidate", "prompt": f"Is {c['artist']} - {c['title']} yours?",
                          **({"heard_on": on} if on is not None else {}),
                          **({"when": c["first_heard"]} if c.get("first_heard") else {}), "heard": c.get("heard") or [],
                          "evidence": c.get("evidence") or ["no evidence recorded"], "candidates": cands})
        return [self._with_lookup(it) for it in items]

    def _with_lookup(self, it):
        lk = self._lookup("review:" + it["id"])
        return {**it, "lookup": lk} if lk else it

    def listReview(self, **_):
        return 200, {"items": self.review_items()}

    def answerReview(self, id, body, **_):
        code, out = self._answer_review(id, body)
        if code == 200 and body.get("answer") != "skip":
            self.store.kv_del("lookup:review:" + id)              # answered: its lookup is done with
        return code, out

    def _answer_review(self, id, body):
        """Answer a review item. Questions keep their own rules (answerQuestion); picking a record that isn't in the
        catalog yet (a candidate) adds it first. A candidate item: pick it (it's yours), another record (it was that
        one: the candidate goes), not_mine / guest (it goes), skip (stays)."""
        a = body["answer"]
        if id.startswith("cand-") and a == "guest" and body.get("record"):
            return err(409, "a guest answer to a record heard takes no record: it goes from the candidates")
        if a != "guest":                                  # a guest's record is looked up by answerQuestion, as a guest's
            body, e = self._choice(body, keep=id[5:] if id.startswith("cand-") else None)
            if e:
                return e
        if id.startswith("cand-"):
            rid = id[5:]
            r, e = self._candidate(rid)
            if e:
                return e
            pick = (body.get("record") or {}).get("record_id")
            if a == "record" and pick == rid:
                code, out = self.confirmCandidate(rid)
                return (200, {"id": id, "answer": "record", "record": out}) if code == 200 else (code, out)
            if a == "skip":
                return 200, {"id": id, "answer": "skip"}
            if a == "record" and pick:
                try:
                    other = self.store.get(pick)
                except NotFound:
                    return err(404, f"no record {pick}")
                if other["status"] != "confirmed":
                    return err(409, f"{pick} isn't in the catalog")
                self.store.set_status(rid, "rejected")
                return 200, {"id": id, "answer": "record", "record": self.ref(other)}
            if a in ("not_mine", "guest"):
                self.store.set_status(rid, "rejected")
                return 200, {"id": id, "answer": a}
            return err(409, "answer a candidate with a record (it or another), not_mine, guest or skip")
        if a == "not_mine":
            return err(409, "not_mine answers candidates; for a play say guest or skip")
        try:
            q = self.store.question(id)
        except NotFound:
            return err(404, f"no review item {id}")
        pick = (body.get("record") or {}).get("record_id")
        if a == "record" and pick and q["kind"] != "which_side":
            try:
                r = self.store.get(pick)
            except NotFound:
                return err(404, f"no record {pick}")
            if r["status"] == "candidate":
                code, out = self.confirmCandidate(pick)               # it was a record you hadn't added yet
                if code != 200:
                    return code, out
            elif r["status"] != "confirmed":
                return err(409, f"{pick} is {r['status']}")
        code, out = self.answerQuestion(id, body)
        if code != 200:
            return code, out
        return 200, {"id": id, "answer": out.get("answer", a), **({"record": out["record"]} if out.get("record") else {})}

    # ---------- lookups: a record from what was heard and what's printed (decision 73) ----------
    def _flip(self, play_id, heard):
        """The other side's songs when the record was turned over: the play just before or after this one (within
        FLIP_GAP_S), by the same artist. -> (songs, played first?)."""
        if play_id is None or not heard:
            return [], False
        artists = {norm(main_artist(h[1])) for h in heard if h[1]}
        evs = self.store.feed_play(play_id)
        start = next((e["ts"] for e in evs if e["type"] == "play.started"), None)
        end = next((e["ts"] for e in evs if e["type"] == "play.ended"), None)
        for other, first in ((self.store.prev_play(play_id), True), (self.store.next_play(play_id), False)):
            if other is None:
                continue
            oe = self.store.feed_play(other)
            o_start = next((e["ts"] for e in oe if e["type"] == "play.started"), None)
            o_end = next((e["ts"] for e in oe if e["type"] == "play.ended"), None)
            a, b = (o_end, start) if first else (end, o_start)
            if not a or not b or not 0 <= _epoch(b) - _epoch(a) <= FLIP_GAP_S:
                continue
            songs = self.store.recognized(other)
            if songs and artists & {norm(main_artist(h[1])) for h in songs if h[1]}:
                return songs, first
        return [], False

    def _lookup_evidence(self, body):
        printed = {k: body[k].strip() for k in ("artist", "title", "label", "catno") if (body.get(k) or "").strip()}
        if body.get("kind"):
            printed["kind"] = body["kind"]
        ev = {"heard": [], "secs": None, "flip": [], "flip_first": False, "printed": printed,
              "songs": [s.strip() for s in body.get("songs") or [] if s.strip()],
              "numbers": [n.strip() for n in body.get("numbers") or [] if n.strip()]}
        item = body.get("item")
        if item and item.startswith("cand-"):
            r, e = self._candidate(item[5:])
            if e:
                return None, e
            ev["heard"] = [(t, r["artist"], None, None) for t in r.get("heard") or []]
        elif item:
            try:
                q = self.store.question(item)
            except NotFound:
                return None, err(404, f"no review item {item}")
            if q["status"] != "open":
                return None, err(409, f"{item} is answered already")
            if q["kind"] == "which_side":
                return None, err(409, "that play is named already: say which side")
            ev["heard"], ev["secs"], _ = self._play_evidence(q["play_id"])
            ev["flip"], ev["flip_first"] = self._flip(q["play_id"], ev["heard"])
        if not (ev["heard"] or ev["songs"] or printed.get("artist") or printed.get("catno") or printed.get("title")):
            return None, err(409, "nothing to look it up by: no song was heard and nothing is printed. Take a photo of it, or search by name")
        return ev, None

    @staticmethod
    def _evidence_doc(ev):
        out = {"songs": list(dict.fromkeys(h[0] for h in ev["heard"] if h[0]))}
        if ev["flip"]:
            out["flip"] = list(dict.fromkeys(h[0] for h in ev["flip"] if h[0]))
        if ev["secs"]:
            out["secs"] = ev["secs"]
        out.update(ev["printed"])
        if ev["songs"]:
            out["printed_songs"] = ev["songs"]
        return out

    def lookupRecord(self, body, **_):
        """Look a record up (in the background: a few seconds to a minute, MusicBrainz allows a request a second) from a
        review item's play and/or what's printed. A new lookup for the same `for` replaces the last. -> 202 + the lookup."""
        key = body["for"]
        if self.resolver.offline:
            return err(409, f"{OFF}: pick one of your records, or say what it is")
        if key.startswith("review:") and key[7:] != (body.get("item") or key[7:]):
            return err(422, "a review lookup is for its own item: for = review:<item>")
        if key.startswith("review:") and not body.get("item"):
            body = {**body, "item": key[7:]}
        ev, e = self._lookup_evidence(body)
        if e:
            return e
        doc = {"for": key, "status": "running", "started": _iso_of(self.clock()), "evidence": self._evidence_doc(ev),
               "options": [], "notes": [], **{k: body[k] for k in ("item", "intake", "photo") if body.get(k) is not None}}
        with self._lock:
            self._lookup_gen[key] = gen = self._lookup_gen.get(key, 0) + 1
            self.store.kv_set("lookup:" + key, json.dumps(doc))
        t = threading.Thread(target=self._run_lookup, args=(key, gen, ev, doc), daemon=True, name=f"lookup {key}")
        self._lookup_threads = [x for x in self._lookup_threads if x.is_alive()] + [t]
        t.start()
        return 202, doc

    def _run_lookup(self, key, gen, ev, doc):
        from . import lookup
        known = {r["id"]: "candidate" for r in self.store.list("candidate")} | {r["id"]: "confirmed" for r in self.store.list()}
        try:
            opts, best, notes = lookup.run(self.resolver, ev, known)
            done = {**doc, "status": "done", "options": opts, "notes": notes, **({"best": best} if best else {})}
        except Exception as ex:                                 # never leave it running; say what went wrong
            print(f"lookup {key}: {type(ex).__name__}: {ex}", flush=True)
            done = {**doc, "status": "failed", "error": f"{type(ex).__name__}: {ex}"[:300]}
        done["finished"] = _iso_of(self.clock())
        with self._lock:
            if self._lookup_gen.get(key) == gen and self.store.kv_get("lookup:" + key) is not None:
                self.store.kv_set("lookup:" + key, json.dumps(done))

    def lookups_wait(self, timeout=60):
        """Wait for running lookups (tests, the CLI)."""
        for t in list(self._lookup_threads):
            t.join(timeout)

    def _lookup(self, key):
        raw = self.store.kv_get("lookup:" + key)
        return json.loads(raw) if raw else None

    def listLookups(self, **_):
        """Running lookups and this week's finished ones; a review item's lookup goes when the item does."""
        now, out = self.clock(), []
        live = {q["id"] for q in self.store.questions("open")} | {"cand-" + r["id"] for r in self.store.list("candidate")}
        for k, v in self.store.kv_prefix("lookup:"):
            d = json.loads(v)
            if d["status"] != "running" and ((d["for"].startswith("review:") and d["for"][7:] not in live)
                                             or now - _epoch(d.get("finished") or d["started"]) > LOOKUP_KEEP_S):
                self.store.kv_del(k)
                continue
            out.append(d)
        out.sort(key=lambda d: d["started"], reverse=True)
        return 200, {"lookups": out}

    # ---------- covers: choose a record's artwork ----------
    def _cover_options(self, r):
        opts = []
        if r.get("cover"):
            opts.append({"id": "current", "source": "current", "label": "current cover", "url": r["cover"], "thumb": r["cover"]})
        photo = self.store.kv_get(f"photo:{r['id']}")
        if photo and photo != r.get("cover") and (self.covers / photo.removeprefix("covers/")).is_file():
            opts.append({"id": "photo", "source": "photo", "label": "your photo of it", "url": photo, "thumb": photo})
        if self.resolver.offline:
            return opts
        rel = r.get("release") or ""
        mb_rel = rel[3:] if rel.startswith("mb:") else None
        rg = r["id"][3:] if r["id"].startswith("rg:") else None
        CAA = "https://coverartarchive.org"
        http = self.resolver.http
        for kind, mbid in (("release", mb_rel), ("release-group", rg)):
            if not mbid:
                continue
            try:
                doc = http.json(f"{CAA}/{kind}/{mbid}", headers={"Accept": "application/json"})
            except Exception:
                doc = None
            for i, im in enumerate((doc or {}).get("images") or []):
                url = im.get("image")
                if not url or any(o["url"] == url for o in opts):
                    continue
                th = (im.get("thumbnails") or {})
                what = ", ".join(im.get("types") or []) or f"image {i + 1}"
                opts.append({"id": f"caa-{kind}-{i}", "source": "coverartarchive",
                             "label": f"{what} ({'this pressing' if kind == 'release' else 'the album'})",
                             "url": th.get("1200") or th.get("large") or url, "thumb": th.get("250") or th.get("small") or url})
        dg = rel[8:] if rel.startswith("discogs:") else r["id"][8:] if r["id"].startswith("discogs:") else None
        if dg and "discogs" in self.resolver.sources:
            try:
                d = self.resolver.sources["discogs"].release(dg)
            except Exception:
                d = {}
            for i, im in enumerate(d.get("images") or []):
                if im.get("uri"):
                    opts.append({"id": f"discogs-{i}", "source": "discogs", "label": f"{im.get('type') or 'image'} {i + 1} (Discogs)",
                                 "url": im["uri"], "thumb": im.get("uri150") or im["uri"]})
        return opts

    def _photo_cover(self, rid, file):
        """Fetch an intake crop (by file name, from the configured intake component) into the covers dir.
        -> "covers/<f>" or None."""
        import urllib.request
        base = (self.cfg["urls"].get("intake") or "").rstrip("/")
        if not base or not re.fullmatch(r"[0-9]+-r[0-9]{1,3}\.jpg", file or ""):
            return None
        try:
            with urllib.request.urlopen(f"{base}/intake/crops/{file}", timeout=20) as r:
                img = r.read((8 << 20) + 1)
        except Exception as e:
            print(f"proposeRecord: photo {file}: {e}", flush=True)
            return None
        if not img or len(img) > 8 << 20 or img[:3] != b"\xff\xd8\xff":
            return None
        from .resolve import cover_file
        f = cover_file(rid + ":photo", img)
        self.covers.mkdir(parents=True, exist_ok=True)
        durable.write_bytes(self.covers / f, img)          # whole or not at all: it is served as is
        return f"covers/{f}"

    def proposeRecord(self, body, **_):
        """A record you own, read from a photo (intake, decision 59): found at a source when it can be, else made from
        what's printed, and added to your records at once: you filed it, which is the confirmation (decision 97).
        Your photo of it is a cover option, and becomes the cover when the source has none. -> where it went."""
        artist = (body.get("artist") or "").strip()
        ref, review = (body.get("ref") or "").strip(), body.get("review")
        kind = body["kind"]
        sides = [x for x in body.get("sides", []) if (x.get("title") or "").strip()]
        songs = [x["title"].strip() for x in sides]
        title = (body.get("title") or "").strip()
        printed = " / ".join(songs) if songs else title
        label, catno = body.get("label") or "", body.get("catno") or ""
        if label and catno.lower().replace(" ", "").startswith(label.lower().replace(" ", "")):
            label = ""                                                 # "RAK 286", not "RAK RAK 286"
        printed_as = " ".join(x for x in (label, catno) if x)
        evidence = [f"from your photo: {artist or '?'} – {printed or '?'}" + (f" ({printed_as})" if printed_as else "")]
        try:
            typed = manual.tracks(body["tracks"], kind) if body.get("tracks") else None    # each side's tracks, typed
        except ValueError as e:
            return err(422, str(e))
        owned = self.store.list()
        single = kind in ('7"', '10"') and songs
        fit = rules.owned_fit(owned, artist, songs) if songs and not ref else None
        if fit is None and title and not single and not ref:
            fit = next((r for r in owned if same(main_artist(r["artist"]), main_artist(artist)) and title_tier(r["title"], title) == 2), None)
        if fit is not None:
            return self._proposed(review, body, {"record_id": fit["id"], "status": "owned", "artist": fit["artist"], "title": fit["title"],
                                                 "matched": True, "evidence": evidence})
        d, res, mine = None, None, None
        if ref and ref != PRINTED:
            try:
                mine = self.store.get(ref)                         # picked a record the catalog has (yours, or heard)
            except NotFound:
                mine = None
        if mine is not None:
            pass
        elif ref == PRINTED:
            if not songs and not typed:
                return err(409, "type each side's tracks first: a record can't be made from its sleeve alone")
        elif ref and self.resolver.offline:
            return err(409, f"{OFF}: file it as printed")
        elif ref:                                                  # picked from a lookup (or a pasted link)
            try:
                res = self.resolver.resolve({"ref": ref}, heard=songs)
            except ValueError as e:
                return err(422, str(e))
            if res["status"] == "error":
                return err(502, res.get("reason") or "the source didn't answer")
            if res["status"] not in ("found", "review"):
                return err(404, f"nothing at {ref}")
            d = res["draft"]
        elif single:
            twin = len(songs) > 1 and same(songs[0], songs[1])
            res = self.resolver.resolve({"artist": artist, "title": songs[0]}, heard=songs[:1] if twin else songs)
            d = res["draft"] if res["status"] in ("found", "review") else None
            if d and not all(any(same(t["title"], x) for t in d["tracks"]) for x in songs):
                d = None                                               # the source's record isn't this single
            if d is None:
                alt, apart = self.resolver.release_with(artist, songs[:1] if twin else songs, single=True)
                if alt and not apart:
                    res, d = alt, alt["draft"]
        elif title or songs:
            res = self.resolver.resolve({"artist": artist, "title": title or songs[0]})
            d = res["draft"] if res["status"] in ("found", "review") else None
        if d is None and not songs and not typed and mine is None:
            if self.resolver.offline:
                return err(409, f"{OFF}: type each side's tracks, then file it as printed")
            return err(404, f"couldn't find {artist} – {title} at the sources: type each side's tracks and file it as "
                            "printed, or add it by link (needlestack add URL)")
        if mine is not None:
            rec = {"id": mine["id"]}
        elif d is not None:
            rec = to_record(res)
        else:                                                          # made from what's printed (and typed)
            ordered = sorted(sides, key=lambda x: x.get("side") or "Z")
            if ordered:
                ta = ordered[0]["title"].strip()
                tb = ordered[1]["title"].strip() if len(ordered) > 1 else None
                named = ta if not tb or same(ta, tb) else f"{ta} / {tb}"
            else:
                named = typed[0]["title"]
            if title and (kind not in ('7"', '10"') or not ordered):
                named = title                                          # an LP is called what its sleeve says
            rec = {"id": self.store.next_local_id(), "artist": artist, "title": named,
                   "tracks": typed or [{"n": x.get("side") or "AB"[i], "title": x["title"].strip()} for i, x in enumerate(ordered[:8])]}
        if not (ref and (d is not None or mine is not None)):    # a picked record says what it is itself
            rec["kind"], rec["rpm"] = kind, 45 if kind == '7"' else rec.get("rpm") or 33
        if body.get("shelf"):
            rec["shelf"] = body["shelf"]
        try:
            existing = self.store.get(rec["id"])
        except NotFound:
            existing = None
        if existing and existing["status"] == "confirmed":
            return self._proposed(review, body, {"record_id": existing["id"], "status": "owned", "artist": existing["artist"],
                                                 "title": existing["title"], "matched": True, "evidence": evidence})
        photo = self._photo_cover(rec["id"], (body.get("photo") or {}).get("file"))
        if photo:
            self.store.kv_set(f"photo:{rec['id']}", photo)
            if not rec.get("cover"):
                rec["cover"] = photo
        if existing:                                                   # heard before, or turned down: it's yours after all
            self.store.set_candidate(existing["id"], evidence, songs or [title or rec.get("title") or "?"])
            if existing["status"] != "candidate":
                self.store.set_status(existing["id"], "candidate")
            if photo and not existing.get("cover"):
                self.store.update(existing["id"], cover=photo)
            r = self.store.get(existing["id"])
        else:
            try:
                r = self.store.add({**rec, "evidence": evidence, "heard": songs or [title or rec.get("title") or "?"], "first_heard": None}, status="candidate")
            except vc.ContractError as e:
                return err(422, "that record doesn't fit the catalog", e.errors)
        status = "candidate"
        if not review:                                                 # a Review item's photo: answering it confirms it
            code, out = self.confirmCandidate(r["id"])
            if code != 200:
                return code, out
            r, status = self.store.get(r["id"]), "confirmed"
        return self._proposed(review, body, {"record_id": r["id"], "status": status, "artist": r["artist"], "title": r["title"],
                                             "matched": d is not None or mine is not None, "evidence": evidence})

    def _proposed(self, review, body, out):
        """proposeRecord's answer. With a review item (a photo taken from Review), that item is answered with the record:
        it was this one, and it's yours."""
        if not review:
            return 200, out
        rid, side = out["record_id"], body.get("side")
        if review.startswith("cand-") and review[5:] != rid and self.store.get(rid)["status"] == "candidate":
            code, o = self.confirmCandidate(rid)                  # a heard record that was really this one
            if code != 200:
                return code, o
        code, ans = self.answerReview(review, {"answer": "record", "record": {"record_id": rid, **({"side": side} if side else {})}})
        if code != 200:
            return code, {"error": f"filed, but Review item {review} wasn't answered: {(ans or {}).get('error', code)}"}
        r = self.store.get(rid)
        return 200, {**out, "status": "owned" if out["status"] == "owned" else "confirmed" if r["status"] == "confirmed" else out["status"],
                     "review": review}

    def listCoverOptions(self, id, **_):
        """Artwork to choose from: the current cover, Cover Art Archive (this pressing and the album), Discogs images
        (fetched only when asked). The options are remembered for a day so setCover only ever fetches one of them."""
        try:
            r = self.store.get(id)
        except NotFound:
            return err(404, f"no record {id}")
        opts = self._cover_options(r)
        self.store.kv_set(f"cover_options:{id}", json.dumps({"at": self.clock(), "options": opts}))
        return 200, {"record_id": id, "options": opts}

    def setCover(self, id, body, **_):
        try:
            r = self.store.get(id)
        except NotFound:
            return err(404, f"no record {id}")
        saved = json.loads(self.store.kv_get(f"cover_options:{id}", "null") or "null")
        if not saved or self.clock() - saved["at"] > 86400:
            return err(409, "list the cover options first (they're remembered for a day)")
        opt = next((o for o in saved["options"] if o["id"] == body["option"]), None)
        if opt is None:
            return err(404, f"no option {body['option']} for {id}")
        if opt["source"] == "current":
            return 200, album_doc(r, self.plays()["records"].get(id))
        if opt["source"] == "photo":                                   # already in the covers dir
            r = self.store.update(id, cover=opt["url"])
            self._changed()
            return 200, album_doc(r, self.plays()["records"].get(id))
        try:
            img = self.resolver.http.get(opt["url"], cache=False)
        except SourceError as e:
            return err(502, str(e))
        if not img or not (img[:3] == b"\xff\xd8\xff" or img[:8] == b"\x89PNG\r\n\x1a\n" or img[8:12] == b"WEBP"):
            return err(502, "that option isn't an image any more")
        if len(img) > 8 << 20:
            return err(502, "that image is too large (over 8 MB)")
        from .resolve import cover_file
        f = cover_file(id + ":" + opt["id"], img)
        self.covers.mkdir(parents=True, exist_ok=True)
        durable.write_bytes(self.covers / f, img)          # whole or not at all: it is served as is
        r = self.store.update(id, cover=f"covers/{f}")
        self._changed()
        return 200, album_doc(r, self.plays()["records"].get(id))

    def getCover(self, file, **_):
        if not COVER.match(file or ""):
            return err(404, "no such cover")
        p = self.covers / file
        if not p.is_file():
            return err(404, "no such cover")
        return 200, (p.read_bytes(), CTYPE[file.rsplit(".", 1)[1]])
