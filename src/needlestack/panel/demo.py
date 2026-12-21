"""A demo event source: the testkit's evening (needlestack.testkit.scenario), re-timed to start now and played
`speed` times faster, looping. For trying a panel before anything real is wired up:

    python -m needlestack.panel --demo [--speed 4]
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

from needlestack.testkit import scenario

from .model import ts


def _iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class DemoSource:
    def __init__(self, speed=1.0, clock=time.time, events=None):
        self.speed, self.clock = speed, clock
        self.src = events if events is not None else scenario.evening()
        self.t0 = ts(self.src[0])
        self._restart()

    def _restart(self):
        self.start, self.i = self.clock(), 0

    def poll(self):
        now, out = self.clock(), []
        while self.i < len(self.src):
            e = self.src[self.i]
            at = self.start + (ts(e) - self.t0) / self.speed
            if at > now:
                break
            out.append(dict(e, seq=self.i + 1, ts=_iso(at)))
            self.i += 1
        if self.i >= len(self.src) and now - self.start > (ts(self.src[-1]) - self.t0) / self.speed + 60:
            self._restart()                    # a minute of the last state, then the evening again
        return out
