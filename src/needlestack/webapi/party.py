"""Listening-party requests (docs/api.md "web-api", identifier.md "Announcements"): who may request what, votes, on
deck, prep mode. Everything public is an event (party.changed, request.added / voted / on_deck / closed), so /now and
the feed carry it; who voted (a listener token, a salted network hash dropped when the party ends) stays here.

Rules:
- A party is on while a record plays and `party_idle_minutes` after the music stops, or while held open by hand
  (mode `open`); mode `closed` refuses requests even while music plays and ends a running party.
- Requests are catalog picks only (no free text reaches anyone's phone); a guest's record can't be requested.
  Requesting an open request is a vote. One vote per listener (X-Listener token, else per network), at most
  IP_VOTES_PER_REQ from one network, MAX_OPEN open requests, rate limits per network (an address; an IPv6 /64). The
  rate limiter remembers at most MAX_NETS networks (the longest quiet forgotten first).
- Fill (turntable) = "I'll put it on": the request goes ON DECK (out of the queue), and the identifier is told
  (`announce`). Its record recognised: closed `played`. Taken back, replaced or lapsed (`on_deck_minutes`): back in
  the queue with its votes if its party is still on, else closed `expired`.
- A recognised record closes its open request `played`, except in prep mode (the host auditioning records): then
  only what's on deck is filled.
- Playing from the archive is on hold (owner, 2026-12-20): fill `archive` answers 409."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
from collections import deque

from needlestack.httpio import net_key

MAX_OPEN = 25
RATE_ANY = (60, 600)                # per network: actions per window (s)
RATE_NEW = (6, 600)                 # per network: new requests per window
IP_VOTES_PER_REQ = 10               # guests may share one Wi-Fi network, but not without limit
MAX_NETS = 10000
LISTENER = re.compile(r"^[A-Za-z0-9-]{8,64}$")
MUSIC = ("play.started", "track.started", "track.identified")
DECK_KEYS = ("id", "artist", "title", "record_id", "cover", "at")

SCHEMA = """
CREATE TABLE IF NOT EXISTS party_votes (party_id INTEGER NOT NULL, request_id TEXT NOT NULL, voter TEXT NOT NULL,
  iph TEXT, at REAL NOT NULL, PRIMARY KEY (party_id, request_id, voter));
CREATE TABLE IF NOT EXISTS party_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""


