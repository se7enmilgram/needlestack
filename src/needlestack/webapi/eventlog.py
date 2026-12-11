"""web-api's event log: SQLite, seq assigned on accept, age-based retention (default 14 days).

Contract: docs/api.md#feed, tested by tests/contract/test_feed_contract.py (parametrised over
this and tests/fakes FakeFeed)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timezone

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
"""


def iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def epoch_of(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


class EventLog:
    def __init__(self, path=":memory:", retention_days=14, clock=time.time):
        self.retention_days, self.clock = retention_days, clock
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        self._lock, self._subs = threading.Lock(), []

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
            cur = self._db.execute("INSERT INTO events(ts, epoch, type, source, body) VALUES (?,?,?,?,?)",
                                   (ts, epoch_of(ts), draft["type"], draft["source"], json.dumps(draft["data"])))
            self._db.execute("COMMIT")
            ev = dict(draft, seq=cur.lastrowid)
            subs = list(self._subs)
        for fn in subs:
            fn(ev)
        return ev

    def since(self, seq=0, limit=500):
        rows = self._db.execute("SELECT seq, ts, type, source, body FROM events WHERE seq > ? ORDER BY seq LIMIT ?",
                                (seq, limit)).fetchall()
        evs = [{"v": 1, "seq": s, "ts": ts, "type": t, "source": src, "data": json.loads(b)} for s, ts, t, src, b in rows]
        last = self._db.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
        oldest = self._db.execute("SELECT MIN(seq) FROM events").fetchone()[0]
        return {"events": evs, "last_seq": last[0] if last else 0, "oldest_seq": oldest or 0}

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
