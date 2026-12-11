"""In-memory stand-in for web-api's event feed, for consumer tests.

Implements the feed contract from docs/api.md without HTTP: publish() assigns seq/ts and rejects
anything that is not a valid event; since(n) is the catch-up read; subscribe() is the live read.
Real web-api is tested against the same contract tests (tests/contract/test_feed_contract.py).
"""
from __future__ import annotations

from datetime import datetime, timezone

from vinyl_contracts import validate


class FakeFeed:
    def __init__(self, retain=10_000):
        self.log, self.retain, self._subs, self._seq = [], retain, [], 0

    def publish(self, type, source, data, ts=None):
        self._seq += 1
        ev = {"v": 1, "seq": self._seq, "type": type, "source": source, "data": data,
              "ts": ts or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
        try:
            validate("event", ev)
        except Exception:
            self._seq -= 1
            raise
        self.log.append(ev)
        del self.log[:-self.retain]
        for fn in list(self._subs):
            fn(ev)
        return ev

    def since(self, seq=0):
        return [e for e in self.log if e["seq"] > seq]

    def subscribe(self, fn):
        self._subs.append(fn)
        return lambda: self._subs.remove(fn)
