"""Following the feed (docs/outputs.md).

``Follower.step()`` reads the next page of ``GET /events?since=N`` and offers every event to every sink. The position
is kept in ``<data>/cursor.json``, so a restart carries on where it stopped. A follower with no position starts at
the **end** of the feed: an output that was just switched on must not replay last week's events to a phone. If the
feed purged events it hadn't read (``since < oldest_seq - 1``), it skips ahead and says so.

``Sink`` runs its own worker thread over a queue: ``offer()`` never blocks. ``latest_only`` sinks (the stream title)
keep just the newest event waiting: only the last title matters. A failed event is retried ``retries`` times with
a backoff, then dropped and counted; the sink carries on with the next.
"""
from __future__ import annotations

import fnmatch
import json
import os
import queue
import threading
import time
from pathlib import Path

import needlestack.contracts as vc


class Sink:
    name = "sink"
    latest_only = False
    retries = 2
    backoff_s = 2.0

    def __init__(self, types=("*",), log=print, sync=False):
        self.types = list(types) or ["*"]
        self.log = log
        self.sync = sync
        self.sent = self.failed = self.dropped = 0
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
        return {"name": self.name, "sent": self.sent, "failed": self.failed, "error": self.error}


def http_fetch(web_api, timeout=30, opener=None):
    import urllib.request
    opener = opener or urllib.request.urlopen

    def fetch(since, limit=500):
        with opener(f"{web_api.rstrip('/')}/events?since={since}&limit={limit}", timeout=timeout) as r:
            return json.load(r)
    return fetch


class Follower:
    def __init__(self, fetch, sinks, data_dir=None, log=print):
        self.fetch, self.sinks, self.log = fetch, list(sinks), log
        self.cursor = Path(data_dir) / "cursor.json" if data_dir else None
        self.since = self._load()
        self.error, self.last_ok = None, None

    def _load(self):
        if self.cursor is None:
            return None
        try:
            return int(json.loads(self.cursor.read_text())["since"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _save(self):
        if self.cursor is not None:
            self.cursor.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cursor.with_suffix(".tmp")
            tmp.write_text(json.dumps({"since": self.since}))
            os.replace(tmp, self.cursor)

    def step(self, max_pages=20):
        """Read what's new; -> events offered. Raises nothing: a feed error is kept in .error."""
        n = 0
        try:
            if self.since is None:                       # first start: from now on, no replay
                page = self.fetch(0, 1)
                self.since = int(page.get("last_seq") or 0)
                self._save()
                self.log(f"outputs: following the feed from seq {self.since}")
            for _ in range(max_pages):
                page = self.fetch(self.since)
                oldest = int(page.get("oldest_seq") or 1)
                if self.since < oldest - 1:
                    self.log(f"outputs: events {self.since + 1}..{oldest - 1} were purged before they were read")
                evs = page.get("events") or []
                for ev in evs:
                    try:
                        ev = vc.receive_event(ev)
                    except vc.ContractError as e:
                        self.log(f"outputs: skipping event {ev.get('seq')}: {e}")
                        ev = None
                    if ev is not None:
                        for s in self.sinks:
                            s.offer(ev)
                        n += 1
                if evs:
                    self.since = max(self.since, int(evs[-1]["seq"]))
                    self._save()
                if len(evs) < 500:
                    break
            self.error, self.last_ok = None, time.time()
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"[:200]
        return n

    def run(self, every_s=2.0):
        while True:
            self.step()
            time.sleep(every_s)
