"""The catalog's own store: records you own (and, with recognizers, candidates), their track lists, and the
lookup cache. SQLite with numbered migrations (PRAGMA user_version).

Every write is checked against the catalog contract before it commits: a record that would make catalog.json
invalid (bad kind, duplicate track position, ...) is refused with a ContractError and nothing changes."""
from __future__ import annotations

import functools
import hashlib
import json
import sqlite3
import threading
import time
from datetime import datetime, timezone

import needlestack.contracts as vc

MIGRATIONS = [
    # 1: initial
    """
    CREATE TABLE records (
      id          TEXT PRIMARY KEY,                 -- rg:<release group> | single:<hash> | discogs:<id> | local:<n> | unresolved:<n>
      status      TEXT NOT NULL CHECK (status IN ('confirmed', 'candidate', 'rejected')),
      kind        TEXT NOT NULL DEFAULT 'LP',
      rpm         INTEGER NOT NULL DEFAULT 33,
      artist      TEXT NOT NULL,
      title       TEXT NOT NULL,
      year        TEXT,
      release     TEXT,                             -- the pressing you own: mb:<id> | discogs:<id>
      cover       TEXT,
      added       TEXT NOT NULL,
      shelf       TEXT,
      shelf_pos   REAL,
      genre       TEXT,
      genres      TEXT,                             -- JSON list or NULL
      styles      TEXT,                             -- JSON list or NULL
      musicbrainz TEXT,
      visitor     INTEGER NOT NULL DEFAULT 0,
      evidence    TEXT NOT NULL DEFAULT '[]',       -- candidates: why we think it's this record
      heard       TEXT NOT NULL DEFAULT '[]',       -- candidates: titles a recognizer heard
      first_heard TEXT,
      updated     TEXT NOT NULL
    );
    CREATE TABLE tracks (
      record_id TEXT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
      idx       INTEGER NOT NULL,
      n         TEXT NOT NULL,
      title     TEXT NOT NULL,
      len       REAL,
      PRIMARY KEY (record_id, idx),
      UNIQUE (record_id, n)
    );
    CREATE TABLE cache (url TEXT PRIMARY KEY, body TEXT NOT NULL, fetched TEXT NOT NULL);
    """,
    # 2: events waiting for web-api (delivered in order, deleted once accepted)
    """
    CREATE TABLE outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL, created TEXT NOT NULL);
    CREATE INDEX records_release ON records(release);
    """,
    # 3: following web-api's feed (cursor, play events kept past web-api's retention), questions, label calls
    """
    CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
    CREATE TABLE feed (n INTEGER PRIMARY KEY, ident TEXT NOT NULL UNIQUE, seq INTEGER NOT NULL, type TEXT NOT NULL,
                       play_id INTEGER, body TEXT NOT NULL);       -- n: the order read, ident: what it says (feed_key)
    CREATE INDEX feed_play ON feed(play_id);
    CREATE TABLE questions (
      id      TEXT PRIMARY KEY,
      kind    TEXT NOT NULL,
      play_id INTEGER,
      prompt  TEXT NOT NULL,
      status  TEXT NOT NULL CHECK (status IN ('open', 'answered', 'closed')),
      answer  TEXT,
      created TEXT NOT NULL,
      updated TEXT NOT NULL
    );
    CREATE TABLE label_outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, play_id INTEGER NOT NULL, body TEXT NOT NULL,
                               created TEXT NOT NULL);
    """,
    # 4: automatic commits (which rule, from which play) and the record a confirm_record question is about
    """
    ALTER TABLE records ADD COLUMN committed_rule TEXT;
    ALTER TABLE records ADD COLUMN committed_play INTEGER;
    ALTER TABLE questions ADD COLUMN record_id TEXT;
    """,
    # 5: track lengths measured from plays (fill only lengths no source published; a later measurement may replace them)
    """
    ALTER TABLE tracks ADD COLUMN measured INTEGER NOT NULL DEFAULT 0;
    """,
]

FIELDS = ("kind", "rpm", "artist", "title", "year", "release", "cover", "shelf", "shelf_pos", "genre", "genres",
          "styles", "musicbrainz", "visitor")
EDITABLE = {"shelf", "shelf_pos", "kind", "rpm", "visitor", "release", "artist", "title", "year", "cover", "genre",
            "genres", "styles", "musicbrainz"}
JSON_FIELDS = {"genres", "styles", "evidence", "heard"}


