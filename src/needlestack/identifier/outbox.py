"""Where the identifier's events go (docs/identifier.md, "Interfaces").

``Outbox``: events wait in SQLite (``<data>/outbox.sqlite3``) until web-api takes them, in order; at most
``outbox_max`` are kept (the oldest go first: a feed that was down for a week loses its oldest, not its newest).
Every event is checked against the contract before it is queued: a bad one is a bug, logged and never sent.
``JsonlFeed``: staging mode. Events are appended to a file and sent nowhere, so a staging run can't contradict the real
feed; ``needlestack.identifier.compare`` reads the file beside the real feed.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

import needlestack.contracts as vc

SOURCE = "identifier"


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def envelope(typ, data, ts):
    ev = {"v": 1, "ts": iso(ts), "type": typ, "source": SOURCE, "data": data}
    vc.validate("api#/$defs/event_in", ev)
    vc.validate("event", {**ev, "seq": 1})        # the typed data, as the feed will check it
    return ev


class Outbox:
    def __init__(self, path, send=None, max_n=100_000, log=print):
        self.c = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.c.execute("PRAGMA journal_mode=WAL")
        self.c.execute("CREATE TABLE IF NOT EXISTS outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL)")
        self.send, self.max_n, self.log = send, max_n, log
        self.lock = threading.Lock()
        self.error = None

    def emit(self, typ, data, ts):
        try:
            ev = envelope(typ, data, ts)
        except vc.ContractError as e:
            self.log(f"identifier: not sending a {typ} that breaks the contract: {e}")
            return None
        with self.lock:
            self.c.execute("INSERT INTO outbox (body) VALUES (?)", (json.dumps(ev),))
            n = self.depth()
            if n > self.max_n:
                self.c.execute("DELETE FROM outbox WHERE id IN (SELECT id FROM outbox ORDER BY id LIMIT ?)",
                               (n - self.max_n,))
        return ev

    def depth(self):
        return self.c.execute("SELECT count(*) FROM outbox").fetchone()[0]

    def flush(self, limit=500):
        """Deliver in order; stop at the first failure (kept for next time). -> events sent."""
        if self.send is None:
            return 0
        n = 0
        with self.lock:
            rows = self.c.execute("SELECT id, body FROM outbox ORDER BY id LIMIT ?", (limit,)).fetchall()
        for oid, body in rows:
            try:
                self.send(json.loads(body))
            except Exception as e:
                self.error = f"{type(e).__name__}: {e}"[:200]
                return n
            with self.lock:
                self.c.execute("DELETE FROM outbox WHERE id = ?", (oid,))
            self.error = None
            n += 1
        return n


class JsonlFeed:
    def __init__(self, path, log=print):
        self.path, self.log = Path(path), log
        self.lock = threading.Lock()
        self.error = None
        self.n = 0

    def emit(self, typ, data, ts):
        try:
            ev = envelope(typ, data, ts)
        except vc.ContractError as e:
            self.log(f"identifier: a {typ} that breaks the contract: {e}")
            return None
        with self.lock, self.path.open("a") as f:
            f.write(json.dumps(ev) + "\n")
            self.n += 1
        return ev

    def depth(self):
        return 0

    def flush(self, limit=500):
        return 0


class MemoryFeed:
    """Tests: events in a list."""

    def __init__(self):
        self.events, self.error = [], None

    def emit(self, typ, data, ts):
        ev = envelope(typ, data, ts)
        self.events.append(ev)
        return ev

    def depth(self):
        return 0

    def flush(self, limit=500):
        return 0

    def of(self, typ):
        return [e["data"] for e in self.events if e["type"] == typ]
