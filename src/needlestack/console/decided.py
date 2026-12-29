"""What you decided on the console, so a card you acted on stays out of the way while the change works through
(decision 88).

A change goes through other components before its card goes: a name goes to the fingerprint store, then the archive
keeper files the recording on its next run (within 5 minutes). Meanwhile the card would still look undecided, and
deciding it again is wasted work, or worse. So every action from Review is remembered here (console state only, like
the set planner) by what it was about: ``rec:<play id>`` (a recording) or ``item:<review id>`` (a question).

- For HIDE_S (30 minutes) the card is hidden. Review's "Recently decided" line lists it with what you chose and when.
- After that, if it is still there, it comes back marked: you chose X at HH:MM and it hasn't happened.
- Once it's gone from Review (the change is done) its entry is dropped. KEEP_S (a day) is the most any entry stays."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

HIDE_S = 1800
KEEP_S = 86400


class Decided:
    def __init__(self, path, clock=time.time):
        self.path, self.clock = Path(path), clock
        self._lock = threading.Lock()
        try:
            self.items = json.loads(self.path.read_text())
            if not isinstance(self.items, dict):
                self.items = {}
        except (OSError, ValueError):
            self.items = {}

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.items))
        os.replace(tmp, self.path)

    def add(self, keys, what, quiet=False):
        """quiet = "not now" (a skip): hidden for HIDE_S, then back without the "hasn't happened" mark."""
        keys = [k for k in dict.fromkeys(keys) if k]
        if not keys:
            return
        with self._lock:
            for k in keys:
                self.items[k] = {"at": self.clock(), "what": str(what)[:300], **({"quiet": True} if quiet else {})}
            self._save()

    def forget(self, *keys):
        with self._lock:
            hit = [k for k in keys if self.items.pop(k, None) is not None]
            if hit:
                self._save()
        return bool(hit)

    def get(self, *keys):
        """The newest entry among these keys, or None."""
        hits = [self.items[k] for k in keys if k in self.items]
        return max(hits, key=lambda x: x["at"]) if hits else None

    def hidden(self, *keys):
        d = self.get(*keys)
        return d if d and self.clock() - d["at"] < HIDE_S else None

    def stale(self, *keys):
        d = self.get(*keys)
        return d if d and not d.get("quiet") and self.clock() - d["at"] >= HIDE_S else None

    def settle(self, present):
        """Drop entries whose card is gone (the change is done) and any older than KEEP_S. present = every key Review
        shows now; call it only when both lists were read."""
        now = self.clock()
        with self._lock:
            gone = [k for k, v in self.items.items() if k not in present or now - v["at"] >= KEEP_S]
            for k in gone:
                del self.items[k]
            if gone:
                self._save()
