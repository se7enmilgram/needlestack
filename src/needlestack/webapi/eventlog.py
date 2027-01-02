"""web-api's event log: SQLite, seq assigned on accept, age-based retention (default 14 days).

- ``log_id``: a random id made with the database and kept in it, on every events page (``log``) and SSE response
  (``X-Event-Log``). A follower that sees it change is reading a different log and starts again from its start.
- seq is never reused, not even after restoring an older copy of the database: the highest seq handed out is also
  kept beside it in ``<db>.highwater`` (backups copy only the database), and on open numbering resumes above it.

Contract: docs/api.md#feed, tested by tests/contract/test_feed_contract.py (parametrised over
this and tests/fakes FakeFeed)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from needlestack import durable
from needlestack.contracts import validate

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  seq     INTEGER PRIMARY KEY AUTOINCREMENT,   -- AUTOINCREMENT: never reused after purge
  ts      TEXT NOT NULL,
  epoch   REAL NOT NULL,
  type    TEXT NOT NULL,
  source  TEXT NOT NULL,
  body    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_epoch ON events(epoch);
CREATE TABLE IF NOT EXISTS log_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""


def iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def epoch_of(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


class EventLog:
    def __init__(self, path=":memory:", retention_days=14, clock=time.time):
        self.retention_days, self.clock = retention_days, clock
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)   # web-api may start before anything made <data>
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        self._db.execute("INSERT OR IGNORE INTO log_meta (k, v) VALUES ('log_id', ?)", (uuid.uuid4().hex[:16],))
        self.log_id = self._db.execute("SELECT v FROM log_meta WHERE k = 'log_id'").fetchone()[0]
        self._hw = None if str(path) == ":memory:" else Path(f"{path}.highwater")
        hw = self._read_hw()
        if hw > self._last():                         # an older copy of the database: never hand out its seqs again
            self._db.execute("DELETE FROM sqlite_sequence WHERE name = 'events'")
            self._db.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('events', ?)", (hw,))
        self._lock, self._subs = threading.RLock(), []

    def _read_hw(self):
        try:
            return int(self._hw.read_text()) if self._hw else 0
        except (OSError, ValueError):
            return 0

    def _last(self):
        r = self._db.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
        return r[0] if r else 0

    def _mark(self, seq):
        if self._hw:
            durable.write_text(self._hw, str(seq))      # fsynced: a power cut can't leave it empty (and seqs reused)

    def publish(self, event_in):
        """event_in (api#/$defs/event_in) -> stored event with seq. Raises ContractError if invalid;
        an invalid event consumes no seq."""
        validate("api#/$defs/event_in", event_in)
        ts = event_in.get("ts") or iso(self.clock())
        draft = {"v": 1, "seq": 1, "ts": ts, "type": event_in["type"], "source": event_in["source"],
                 "data": event_in["data"]}
        validate("event", draft)                                  # before touching the db
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:                                      # any failure (the insert, the mark, the commit): nothing kept
                cur = self._db.execute("INSERT INTO events(ts, epoch, type, source, body) VALUES (?,?,?,?,?)",
                                       (ts, epoch_of(ts), draft["type"], draft["source"], json.dumps(draft["data"])))
                self._mark(cur.lastrowid)             # before the commit: the file may run ahead, never behind
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
            ev = dict(draft, seq=cur.lastrowid)
            subs = list(self._subs)
        for fn in subs:
            fn(ev)
        return ev

    def since(self, seq=0, limit=500):
        with self._lock:                  # one connection shared by every handler thread: never read it concurrently
            rows = self._db.execute("SELECT seq, ts, type, source, body FROM events WHERE seq > ? ORDER BY seq LIMIT ?",
                                    (seq, limit)).fetchall()
            oldest = self._db.execute("SELECT MIN(seq) FROM events").fetchone()[0]
            last = self._last()
        evs = [{"v": 1, "seq": s, "ts": ts, "type": t, "source": src, "data": json.loads(b)} for s, ts, t, src, b in rows]
        return {"events": evs, "last_seq": last, "oldest_seq": oldest or 0, "log": self.log_id}

    def subscribe(self, fn):
        with self._lock:
            self._subs.append(fn)
        return lambda: self._subs.remove(fn)

    def purge(self, now=None):
        cutoff = (now if now is not None else self.clock()) - self.retention_days * 86400
        with self._lock:
            return self._db.execute("DELETE FROM events WHERE epoch < ?", (cutoff,)).rowcount

    def close(self):
        self._db.close()