class Party:
    def __init__(self, api, catalog=None, announce=None, clock=time.time, log=print):
        """api: the WebApi (publish, snapshot, its db). catalog() -> [record] (None = unknown); announce(record_id)
        tells the identifier (may raise)."""
        w = api.cfg["web_api"]
        self.api, self.catalog, self.announce, self.clock, self.log = api, catalog or (lambda: None), announce, clock, log
        self.enabled = w["requests"]
        self.idle_s, self.deck_s = w["party_idle_minutes"] * 60, w["on_deck_minutes"] * 60
        self.db = api.log._db
        self.lock = api.log._lock          # the log's connection: one lock for every use of it
        with self.lock:
            self.db.executescript(SCHEMA)
        self._hits = {}                                # network -> deque of (t, kind), most recently used last
        m = {k: json.loads(v) for k, v in self.db.execute("SELECT k, v FROM party_meta")}
        self.closed, self.manual, self.prep = m.get("closed", False), m.get("manual", False), m.get("prep", False)
        self.party_id, self.last_music, self.salt = m.get("party_id"), m.get("last_music", 0.0), m.get("salt") or secrets.token_hex(8)
        self.deck = m.get("deck")                      # {"req": request, "party_id", "at"} or None
        now = api.snapshot()
        self.items = {r["id"]: dict(r) for r in now["requests"]}

    # ---------- state ----------
    def _save(self):
        for k, v in (("closed", self.closed), ("manual", self.manual), ("prep", self.prep), ("party_id", self.party_id),
                     ("last_music", self.last_music), ("salt", self.salt), ("deck", self.deck)):
            self.db.execute("INSERT OR REPLACE INTO party_meta(k, v) VALUES (?, ?)", (k, json.dumps(v)))

    def mode(self):
        return "closed" if self.closed else "open" if self.manual else "auto"

    def active(self, now=None):
        now = self.clock() if now is None else now
        return (self.enabled and not self.closed and self.party_id is not None
                and (self.manual or now - self.last_music < self.idle_s))

    def _emit(self, typ, data):
        return self.api.publish({"v": 1, "type": typ, "source": "web-api", "data": data})

    def _party_doc(self):
        on = self.active()
        return {"active": on, "mode": self.mode(), "party_id": self.party_id if on else None, "manual": self.manual,
                "ends": int(self.last_music + self.idle_s) if on and not self.manual else None, "prep": self.prep}

    def _changed(self):
        self._save()
        return self._emit("party.changed", self._party_doc())["data"]

    def _start(self, manual=False):
        self.party_id, self.items, self.salt = int(self.clock()), {}, secrets.token_hex(8)
        self.manual = self.manual or manual
        self.log(f"party {self.party_id} started{' by hand' if manual else ''}: requests open")

    def _end(self, why):
        self.log(f"party {self.party_id} over ({why}): {len(self.items)} request(s) cleared")
        self.db.execute("UPDATE party_votes SET iph = NULL WHERE party_id = ?", (self.party_id,))   # no network hashes kept
        self.party_id, self.items = None, {}
        if self.deck and self.deck.get("req"):
            self.deck["req"] = None                    # its party is over: it can't go back into a queue

    def _iph(self, ip):
        return hashlib.sha256(f"{self.salt}:{net_key(ip)}".encode()).hexdigest()[:16]

    def _rate(self, ip, kind, limit):
        n, window = limit
        now, net = self.clock(), net_key(ip)
        with self.lock:
            d = self._hits.pop(net, None) or deque()
            self._hits[net] = d                        # most recently used last
            while d and d[0][0] < now - max(RATE_ANY[1], RATE_NEW[1]):
                d.popleft()
            while len(self._hits) > MAX_NETS:          # a flood from many networks: forget the quietest
                del self._hits[next(iter(self._hits))]
            if sum(1 for t, k in d if t >= now - window and kind in (None, k)) >= n:
                return False
            d.append((now, kind))
            return True

    # ---------- the feed ----------
    def on_event(self, ev):
        """Every published event (after it is in the log). Music opens a party; a recognised record fills requests."""
        if not self.enabled or ev.get("source") == "web-api":
            return
        t, d = ev["type"], ev["data"]
        with self.lock:
            if t in MUSIC or (t == "stream.changed" and d.get("live")):
                self.last_music = self.clock()
                if not self.closed and self.party_id is None:
                    self._start()
                    self._changed()
                elif not self.closed and self.party_id is not None and not self.manual:
                    self._save()
            if t == "track.identified" and (d.get("track") or {}).get("record_id"):
                self.played(d["track"]["record_id"])

    def played(self, rid):
        with self.lock:
            if self.deck and self.deck["id"] == rid:
                self._undeck("played", played=True)
            if rid in self.items and self.prep:
                self.log(f"prep mode: {rid} played, its request stays open")
            elif rid in self.items:
                r = self.items.pop(rid)
                self.log(f"request played: {r['artist']} - {r['title']} ({r['votes']} vote(s))")
                self._emit("request.closed", {"id": rid, "reason": "played"})

    def tick(self):
        """Every few seconds: end an idle party, lapse what's on deck."""
        with self.lock:
            if self.party_id is not None and not self.active():
                self._end("closed" if self.closed else f"{self.idle_s / 60:.0f} min without music")
                self._changed()
            if self.deck and self.clock() - self.deck["at"] >= self.deck_s:
                self._undeck(f"lapsed ({self.deck_s / 60:.0f} min without it playing)")

    # ---------- on deck ----------
    def _undeck(self, why, played=False, dropped=False):
        d, self.deck = self.deck, None
        if not d:
            return
        req, rid = d.get("req"), d["id"]
        back = not played and not dropped and req is not None and d.get("party_id") == self.party_id and self.active() \
            and rid not in self.items
        if back:
            self.items[rid] = dict(req)
            self._emit("request.added", dict(req))
        else:
            self._emit("request.closed", {"id": rid, "reason": "played" if played else "dropped" if dropped else "expired"})
        self._save()
        self.log(f"on deck {why}{', back in the queue' if back else ''}: {d.get('artist')} - {d.get('title')}")

    # ---------- operations ----------
    def _record(self, rid):
        cat = self.catalog()
        if cat is None:
            return None, (503, "the catalog isn't answering: try again in a minute")
        a = next((x for x in cat if x.get("id") == rid), None)
        if a is None:
            return None, (422, "That record isn't in the catalog.")
        if a.get("visitor"):
            return None, (422, "That one was a guest's record.")
        return a, None

    def _closed_msg(self):
        return "Requests are closed right now." if self.closed else "Requests open when a record is playing."

    def add(self, ip, listener, body):
        """addRequest: a catalog pick (record_id); one already open counts as a vote. -> (status, request)."""
        if not self.enabled:
            return 403, {"error": "requests are off"}
        if not self._rate(ip, None, RATE_ANY):
            return 429, {"error": "Slow down a little."}
        rid = body.get("record_id")
        if not rid:
            return 422, {"error": "Requests are picks from the catalog: send its record_id."}
        with self.lock:
            if not self.active():
                return 403, {"error": self._closed_msg()}
            if rid in self.items:
                return self._vote(ip, listener, rid) or (201, dict(self.items[rid]))
            if self.deck and self.deck["id"] == rid:
                return 403, {"error": "That one is going on next."}
            a, why = self._record(rid)
            if why:
                return why[0], {"error": why[1]}
            if len(self.items) >= MAX_OPEN:
                return 429, {"error": "The request list is full."}
            if not self._rate(ip, "new", RATE_NEW):
                return 429, {"error": "You've made a lot of requests. Give it a few minutes."}
            r = {"id": rid, "artist": a.get("artist") or "", "title": a.get("title") or rid, "record_id": rid,
                 "cover": a.get("cover"), "at": self.clock(), "votes": 1}
            self.items[rid] = r
            self._count_vote(rid, listener or f"net:{self._iph(ip)}", ip)
            self._emit("request.added", dict(r))
            self.log(f"REQUEST: {r['artist']} - {r['title']}")
            return 201, dict(r)

    def _count_vote(self, rid, voter, ip):
        self.db.execute("INSERT OR IGNORE INTO party_votes(party_id, request_id, voter, iph, at) VALUES (?,?,?,?,?)",
                        (self.party_id, rid, voter, self._iph(ip) if ip else None, self.clock()))

    def _vote(self, ip, listener, rid):
        """Count one vote on an open request (once per listener). -> None, or (status, error) when refused."""
        voter = listener or f"net:{self._iph(ip)}"
        r = self.items[rid]
        if self.db.execute("SELECT 1 FROM party_votes WHERE party_id=? AND request_id=? AND voter=?",
                           (self.party_id, rid, voter)).fetchone():
            return None                                    # already counted
        if ip and self.db.execute("SELECT count(*) FROM party_votes WHERE party_id=? AND request_id=? AND iph=?",
                                  (self.party_id, rid, self._iph(ip))).fetchone()[0] >= IP_VOTES_PER_REQ:
            return 429, {"error": "Too many votes from one network."}
        self._count_vote(rid, voter, ip)
        r["votes"] += 1
        self._emit("request.voted", {"id": rid, "votes": r["votes"]})
        return None

    def vote(self, ip, listener, rid):
        """voteRequest. -> (status, {id, votes})."""
        if not self.enabled:
            return 403, {"error": "requests are off"}
        if not self._rate(ip, None, RATE_ANY):
            return 429, {"error": "Slow down a little."}
        with self.lock:
            if not self.active():
                return 403, {"error": self._closed_msg()}
            if rid not in self.items:
                return 404, {"error": "That request isn't open any more."}
            return self._vote(ip, listener, rid) or (200, {"id": rid, "votes": self.items[rid]["votes"]})

    def host(self, body):
        """hostRequest: the host adds a catalog record (a fresh request with one vote, or the host's vote on an open one)."""
        rid = body["record_id"]
        with self.lock:
            if not self.active():
                return 409, {"error": "Requests aren't open: open them first (Requests: open)."}
            if rid in self.items:
                return self._vote(None, "host", rid) or (200, dict(self.items[rid]))
            if self.deck and self.deck["id"] == rid:
                return 409, {"error": "That one is on deck already."}
            a, why = self._record(rid)
            if why:
                return (404 if why[0] == 422 else why[0]), {"error": why[1]}
            if len(self.items) >= MAX_OPEN:
                return 429, {"error": "The request list is full."}
            r = {"id": rid, "artist": a.get("artist") or "", "title": a.get("title") or rid, "record_id": rid,
                 "cover": a.get("cover"), "at": self.clock(), "votes": 1}
            self.items[rid] = r
            self._count_vote(rid, "host", None)
            self._emit("request.added", dict(r))
            return 201, dict(r)

    def drop(self, rid):
        """dropRequest: declined by the host (an open request, or the one on deck)."""
        with self.lock:
            if self.deck and self.deck["id"] == rid:
                self._undeck("declined", dropped=True)
                return 200, {"id": rid, "reason": "dropped"}
            if rid not in self.items:
                return 404, {"error": f"no open request {rid}"}
            self.items.pop(rid)
            self._emit("request.closed", {"id": rid, "reason": "dropped"})
            return 200, {"id": rid, "reason": "dropped"}

    def fill(self, rid, how):
        """fillRequest. turntable: on deck, and the identifier is told. archive: on hold (409)."""
        if how == "archive":
            return 409, {"error": "Playing from the archive is on hold: put the record on, or decline."}
        with self.lock:
            if self.deck and self.deck["id"] == rid:
                return 200, {"id": rid, "reason": "played"}
            if rid not in self.items:
                return 404, {"error": f"no open request {rid}"}
            if self.deck:                                  # replaced on deck: the old one queues again (or closes)
                self._undeck("replaced")
            r = self.items.pop(rid)
            now = self.clock()
            self.deck = {"id": rid, "artist": r["artist"], "title": r["title"], "req": dict(r), "party_id": self.party_id, "at": now}
            self._emit("request.on_deck", {**{k: r[k] for k in DECK_KEYS if k in r and k != "at"}, "at": now, "votes": r["votes"]})
            self._save()
            self.log(f"ON DECK: {r['artist']} - {r['title']} ({r['votes']} vote(s))")
        if self.announce and r.get("record_id"):
            def tell():
                try:
                    self.announce(r["record_id"])
                except Exception as e:                     # the request is on deck either way
                    self.log(f"on deck: couldn't tell the identifier: {e}")
            threading.Thread(target=tell, daemon=True).start()
        return 200, {"id": rid, "reason": "played"}

    def set(self, body):
        """setParty: mode auto | open | closed, and/or prep."""
        with self.lock:
            if "prep" in body:
                self.prep = bool(body["prep"])
                self.log(f"prep mode {'ON' if self.prep else 'off'}")
            mode = body.get("mode")
            if mode == "open":
                self.closed = False
                if not self.active():
                    self._start(manual=True)
                self.manual = True
            elif mode == "auto":
                self.closed, self.manual = False, False
                if self.party_id is not None and self.clock() - self.last_music >= self.idle_s:
                    self._end("closed by hand")
            elif mode == "closed":
                self.closed, self.manual = True, False
                if self.party_id is not None:
                    self._end("closed by hand")
            return 200, self._changed()