class NotFound(KeyError):
    pass


class Exists(ValueError):
    pass


def _iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class CatalogStore:
    def __init__(self, path=":memory:", clock=time.time):
        self.clock = clock
        self._lock = threading.RLock()                  # one connection, shared by the HTTP threads and the feed follower
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.execute("PRAGMA journal_mode = WAL")
        self.migrate()

    # ---------- schema ----------
    def migrate(self):
        v = self.db.execute("PRAGMA user_version").fetchone()[0]
        for i, sql in enumerate(MIGRATIONS[v:], v + 1):
            self.db.execute("BEGIN IMMEDIATE")
            for stmt in [s for s in sql.split(";") if s.strip()]:
                self.db.execute(stmt)
            self.db.execute(f"PRAGMA user_version = {i}")
            self.db.execute("COMMIT")

    @property
    def version(self):
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    # ---------- reads ----------
    def _row(self, r):
        d = {k: r[k] for k in r.keys()}
        for k in JSON_FIELDS:
            if d.get(k) is not None:
                d[k] = json.loads(d[k])
        d["visitor"] = bool(d["visitor"])
        d["tracks"] = [{"n": t["n"], "title": t["title"], "len": t["len"]} for t in
                       self.db.execute("SELECT n, title, len FROM tracks WHERE record_id = ? ORDER BY idx", (d["id"],))]
        return d

    def get(self, rid):
        r = self.db.execute("SELECT * FROM records WHERE id = ?", (rid,)).fetchone()
        if r is None:
            raise NotFound(rid)
        return self._row(r)

    def list(self, status="confirmed", order="name"):
        """order "name" (artist, year, title) or "heard" (newest first heard first, then newest added)."""
        by = ("first_heard IS NULL, first_heard DESC, added DESC" if order == "heard"
              else "artist COLLATE NOCASE, year, title COLLATE NOCASE")
        return [self._row(r) for r in self.db.execute(f"SELECT * FROM records WHERE status = ? ORDER BY {by}", (status,))]

    # ---------- writes (each one contract-checked inside its transaction) ----------
    def _check(self, rid):
        r = self.get(rid)
        if r["status"] == "confirmed":
            alb = album_doc(r)
            errs = vc.errors("catalog#/$defs/album", alb) or vc.semantic_errors(
                "catalog", {"version": 1, "generated": "2000-01-01", "count": 1, "albums": [alb]})
            if errs:
                raise vc.ContractError("catalog", errs)

    def _tx(self, fn, rid):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            fn()
            self._check(rid)
        except Exception:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def _set_tracks(self, rid, tracks):
        self.db.execute("DELETE FROM tracks WHERE record_id = ?", (rid,))
        for i, t in enumerate(tracks):
            self.db.execute("INSERT INTO tracks(record_id, idx, n, title, len, measured) VALUES (?,?,?,?,?,?)",
                            (rid, i, t["n"], t["title"], t.get("len"), int(bool(t.get("measured")))))

    def add(self, rec, status="confirmed"):
        """rec: {id, artist, title, tracks: [{n, title, len?}], ...optional FIELDS, added?}."""
        if self.db.execute("SELECT 1 FROM records WHERE id = ?", (rec["id"],)).fetchone():
            raise Exists(rec["id"])
        now = _iso(self.clock())
        cols = {k: rec.get(k) for k in FIELDS if k in rec}
        cols.setdefault("kind", "LP")
        cols.setdefault("rpm", 45 if cols["kind"] == '7"' else 33)
        for k in JSON_FIELDS & cols.keys():
            cols[k] = None if cols[k] is None else json.dumps(cols[k])
        cols["visitor"] = int(bool(cols.get("visitor")))
        extra = {"evidence": json.dumps(rec.get("evidence", [])), "heard": json.dumps(rec.get("heard", [])),
                 "first_heard": rec.get("first_heard")}

        def do():
            names = ["id", "status", "added", "updated", *cols, *extra]
            vals = [rec["id"], status, rec.get("added") or now, now, *cols.values(), *extra.values()]
            self.db.execute(f"INSERT INTO records({', '.join(names)}) VALUES ({', '.join('?' * len(names))})", vals)
            self._set_tracks(rec["id"], rec.get("tracks", []))
        try:
            self._tx(do, rec["id"])
        except sqlite3.IntegrityError as e:
            raise vc.ContractError("catalog", [f"{rec['id']}: {e}"]) from None
        return self.get(rec["id"])

    def add_album(self, album):
        """Import an album in catalog.json shape (e.g. migrating an existing catalog)."""
        return self.add({k: v for k, v in album.items() if k not in ("last_played", "plays")} |
                        {"tracks": [{"n": t["n"], "title": t["title"], "len": t.get("len")} for t in album["tracks"]]})

    def update(self, rid, tracks=None, **fields):
        bad = set(fields) - EDITABLE
        if bad:
            raise vc.ContractError("catalog", [f"not editable: {sorted(bad)}"])
        self.get(rid)
        vals = {k: (json.dumps(v) if k in JSON_FIELDS and v is not None else int(v) if k == "visitor" else v)
                for k, v in fields.items()}

        def do():
            if vals:
                sets = ", ".join(f"{k} = ?" for k in vals)
                self.db.execute(f"UPDATE records SET {sets}, updated = ? WHERE id = ?",
                                [*vals.values(), _iso(self.clock()), rid])
            if tracks is not None:
                self._set_tracks(rid, tracks)
        try:
            self._tx(do, rid)
        except sqlite3.IntegrityError as e:
            raise vc.ContractError("catalog", [f"{rid}: {e}"]) from None
        return self.get(rid)

    def measure(self, rid, lengths):
        """Fill track lengths measured from plays ({track n: seconds}). Only tracks with no length, or a length that was
        itself measured, take one: a published length is never replaced. -> the track numbers filled."""
        self.get(rid)
        filled = []

        def do():
            for n, sec in lengths.items():
                row = self.db.execute("SELECT len, measured FROM tracks WHERE record_id = ? AND n = ?", (rid, n)).fetchone()
                if row is None or (row["len"] is not None and not row["measured"]):
                    continue
                self.db.execute("UPDATE tracks SET len = ?, measured = 1 WHERE record_id = ? AND n = ?",
                                (round(float(sec), 1), rid, n))
                filled.append(n)
            if filled:
                self.db.execute("UPDATE records SET updated = ? WHERE id = ?", (_iso(self.clock()), rid))
        self._tx(do, rid)
        return filled

    def set_lengths(self, rid, lengths, measured, replace=False):
        """Set track lengths ({track n: seconds}) you chose: fill = only tracks with none, replace = every one given.
        measured = they came from plays (a later published length may replace them). -> the track numbers changed."""
        self.get(rid)
        changed = []

        def do():
            for n, sec in lengths.items():
                row = self.db.execute("SELECT len FROM tracks WHERE record_id = ? AND n = ?", (rid, n)).fetchone()
                if row is None or (row["len"] is not None and not replace) or row["len"] == round(float(sec), 1):
                    continue
                self.db.execute("UPDATE tracks SET len = ?, measured = ? WHERE record_id = ? AND n = ?",
                                (round(float(sec), 1), 1 if measured else 0, rid, n))
                changed.append(n)
            if changed:
                self.db.execute("UPDATE records SET updated = ? WHERE id = ?", (_iso(self.clock()), rid))
        self._tx(do, rid)
        return changed

    def set_status(self, rid, status):
        self.get(rid)
        self._tx(lambda: self.db.execute("UPDATE records SET status = ?, updated = ? WHERE id = ?",
                                         (status, _iso(self.clock()), rid)), rid)
        return self.get(rid)

    def delete(self, rid):
        r = self.get(rid)
        self.db.execute("DELETE FROM records WHERE id = ?", (rid,))
        return {"record_id": rid, "artist": r["artist"], "title": r["title"]}

    def exists(self, rid):
        return self.db.execute("SELECT 1 FROM records WHERE id = ?", (rid,)).fetchone() is not None

    def find_release(self, release):
        """The record whose pressing is `release` (mb:<id> / discogs:<id>), or None."""
        r = self.db.execute("SELECT id FROM records WHERE release = ? OR id = ?", (release, release)).fetchone()
        return self.get(r["id"]) if r else None

    # ---------- outbox ----------
    def outbox_put(self, event_in):
        self.db.execute("INSERT INTO outbox(body, created) VALUES (?, ?)", (json.dumps(event_in), _iso(self.clock())))

    def outbox_peek(self, limit=100):
        return [(r["id"], json.loads(r["body"])) for r in
                self.db.execute("SELECT id, body FROM outbox ORDER BY id LIMIT ?", (limit,))]

    def outbox_done(self, oid):
        self.db.execute("DELETE FROM outbox WHERE id = ?", (oid,))

    # ---------- feed ----------
    def kv_get(self, k, default=None):
        r = self.db.execute("SELECT v FROM kv WHERE k = ?", (k,)).fetchone()
        return r["v"] if r else default

    def kv_set(self, k, v):
        self.db.execute("INSERT OR REPLACE INTO kv(k, v) VALUES (?, ?)", (k, v))

    def kv_prefix(self, prefix):
        return [(r["k"], r["v"]) for r in self.db.execute("SELECT k, v FROM kv WHERE k >= ? AND k < ? ORDER BY k",
                                                         (prefix, prefix + "\uffff"))]

    def kv_del(self, k):
        self.db.execute("DELETE FROM kv WHERE k = ?", (k,))

    def feed_put(self, ev):
        """Keep an event, in the order read. An event is known by what it says (ts, type, source, data), not by its
        seq: a replayed event is kept once, while a new log (or an older copy of web-api's) hands out seqs already
        used for other events, and those are kept too. -> True if it was new."""
        return self.db.execute("INSERT OR IGNORE INTO feed(ident, seq, type, play_id, body) VALUES (?,?,?,?,?)",
                               (feed_key(ev), ev["seq"], ev["type"], ev["data"].get("play_id"),
                                json.dumps(ev))).rowcount == 1

    def feed_all(self):
        return [json.loads(r["body"]) for r in self.db.execute("SELECT body FROM feed ORDER BY n")]

    def prev_play(self, play_id):
        """The play that ended last before this one started (None if none)."""
        r = self.db.execute("SELECT play_id FROM feed WHERE type = 'play.ended' AND play_id != ? AND n < "
                            "(SELECT MIN(n) FROM feed WHERE play_id = ?) ORDER BY n DESC LIMIT 1",
                            (play_id, play_id)).fetchone()
        return r["play_id"] if r else None

    def next_play(self, play_id):
        """The play that started first after this one ended (None if none)."""
        r = self.db.execute("SELECT play_id FROM feed WHERE type = 'play.started' AND play_id != ? AND n > "
                            "(SELECT MAX(n) FROM feed WHERE play_id = ?) ORDER BY n LIMIT 1",
                            (play_id, play_id)).fetchone()
        return r["play_id"] if r else None

    def play_at(self, ts):
        """The play whose feed has an event at ts (a candidate's first_heard is its play's first event) -> id | None."""
        if not ts:
            return None
        r = self.db.execute("SELECT play_id FROM feed WHERE play_id IS NOT NULL AND json_extract(body, '$.ts') = ? "
                            "ORDER BY n LIMIT 1", (ts,)).fetchone()
        return r[0] if r else None

    def feed_play(self, play_id):
        return [json.loads(r["body"]) for r in self.db.execute("SELECT body FROM feed WHERE play_id = ? ORDER BY n", (play_id,))]

    # ---------- questions ----------
    def question_add(self, kind, prompt, play_id=None, record_id=None):
        n = self.db.execute("SELECT COUNT(*) FROM questions").fetchone()[0] + 1
        qid, now = f"q-{n}", _iso(self.clock())
        self.db.execute("INSERT INTO questions(id, kind, play_id, prompt, status, created, updated, record_id) "
                        "VALUES (?,?,?,?,'open',?,?,?)", (qid, kind, play_id, prompt, now, now, record_id))
        return self.question(qid)

    def question(self, qid):
        r = self.db.execute("SELECT * FROM questions WHERE id = ?", (qid,)).fetchone()
        if r is None:
            raise NotFound(qid)
        return {k: r[k] for k in r.keys()}

    def questions(self, status="open", play_id=None):
        """status None: every question, whatever became of it."""
        q, args = "SELECT * FROM questions WHERE coalesce(?, status) = status", [status]
        if play_id is not None:
            q, args = q + " AND play_id = ?", args + [play_id]
        return [{k: r[k] for k in r.keys()} for r in self.db.execute(q + " ORDER BY created, id", args)]

    def question_set(self, qid, status, answer=None):
        self.db.execute("UPDATE questions SET status = ?, answer = ?, updated = ? WHERE id = ?",
                        (status, json.dumps(answer) if answer is not None else None, _iso(self.clock()), qid))

    def mark_committed(self, rid, rule, play_id):
        self.db.execute("UPDATE records SET committed_rule = ?, committed_play = ? WHERE id = ?", (rule, play_id, rid))

    def set_candidate(self, rid, evidence, heard):
        self.db.execute("UPDATE records SET evidence = ?, heard = ?, updated = ? WHERE id = ?",
                        (json.dumps(evidence), json.dumps(heard), _iso(self.clock()), rid))

    def recognized(self, play_id):
        """What a recognizer heard during a play, in track order: [(title, artist, album, record_id)]."""
        out = {}
        for ev in self.feed_play(play_id):
            d = ev["data"]
            if ev["type"] == "track.identified" and d.get("method") == "recognizer":
                t = d["track"]
                out[d["index"]] = (t["title"], t.get("artist", ""), t.get("album"), t.get("record_id"))
        return [out[i] for i in sorted(out)]

    def next_local_id(self):
        """A local:N nobody has been given: reserved as it is handed out (kv local_seq, under the store's lock), so
        two records made at once never get the same one. One whose record was never added is a gap, not reused."""
        ns = [int(r["id"].split(":", 1)[1]) for r in self.db.execute("SELECT id FROM records WHERE id LIKE 'local:%'")
              if r["id"].split(":", 1)[1].isdigit()]
        n = max(max(ns, default=0), int(self.kv_get("local_seq", "0"))) + 1
        self.kv_set("local_seq", str(n))
        return f"local:{n}"

    # ---------- label calls to the identifier ----------
    def label_put(self, play_id, body):
        self.db.execute("INSERT INTO label_outbox(play_id, body, created) VALUES (?,?,?)",
                        (play_id, json.dumps(body), _iso(self.clock())))

    def label_peek(self):
        return [(r["id"], r["play_id"], json.loads(r["body"])) for r in self.db.execute("SELECT * FROM label_outbox ORDER BY id")]

    def label_done(self, oid):
        self.db.execute("DELETE FROM label_outbox WHERE id = ?", (oid,))

    # ---------- lookup cache ----------
    def cache_get(self, url, max_age_s=None):
        r = self.db.execute("SELECT body, fetched FROM cache WHERE url = ?", (url,)).fetchone()
        if r is None:
            return None
        if max_age_s is not None:
            age = self.clock() - datetime.fromisoformat(r["fetched"].replace("Z", "+00:00")).timestamp()
            if age > max_age_s:
                return None
        return r["body"]

    def cache_put(self, url, body):
        self.db.execute("INSERT OR REPLACE INTO cache(url, body, fetched) VALUES (?,?,?)", (url, body, _iso(self.clock())))


