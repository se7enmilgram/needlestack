"""Following web-api's event feed (events/1): the one follower every consumer uses (docs/interfaces.md).

    f = Follower(fetch, consumers, position, first="end", name="outputs", log=print)
    f.step()        # read what's new, offer each event to every consumer, keep the position; -> events read

- **Position**: where the follower is, kept by the consumer, so it resumes where it stopped: a file
  (``FilePosition``, the outputs' ``cursor.json``) or the consumer's own database (``KvPosition``, the catalog's
  ``feed_seq``). With no position yet, ``first`` says where to begin: ``"end"`` (an output just switched on must not
  replay last week to a phone) or ``"start"`` (a record-keeper wants everything still in the log).
- **Consumers** have ``offer(event)`` and optionally ``done()`` (after each step). What a consumer needs is its
  own: ``every`` (each event once, however old), ``fresh(N)`` (each event once while it is at most N s old; the
  outputs' ``Sink.fresh_s`` enforces it), or ``latest`` (only the current picture).
- **Gaps**: if web-api purged events the follower never read, it says so one way for every consumer (the same log
  line), counts them in the position (``missed``, ``last_gap``), and carries on after the gap. ``gap_state()`` turns
  that into a status row; a consumer that needs ``every`` shows yellow for a day after a gap.
- **Another log**: every page names its log (``log``, made with web-api's database). The position keeps it; when it
  changes (web-api's database was replaced) the follower logs it and starts again from the start of the new log. A
  position past the log's ``last_seq`` under the same log (a restored copy without its high-water file) moves back
  to ``last_seq``: what the copy holds up to there was already read. Either way the seqs that come next may be ones
  the consumer has seen before, on other events, so a consumer must not key events by seq alone: it must take a
  replayed event calmly and a reused seq as news (the catalog knows an event by what it says, not its seq; outputs'
  ``Sink.reset`` forgets the seqs it finished and ``fresh(N)`` drops old news).
- **Back-pressure**: a consumer with ``ready()`` answering False (its queue is full) stops the step before the next
  event is offered to anyone; the follower reads on from there next step, so nothing is dropped. ``held`` says so.
- Events are read tolerantly (``needlestack.contracts.receive_event``): unknown types are skipped; a broken one is
  logged and skipped. Both still advance the position.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import needlestack.contracts as vc
from needlestack import durable

GAP_WARN_S = 86400.0     # a consumer that needs every event shows yellow this long after a gap


def http_fetch(web_api, timeout=30, opener=None):
    """fetch(since, limit=500) -> an events page from GET /events."""
    import urllib.request
    opener = opener or urllib.request.urlopen

    def fetch(since, limit=500):
        with opener(f"{web_api.rstrip('/')}/events?since={since}&limit={limit}", timeout=timeout) as r:
            return json.load(r)
    return fetch


class FilePosition:
    """{"since": N, "log": id} in a file (plus "missed" / "last_gap" once there has been a gap)."""

    def __init__(self, path):
        self.path = Path(path)
        try:
            self.doc = json.loads(self.path.read_text())
            int(self.doc["since"])
        except (OSError, ValueError, KeyError, TypeError):
            self.doc = {}

    def since(self):
        return int(self.doc["since"]) if "since" in self.doc else None

    def missed(self):
        return int(self.doc.get("missed", 0)), self.doc.get("last_gap")

    def log(self):
        return self.doc.get("log")

    def save(self, since=None, gap=None, log=None):
        if since is not None:
            self.doc["since"] = since
        if log is not None:
            self.doc["log"] = log
        if gap is not None:
            self.doc["missed"] = int(self.doc.get("missed", 0)) + gap["n"]
            self.doc["last_gap"] = gap
        self.path.parent.mkdir(parents=True, exist_ok=True)
        durable.write_text(self.path, json.dumps(self.doc))     # a cursor lost to a power cut would replay the feed


class MemoryPosition(FilePosition):
    """No file: a follower that starts afresh each run."""

    def __init__(self):
        self.doc = {}

    def save(self, since=None, gap=None, log=None):
        if since is not None:
            self.doc["since"] = since
        if log is not None:
            self.doc["log"] = log
        if gap is not None:
            self.doc["missed"] = int(self.doc.get("missed", 0)) + gap["n"]
            self.doc["last_gap"] = gap


class KvPosition:
    """In a consumer's own key-value table (get(key, default) / set(key, value)): the catalog keeps feed_seq beside
    the plays it counts, so the two never disagree."""

    def __init__(self, get, set_, seq_key="feed_seq", missed_key="feed_missed", gap_key="feed_last_gap",
                 log_key="feed_log"):
        self.get, self.set, self.keys = get, set_, (seq_key, missed_key, gap_key, log_key)

    def since(self):
        v = self.get(self.keys[0], None)
        return int(v) if v is not None else None

    def missed(self):
        g = self.get(self.keys[2], None)
        return int(self.get(self.keys[1], "0")), json.loads(g) if g else None

    def log(self):
        return self.get(self.keys[3], None)

    def save(self, since=None, gap=None, log=None):
        if log is not None:
            self.set(self.keys[3], log)
        if since is not None:
            self.set(self.keys[0], str(since))
        if gap is not None:
            self.set(self.keys[1], str(self.missed()[0] + gap["n"]))
            self.set(self.keys[2], json.dumps(gap))


class Follower:
    def __init__(self, fetch, consumers, position=None, first="end", name="feed", log=print, clock=time.time,
                 raise_errors=False):
        assert first in ("end", "start")
        self.fetch, self.consumers, self.name, self.log, self.clock = fetch, list(consumers), name, log, clock
        self.position = position if position is not None else MemoryPosition()
        self.first, self.raise_errors = first, raise_errors
        self.since = self.position.since()
        self.error, self.last_ok = None, None
        self.held = None             # the consumer whose full queue stopped the last step, if one did

    @property
    def sinks(self):                 # the outputs' name for its consumers
        return self.consumers

    def _start(self):
        if self.first == "start":
            self.since = 0
            return
        page = self.fetch(0, 1)
        self.since = int(page.get("last_seq") or 0)
        self.position.save(since=self.since)
        self.log(f"{self.name}: following the feed from seq {self.since}")

    def step(self, max_pages=20):
        """Read what's new; -> events read. A feed error is kept in .error (raised too with raise_errors)."""
        n, held = 0, None
        try:
            if self.since is None:
                self._start()
            for _ in range(max_pages):
                page = self.fetch(self.since)
                vc.validate("api#/$defs/events_page", {**page, "events": []}, mode="tolerant")   # events: one by one
                if self._moved(page):
                    continue
                evs = page.get("events") or []
                oldest = int(page.get("oldest_seq") or 1)
                if evs and self.since < oldest - 1:
                    gap = {"from": self.since + 1, "to": oldest - 1, "n": oldest - 1 - self.since, "at": self.clock()}
                    self.position.save(gap=gap)
                    self.log(f"{self.name}: events {gap['from']}..{gap['to']} ({gap['n']}) were purged by web-api "
                             f"before they were read; carrying on after them")
                for raw in evs:
                    held = next((c for c in self.consumers if not getattr(c, "ready", lambda: True)()), None)
                    if held is not None:
                        break
                    try:
                        ev = vc.receive_event(raw)
                    except vc.ContractError as e:
                        self.log(f"{self.name}: skipping event {raw.get('seq')}: {e}")
                        ev = None
                    if ev is not None:
                        for c in self.consumers:
                            c.offer(ev)
                    self.since = max(self.since, int(raw["seq"]))
                    self.position.save(since=self.since)
                    n += 1
                last = page.get("last_seq")
                if held is not None or not evs or evs[-1]["seq"] >= int(last):
                    break
            if held is not None and self.held is None:
                self.log(f"{self.name}: {getattr(held, 'name', 'a consumer')} has a full queue; "
                         f"reading the feed again when it catches up")
            self.held = held
            self.error, self.last_ok = None, self.clock()
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"[:200]
            if self.raise_errors:
                raise
        finally:
            for c in self.consumers:
                done = getattr(c, "done", None)
                if done:
                    done()
        return n

    def _moved(self, page):
        """A different log, or a position past this one's end: move, save, -> True (fetch again)."""
        log, last, had = page.get("log"), int(page.get("last_seq") or 0), self.position.log()
        if log and log != had:
            self.position.save(log=log)                 # the first page naming its log: just remember it
            if had is not None:
                self.log(f"{self.name}: web-api's event log changed ({had} -> {log}); reading it from its start")
                self.since = 0
                self.position.save(since=0)
                return True
        if self.since > last:
            self.log(f"{self.name}: position {self.since} is past the event log's end ({last}): an older copy of it; "
                     f"carrying on from {last}")
            self.since = last
            self.position.save(since=last)
            return True
        return False

    def gap_state(self, every=True):
        """-> (detail row, color, reason or None): events this follower never saw. Yellow for GAP_WARN_S after a gap
        when a consumer needs every event; a fresh/latest consumer just notes it."""
        missed, last = self.position.missed()
        if not missed:
            return ("missed events", 0, "green"), "green", None
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(last["at"])) if last else "?"
        text = f"{missed} in all; last {last['from']}..{last['to']} at {when}" if last else f"{missed} in all"
        recent = bool(last) and self.clock() - last["at"] < GAP_WARN_S
        color = "yellow" if every and recent else "green"
        reason = f"{last['n']} event(s) were purged by web-api before they were read ({when})" if color == "yellow" else None
        return ("missed events", text, color), color, reason

    def run(self, every_s=2.0):
        while True:
            self.step()
            time.sleep(every_s)
