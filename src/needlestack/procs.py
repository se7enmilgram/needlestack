"""Helpers for components that run a child process (ffmpeg, arecord) and read its output.

- ``Drain(pipe)``: reads a child's stderr in a thread, keeping its last lines, so a chatty child never blocks on a
  full pipe (a child's stderr left unread stops it once the pipe's 64 KB fill).
- ``Watchdog(timeout_s, kill)``: calls ``kill()`` once if ``poke()`` isn't called for ``timeout_s`` (a child that
  stopped sending without exiting), so the caller's restart path runs and its status can go red.
"""
from __future__ import annotations

import collections
import threading
import time


class Drain:
    def __init__(self, pipe, keep=20, name="stderr"):
        self.lines = collections.deque(maxlen=keep)
        self._t = None
        if pipe is not None:
            self._t = threading.Thread(target=self._run, args=(pipe,), daemon=True, name=name)
            self._t.start()

    def _run(self, pipe):
        try:
            for raw in pipe:
                line = (raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw)).strip()
                if line:
                    self.lines.append(line)
        except (OSError, ValueError):
            pass

    def tail(self, wait_s=1.0):
        """The last line (after waiting up to wait_s for the child's end of the pipe), or ""."""
        if self._t is not None:
            self._t.join(wait_s)
        return self.lines[-1] if self.lines else ""


class Watchdog:
    def __init__(self, timeout_s, kill, clock=time.monotonic):
        self.timeout_s, self.kill, self.clock = timeout_s, kill, clock
        self.last, self.fired = clock(), False
        self._done = threading.Event()
        threading.Thread(target=self._run, daemon=True, name="watchdog").start()

    def poke(self):
        self.last = self.clock()

    def _run(self):
        while not self._done.wait(min(1.0, self.timeout_s / 4)):
            if self.clock() - self.last > self.timeout_s:
                self.fired = True
                try:
                    self.kill()
                except OSError:
                    pass
                return

    def close(self):
        self._done.set()
