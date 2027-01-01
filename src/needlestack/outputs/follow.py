"""Following the feed (docs/outputs.md).

``Follower`` is the shared follower (``needlestack.follow``) with its position in ``<data>/cursor.json``, so a
restart carries on where it stopped. With no position it starts at the **end** of the feed: an output that was just
switched on must not replay last week's events to a phone. Purged events it never read are reported the shared way.

What a sink needs: ``fresh_s = N`` (``fresh(N)``: an event more than N s old is counted and never handed to the
sink, so a feed that was down for an hour doesn't push old news), ``latest_only`` (``latest``: only the newest
waiting event matters), or neither (``every``). The age limit lives here, once, not in each sink.

``Sink`` runs its own worker thread over a queue: ``offer()`` never blocks. ``latest_only`` sinks (the stream title)
keep just the newest event waiting: only the last title matters. A failed event is retried ``retries`` times with
a backoff, then dropped and counted; the sink carries on with the next. A failure after delivery (the position
can't be saved: a full disk, a read-only remount) is logged and shown on the sink's status; the worker carries on
and the next event it finishes saves the position again.

**Nothing queued is lost on a restart.** The position kept in ``cursor.json`` is the lowest event some sink still
has waiting (less one), not how far the feed was read; with it, each sink's last finished seq (``delivered``, only
while it is ahead of the position), so a restart hands each sink what it hadn't finished and nothing it had. The
one event a sink was delivering when the runner died can be delivered again (at least once for that one). A
sink's queue is bounded (``max_queue``): when one is full the follower stops reading the feed until it drains,
rather than drop anything.
"""
from __future__ import annotations

import collections
import fnmatch
import queue
import threading
import time
from datetime import datetime
from pathlib import Path

from needlestack.follow import FilePosition, Follower as _Follower, http_fetch

__all__ = ["Sink", "Follower", "http_fetch", "need_of"]


def _ts(ev):
    return datetime.fromisoformat(ev["ts"].replace("Z", "+00:00")).timestamp()


class Sink:
    name = "sink"
    latest_only = False
    fresh_s = None          # fresh(N): events older than this many seconds are not news (counted, never handled)
    need = "every"          # what a sink with neither fresh_s nor latest_only needs; "latest" for state mirrors
    retries = 2
    backoff_s = 2.0
    max_queue = 1000        # events waiting at most; a full sink stops the follower reading (never drops)

    def __init__(self, types=("*",), log=print, sync=False):
        self.types = list(types) or ["*"]
        self.log = log
        self.sync = sync
        if not hasattr(self, "clock"):
            self.clock = time.time
        self.sent = self.failed = self.dropped = self.stale = 0
        self.error, self.last_ok = None, None
        self.run_error = None       # the worker's last failure outside delivery (saving the position), until one works
        self.done_seq = 0           # the last seq this sink finished (delivered or gave up on); skipped if offered again
        self._q = queue.Queue()
        self._latest = None         # latest_only: (epoch, event) waiting
        self._pending = collections.deque()     # seqs queued or in flight, oldest first
        self._epoch = 0             # bumped by reset(): a delivery from before it doesn't move done_seq
        self._on_done = None        # the follower's hook: a sink finished an event, so the position may move on
        self._lock = threading.Lock()
        if not sync:
            threading.Thread(target=self._run, daemon=True, name=f"sink-{self.name}").start()

    def wants(self, ev):
        return any(fnmatch.fnmatchcase(ev["type"], p) for p in self.types)

    def offer(self, ev):
        seq = ev.get("seq")
        if seq is not None and seq <= self.done_seq:
            return                                       # finished before a restart: not again
        if not self.wants(ev):
            return
        if self.fresh_s is not None and self.clock() - _ts(ev) > self.fresh_s:
            self.stale += 1                              # not news any more: never handed to the sink
            return
        if self.sync:
            ok = self._deliver(ev)
            with self._lock:
                if seq is not None:
                    self.done_seq = max(self.done_seq, seq)    # the follower saves its position right after
            return ok
        with self._lock:
            epoch = self._epoch
            if seq is not None:
                self._pending.append(seq)
            if self.latest_only:
                if self._latest is not None:
                    self.dropped += 1
                    old = self._latest[1].get("seq")
                    if old is not None and old in self._pending:
                        self._pending.remove(old)      # superseded: it counts as finished
                self._latest = (epoch, ev)
        self._q.put(None if self.latest_only else (epoch, ev))

    def ready(self):
        """False while this many events are waiting: the follower stops reading until the sink catches up."""
        with self._lock:
            return len(self._pending) < self.max_queue

    def low_water(self):
        """-> the seq before the oldest event still waiting here, or None when nothing waits."""
        with self._lock:
            return self._pending[0] - 1 if self._pending else None

    def waiting(self):
        with self._lock:
            return len(self._pending)

    def reset(self, upto):
        """The feed moved (another log, or back to its end): forget what's waiting and finish at most ``upto``."""
        with self._lock:
            self._epoch += 1
            self._pending.clear()
            self.done_seq = min(self.done_seq, upto)

    def _finished(self, epoch, seq):
        if seq is None:
            return
        with self._lock:
            if epoch != self._epoch:
                return
            if seq in self._pending:
                self._pending.remove(seq)
            self.done_seq = max(self.done_seq, seq)
        if self._on_done:
            self._on_done(self)

    def _run(self):
        while True:
            try:
                self._run_one()
                if self.run_error:
                    self.log(f"outputs: {self.name}: working again")
                self.run_error = None
            except Exception as e:                       # the position couldn't be saved (a full disk, ...): say
                msg = f"{type(e).__name__}: {e}"[:200]   # so and carry on; the next finish saves it again
                if msg != self.run_error:
                    self.log(f"outputs: {self.name}: {msg}; carrying on")
                self.run_error = msg

    def _run_one(self):
        item = self._q.get()
        if item is None:
            with self._lock:
                item, self._latest = self._latest, None
            if item is None:
                return
        epoch, ev = item
        self._deliver(ev)
        self._finished(epoch, ev.get("seq"))

    def _deliver(self, ev):
        for attempt in range(self.retries + 1):
            try:
                self.handle(ev)
                self.sent += 1
                self.error, self.last_ok = None, time.time()
                return True
            except Exception as e:
                self.error = f"{type(e).__name__}: {e}"[:200]
                if attempt < self.retries and not self.sync:
                    time.sleep(self.backoff_s * (attempt + 1))
        self.failed += 1
        self.log(f"outputs: {self.name}: gave up on a {ev['type']} ({self.error})")
        return False

    def handle(self, ev):            # pragma: no cover - subclasses
        raise NotImplementedError

    def status(self):
        error = self.error or (f"position not saved: {self.run_error}" if self.run_error else None)
        return {"name": self.name, "sent": self.sent, "failed": self.failed, "error": error, "stale": self.stale,
                "need": need_of(self), "waiting": self.waiting()}