def feed_key(ev):
    """An event's identity in the catalog's feed: a hash of what it says, seq and v left out."""
    what = {k: ev.get(k) for k in ("ts", "type", "source", "data")}
    return hashlib.sha256(json.dumps(what, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def album_doc(r, play=None):
    """Store row -> catalog.json album (play stats from a plays.json entry, if given)."""
    play = play or {}
    heard = set(play.get("heard", []))
    out = {"id": r["id"], "kind": r["kind"], "rpm": r["rpm"], "added": r["added"],
           **({"visitor": True} if r["visitor"] else {}),
           "artist": r["artist"], "title": r["title"], "year": r["year"], "cover": r["cover"],
           **({"release": r["release"]} if r.get("release") else {}),
           "tracks": [{"n": t["n"], "title": t["title"], **({"len": t["len"]} if t.get("len") else {}),
                       "heard": i in heard} for i, t in enumerate(r["tracks"])],
           "last_played": play.get("last_played"), "plays": play.get("plays", 0),
           "shelf": r["shelf"], "shelf_pos": r["shelf_pos"], "genre": r["genre"], "styles": r["styles"],
           "musicbrainz": r["musicbrainz"]}
    if r.get("genres") is not None:
        out["genres"] = r["genres"]
    return out


def _serialised(fn):
    @functools.wraps(fn)
    def locked(self, *a, **kw):
        with self._lock:
            return fn(self, *a, **kw)
    return locked


# Every store operation holds the store's lock (re-entrant: operations call each other), so a read never sees
# another thread's half-finished transaction and two transactions never overlap on the one connection.
for _name, _fn in list(vars(CatalogStore).items()):
    if callable(_fn) and not _name.startswith("__"):
        setattr(CatalogStore, _name, _serialised(_fn))
