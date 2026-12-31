"""Following the feed (docs/outputs.md).

``Follower`` is the shared follower (``needlestack.follow``) with its position in ``<data>/cursor.json``, so a
restart carries on where it stopped. With no position it starts at the **end** of the feed: an output that was just
switched on must not replay last week's events to a phone. Purged events it never read are reported the shared way.

What a sink needs: ``fresh_s = N`` (``fresh(N)``: an event more than N s old is counted and never handed to the
sink, so a feed that was down for an hour doesn't push old news), ``latest_only`` (``latest``: only the newest
waiting event matters), or neither (``every``). The age limit lives here, once, not in each sink.

``Sink`` runs its own worker thread over a queue: ``offer()`` never blocks. ``latest_only`` sinks (the stream title)
keep just the newest event waiting: only the last title matters. A failed event is retried ``retries`` times with
a backoff, then dropped and counted; the sink carries on with the next.
"""
from __future__ import annotations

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

    def __init__(self, types=("*",), log=print, sync=False):
        self.types = list(types) or ["*"]
        self.log = log
        self.sync = sync
        if not hasattr(self, "clock"):
            self.clock = time.time
        self.sent = self.failed = self.dropped = self.stale = 0
        self.error, self.last_ok = None, None
        self._q = queue.Queue()
        self._latest = None
        self._lock = threading.Lock()
        if not sync:
            threading.Thread(target=self._run, daemon=True, name=f"sink-{self.name}").start()

    def wants(self, ev):
        return any(fnmatch.fnmatchcase(ev["type"], p) for p in self.types)

    def offer(self, ev):
        if not self.wants(ev):
            return
        if self.fresh_s is not None and self.clock() - _ts(ev) > self.fresh_s:
            self.stale += 1                              # not news any more: never handed to the sink
            return
        if self.sync:
            return self._deliver(ev)
        if self.latest_only:
            with self._lock:
                if self._latest is not None:
                    self.dropped += 1
                self._latest = ev
            self._q.put(None)
        else:
            self._q.put(ev)

    def _run(self):
        while True:
            ev = self._q.get()
            if ev is None:
                with self._lock:
                    ev, self._latest = self._latest, None
                if ev is None:
                    continue
            self._deliver(ev)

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
        return {"name": self.name, "sent": self.sent, "failed": self.failed, "error": self.error, "stale": self.stale,
                "need": need_of(self)}


def need_of(sink):
    """every / fresh(N) / latest: what a sink needs of the feed (docs/interfaces.md)."""
    if sink.fresh_s is not None:
        return f"fresh({sink.fresh_s:g})"
    return "latest" if sink.latest_only else sink.need


class Follower(_Follower):
    """The shared follower (needlestack.follow) with the outputs' position file, <data>/cursor.json, starting at the
    end of the feed the first time."""

    def __init__(self, fetch, sinks, data_dir=None, log=print, name="outputs"):
        pos = FilePosition(Path(data_dir) / "cursor.json") if data_dir else None
        super().__init__(fetch, sinks, pos, first="end", name=name, log=log)

    def needs_every(self):
        return any(need_of(s) == "every" for s in self.sinks)