def need_of(sink):
    """every / fresh(N) / latest: what a sink needs of the feed (docs/interfaces.md)."""
    if sink.fresh_s is not None:
        return f"fresh({sink.fresh_s:g})"
    return "latest" if sink.latest_only else sink.need


class _HeldPosition:
    """The position a restart resumes from: how far the feed was read, held back to the oldest event a sink still
    has waiting; with each sink's last finished seq while that is ahead of it (so it isn't handed the event again)."""

    def __init__(self, inner, sinks):
        self.inner, self.sinks, self.lock = inner, sinks, threading.Lock()
        self.read = inner.since()

    def since(self):
        return self.inner.since()

    def missed(self):
        return self.inner.missed()

    def log(self):
        return self.inner.log()

    def delivered(self):
        return dict(self.inner.doc.get("delivered") or {})

    def save(self, since=None, gap=None, log=None):
        with self.lock:
            if since is not None:
                self.read = since
            stored = None
            if self.read is not None:
                lows = [lw for lw in (s.low_water() for s in self.sinks) if lw is not None]
                stored = min([self.read, *lows])
                ahead = {s._key: s.done_seq for s in self.sinks if s.done_seq > stored}
                if ahead:
                    self.inner.doc["delivered"] = ahead
                else:
                    self.inner.doc.pop("delivered", None)
            self.inner.save(since=stored, gap=gap, log=log)


class Follower(_Follower):
    """The shared follower (needlestack.follow) with the outputs' position file, <data>/cursor.json, starting at the
    end of the feed the first time, and never further on than the oldest event a sink hasn't finished."""

    def __init__(self, fetch, sinks, data_dir=None, log=print, name="outputs"):
        from needlestack.follow import MemoryPosition
        inner = FilePosition(Path(data_dir) / "cursor.json") if data_dir else MemoryPosition()
        sinks = list(sinks)
        pos = _HeldPosition(inner, sinks)
        done, seen = pos.delivered(), {}
        for s in sinks:
            n = seen[s.name] = seen.get(s.name, 0) + 1
            s._key = s.name if n == 1 else f"{s.name} #{n}"
            s.done_seq = max(s.done_seq, int(done.get(s._key, 0)))
            s._on_done = self._sink_done
        super().__init__(fetch, sinks, pos, first="end", name=name, log=log)

    def _sink_done(self, sink):
        if self.position.read is not None:
            self.position.save()

    def _moved(self, page):
        moved = super()._moved(page)
        if moved:
            for s in self.sinks:
                s.reset(self.since)
            self.position.save(since=self.since)
        return moved

    def needs_every(self):
        return any(need_of(s) == "every" for s in self.sinks)
