"""In-memory stand-in for web-api's event log (same interface as needlestack.webapi.eventlog.EventLog).

The feed contract tests run against both, so this fake cannot drift from the real thing."""
from __future__ import annotations

import time
import uuid

from needlestack.contracts import validate
from needlestack.webapi.eventlog import epoch_of, iso


class FakeFeed:
    def __init__(self, retention_days=14, clock=time.time):
        self.retention_days, self.clock = retention_days, clock
        self.log, self._subs, self._seq = [], [], 0
        self.log_id = uuid.uuid4().hex[:16]

    def publish(self, event_in):
        validate("api#/$defs/event_in", event_in)
        ev = {"v": 1, "seq": self._seq + 1, "ts": event_in.get("ts") or iso(self.clock()),
              "type": event_in["type"], "source": event_in["source"], "data": event_in["data"]}
        validate("event", ev)
        self._seq += 1
        self.log.append(ev)
        for fn in list(self._subs):
            fn(ev)
        return ev

    def since(self, seq=0, limit=500):
        evs = [e for e in self.log if e["seq"] > seq][:limit]
        return {"events": evs, "last_seq": self._seq, "oldest_seq": self.log[0]["seq"] if self.log else 0,
                "log": self.log_id}

    def subscribe(self, fn):
        self._subs.append(fn)
        return lambda: self._subs.remove(fn)

    def purge(self, now=None):
        cutoff = (now if now is not None else self.clock()) - self.retention_days * 86400
        before = len(self.log)
        self.log = [e for e in self.log if epoch_of(e["ts"]) >= cutoff]
        return before - len(self.log)

    def close(self):
        pass
