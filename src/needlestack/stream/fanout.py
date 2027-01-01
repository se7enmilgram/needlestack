"""One audio byte stream to many readers (decision 106): the stream component's and capture's encoder output.

`publish(chunk)` never blocks: each reader has its own queue, and a reader more than `max_lag_s` of audio behind is
dropped (its `get` raises `Dropped`), so one slow player never holds up the rest or the source. A new reader starts
with the last `burst_s` of audio, so a player begins at once. `rate_bps` is measured from what is published.
The last `reserved` of `max_readers` are for our own readers (this machine, or a needlestack-* agent: the relay,
hls, the identifier), so listeners relayed by the public component (one reader each) can't crowd them out."""
from __future__ import annotations

import collections
import itertools
import threading
import time

OWN = "needlestack-"
PUBLIC = "needlestack-public"           # public's relay: one reader per internet listener

class Dropped(Exception):
    pass


class Full(Exception):
    pass


class Reader:
    def __init__(self, rid, agent, local, since):
        self.id, self.agent, self.local, self.since = rid, agent, local, since
        self.own = local or (agent.startswith(OWN) and not agent.startswith(PUBLIC))
        self.q, self.queued, self.sent = collections.deque(), 0, 0
        self.cv = threading.Condition()
        self.dropped = None                       # why, once dropped

    def _put(self, chunk, limit):
        with self.cv:
            if self.dropped:
                return False
            if self.queued + len(chunk) > limit:
                self.dropped = "fell behind"
                self.cv.notify_all()
                return False
            self.q.append(chunk)
            self.queued += len(chunk)
            self.cv.notify_all()
            return True

    def get(self, timeout=None):
        """The next chunk; None when nothing arrived within `timeout` (the source is quiet). Raises Dropped."""
        with self.cv:
            if not self.q and not self.dropped:
                self.cv.wait(timeout)
            if self.q:
                b = self.q.popleft()
                self.queued -= len(b)
                self.sent += len(b)
                return b
            if self.dropped:
                raise Dropped(self.dropped)
            return None

    def close(self, why="closed"):
        with self.cv:
            self.dropped = self.dropped or why
            self.cv.notify_all()


class Hub:
    def __init__(self, burst_s=2.0, max_lag_s=10.0, max_readers=64, rate_guess_bps=40_000, clock=time.monotonic,
                 reserved=None):
        self.burst_s, self.max_lag_s, self.max_readers = burst_s, max_lag_s, max_readers
        self.reserved = min(8, max_readers // 4) if reserved is None else reserved
        self.clock = clock
        self.lock = threading.Lock()
        self.readers = {}
        self.burst = collections.deque()
        self.burst_bytes = 0
        self.window = collections.deque()         # (t, bytes) over the last 10 s: the rate
        self.rate_guess = rate_guess_bps          # bytes/s until measured
        self.ids = itertools.count(1)
        self.published = 0
        self.last_at = None
        self.drops = 0

    # ---------- the source side ----------
    def rate_bps(self):
        """Bytes per second over the last 10 s (the guess until there are 2 s of it)."""
        with self.lock:
            if len(self.window) > 1 and self.window[-1][0] - self.window[0][0] >= 2:
                return sum(n for _, n in self.window) / (self.window[-1][0] - self.window[0][0])
            return self.rate_guess

    def publish(self, chunk):
        if not chunk:
            return
        now = self.clock()
        rate = self.rate_bps()
        with self.lock:
            self.published += len(chunk)
            self.last_at = now
            self.window.append((now, len(chunk)))
            while self.window and now - self.window[0][0] > 10:
                self.window.popleft()
            self.burst.append(chunk)
            self.burst_bytes += len(chunk)
            while self.burst and self.burst_bytes - len(self.burst[0]) >= self.burst_s * rate:
                self.burst_bytes -= len(self.burst.popleft())
            readers = list(self.readers.values())
        limit = max(self.max_lag_s * rate, 4 * len(chunk))
        for r in readers:
            if not r._put(chunk, limit):
                self._remove(r, dropped=True)

    # ---------- the reader side ----------
    def add(self, agent="", local=False):
        with self.lock:
            r = Reader(next(self.ids), agent or "", bool(local), time.time())
            if len(self.readers) >= self.max_readers or (not r.own and sum(
                    not x.own for x in self.readers.values()) >= self.max_readers - self.reserved):
                raise Full(f"{self.max_readers} readers already")
            for b in self.burst:
                r.q.append(b)
                r.queued += len(b)
            self.readers[r.id] = r
            return r

    def remove(self, r):
        self._remove(r)

    def _remove(self, r, dropped=False):
        with self.lock:
            if self.readers.pop(r.id, None) is not None and dropped:
                self.drops += 1
        r.close()

    def list(self):
        with self.lock:
            return [{"id": r.id, "agent": r.agent[:200], "local": r.local, "since": r.since, "bytes": r.sent}
                    for r in self.readers.values()]
