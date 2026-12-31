"""The panel host: events + questions -> screens -> serial; touches -> answerQuestion.

Runs next to the panel (it needs the USB port). Reads only contract operations: web-api's event feed (or another
source), the catalog's listQuestions / getCatalog, and answerQuestion (admin) when a button answers one."""
from __future__ import annotations

import collections
import logging
import queue
import threading
import time

from . import art
from .link import Link, wait_ready
from .model import Model, Settings, buttons

log = logging.getLogger("needlestack.panel")

RESEND_S = 30.0        # re-send the screen this often even if unchanged (the panel's clock drifts)
PING_S = 5.0
DEAD_S = 15.0          # no pong this long: the panel is gone, reconnect
QUESTIONS_S = 30.0     # listQuestions this often (and right after a play ends)
CHECK_S = 180.0        # this long after a play starts / ends or a track is named: is the screen what the events say?
RECHECK_S = 30.0       # a mismatch counts only if it's still there this much later (a "Saved" note, a question)
NET_STALL_S = 300.0    # background: the network thread hasn't come round in this long
SCREEN_EVENTS = ("play.started", "play.ended", "track.identified", "stream.changed")


class Stuck(Exception):
    """The host stopped following its events (2026-12-23: the screen froze while the host and panel both ran). run()
    exits non-zero so the service manager restarts it, which is what fixed it by hand."""


def _replay(m, events, base=None):
    """A fresh Model fed the same start (a `now` document) and events, carrying over only what isn't from them
    (questions on screen, dismissals, a note): what the screen ought to be."""
    from .model import Model
    f = Model(m.s)
    f.length = m.length
    if base:
        f.seed(base)
    for e in events:
        f.event(e)
    f.shown, f.open_q, f.dismissed, f.note = dict(m.shown), dict(m.open_q), set(m.dismissed), m.note
    return f


def _key(screen):
    return {k: v for k, v in screen.items() if k not in ("elapsed_s", "remaining_s")}


class Host:
    def __init__(self, source, api, link: Link, settings: Settings, art_base="", brightness=80,
                 clock=time.time, mono=time.monotonic, background=False):
        """background=True (run()): the event source, the catalog, questions and answers are read in a thread, so a
        slow or unreachable server never stalls the screen. False (tests): inline, in step()."""
        self.source, self.api, self.link, self.clock, self.mono = source, api, link, clock, mono
        self.background, self.inbox, self.jobs = background, queue.Queue(), queue.Queue()
        self.m = Model(settings)
        self.m.length = self._length
        self.art_base, self.brightness = art_base, brightness
        self.seq, self.sent, self.sent_at = 0, None, 0.0
        self.art_px, self.art_sent, self.art_cache = 0, None, {}
        self.pinged, self.waiting, self.ping_n = -1e9, None, 0   # waiting: when the oldest unanswered ping went
        self.q_at = -1e9
        self.records, self.records_at = {}, 0.0
        self._fetching = set()
        self.recent = collections.deque(maxlen=500)   # events, for the watchdog's replay
        self.base, self.started = None, False         # the `now` the model started from (while recent reaches it)
        self.check_at, self.mismatch = None, False
        self.net_beat = self.mono()
        self.ready, self.pong_at, self.net_err, self.reset_wanted = None, None, None, False
        self.listen, self.token = "", None        # component status + actions (run() serves them when listen is set)

    # ---------- catalog ----------
    def _catalog(self, fetch=True):
        if self.background and not fetch:
            return self.records
        now = self.mono()
        if now - self.records_at > 600 or not self.records:
            self.records_at = now if self.records else now - 540
            try:
                st, out = self.api("getCatalog")
                if st == 200:
                    self.records = {a["id"]: a for a in out.get("albums") or [] if a.get("id")}
                    self.records_at = now
            except Exception as e:
                log.info("catalog unavailable: %s", e)
        return self.records

    def _length(self, track):
        rec = self._catalog(fetch=False).get(track.get("record_id") or "")
        for t in (rec or {}).get("tracks") or []:
            if track.get("n") and t.get("n") == track["n"]:
                return t.get("len")
        return None

    # ---------- questions ----------
    def _questions(self, force=False):
        now = self.mono()
        if not force and now - self.q_at < QUESTIONS_S:
            return
        self.q_at = now
        try:
            st, out = self.api("listQuestions")
            if st == 200:
                self._deliver(("questions", out.get("questions") or []))
        except Exception as e:
            log.info("questions unavailable: %s", e)

    def _deliver(self, item):
        if self.background:
            self.inbox.put(item)
        else:
            self._apply(item)

    def _read(self):
        """The source's start document (once, first), then its events."""
        if not self.started:
            start = getattr(self.source, "start", None)
            if start is not None:
                doc = start()
                if doc is None:
                    return []                       # not reachable yet: ask again next round
                self._deliver(("now", doc))
            self.started = True
        return self.source.poll()

    def _apply(self, item):
        kind, val = item
        if kind == "now":
            self.m.seed(val)
            self.base, self.check_at = val, None
            self.recent.clear()
        elif kind == "events":
            ended = False
            for e in val:
                self.m.event(e)
                if len(self.recent) == self.recent.maxlen:
                    self.base = None                # the oldest event goes: replay from the events alone
                self.recent.append(e)
                ended |= e["type"] == "play.ended"
                if e["type"] in SCREEN_EVENTS and self.check_at is None:
                    self.check_at = self.mono() + CHECK_S
            if ended and not self.background:
                self._questions(force=True)
            elif ended:
                self.jobs.put(("questions", None))
        elif kind == "questions":
            self.m.questions(val, self.clock())
        elif kind == "say":
            self.m.say(*val)

    def _answer(self, qid, body):
        now = self.clock()
        try:
            st, out = self.api("answerQuestion", body, id=qid)
        except Exception as e:
            st, out = 0, {"error": str(e)}
        if 200 <= st < 300:
            self._deliver(("say", ("Saved", now)))
            self._questions(force=True)
        else:
            log.warning("answerQuestion %s -> %s %s", qid, st, out)
            self._deliver(("say", (f"Not saved ({st or 'offline'}): use the console", now, 6)))

    def _network(self):
        """background mode: everything that talks to a server."""
        while True:
            self.net_beat = self.mono()
            try:
                job = self.jobs.get(timeout=0.5)
            except queue.Empty:
                job = None
            try:
                if job and job[0] == "answer":
                    self._answer(*job[1])
                    continue
                evs = self._read()
                self.net_err = None
                if evs:
                    self.inbox.put(("events", evs))
                self._questions(force=bool(job and job[0] == "questions"))
                self._catalog()
            except Exception as e:
                self.net_err = f"{type(e).__name__}: {e}"[:200]
                log.exception("panel network step failed")

    def press(self, f):
        if f["seq"] != self.seq:
            return                                  # a touch on a screen that's already gone
        now = self.clock()
        q, _ = self.m.current_question(now)
        if q is None:
            return
        for bid, _label, body in buttons(q, self.m.s.answers):
            if bid != f["id"]:
                continue
            self.m.dismiss(q["question_id"])
            if body is None:
                return
            if self.background:
                self.m.say("Saving...", now, 20)
                self.jobs.put(("answer", (q["question_id"], body)))
            else:
                self._answer(q["question_id"], body)
            return

    # ---------- artwork ----------
    def _art(self, screen):
        aid = screen.get("art")
        if not aid or not self.art_px or aid == self.art_sent:
            return screen
        if aid in self.art_cache:
            jpeg = self.art_cache[aid]
            if jpeg:
                for f in art.frames(aid, jpeg):
                    if not self.link.send(f):
                        return dict(screen, art=None)
                self.art_sent = aid
                return screen
            return dict(screen, art=None)
        url = art.resolve(self.m.image(), self.art_base)
        if url and aid not in self._fetching:
            self._fetching.add(aid)
            threading.Thread(target=self._fetch, args=(aid, url), daemon=True, name="panel-art").start()
        return dict(screen, art=None)              # draw without it now; the cover follows

    def _fetch(self, aid, url):
        try:
            self.art_cache[aid] = art.to_jpeg(art.fetch(url), self.art_px)
        except Exception as e:
            log.info("cover %s: %s", url, e)
            self.art_cache[aid] = None
        finally:
            self._fetching.discard(aid)
            self.sent = None                        # re-draw with it

    # ---------- the loop ----------
    def connect(self):
        if not self.link.open():
            return False
        ready = wait_ready(self.link)
        if not ready:
            log.info("no answer from a panel on %s", self.link.name)
            self.link.close()
            return False
        log.info("panel on %s: %s %sx%s", self.link.name, ready.get("fw"), ready.get("w"), ready.get("h"))
        self.art_px, self.art_sent, self.sent = int(ready.get("art_px") or 0), None, None
        self.waiting, self.ready = None, ready
        self.link.send({"t": "light", "level": self.brightness})
        return True

    def watch(self):
        """The watchdog: raise Stuck when the screen isn't what the events say (twice, RECHECK_S apart), or the network
        thread has stopped coming round."""
        mono = self.mono()
        if self.background and mono - self.net_beat > NET_STALL_S:
            raise Stuck(f"the network thread hasn't run for {mono - self.net_beat:.0f} s")
        if self.check_at is None or mono < self.check_at:
            return
        now = self.clock()
        want, have = _key(_replay(self.m, self.recent, self.base).screen(now)), _key(self.m.screen(now))
        if want == have:
            self.check_at, self.mismatch = None, False
        elif not self.mismatch:
            self.mismatch, self.check_at = True, mono + RECHECK_S
        else:
            raise Stuck(f"the screen shows {have.get('kind')} but the events say {want.get('kind')}: {have} vs {want}")

    def step(self):
        self.watch()
        if self.reset_wanted:                       # asked for by the reset-screen action (another thread)
            self.reset_wanted = False
            if self.link.reset():
                log.info("screen reset (component action): waiting for it to say ready")
                self.waiting, self.sent = None, None
        if self.background:
            while not self.inbox.empty():
                self._apply(self.inbox.get_nowait())
        else:
            self._apply(("events", self._read()))
            self._questions()
        if not self.link.up and not self.connect():
            return
        for f in self.link.read():
            if f["t"] == "press":
                self.press(f)
            elif f["t"] == "pong":
                self.waiting, self.pong_at = None, self.mono()
            elif f["t"] == "ready":                 # the panel rebooted: send everything again
                self.art_px, self.art_sent, self.sent = int(f.get("art_px") or 0), None, None
                self.ready = f
                self.link.send({"t": "light", "level": self.brightness})
            elif f["t"] == "log":
                log.info("panel: %s", f.get("text"))
        mono = self.mono()
        if mono - self.pinged >= PING_S:
            self.pinged, self.ping_n = mono, self.ping_n + 1
            self.waiting = mono if self.waiting is None else self.waiting
            self.link.send({"t": "ping", "n": self.ping_n})
        if self.waiting is not None and mono - self.waiting > DEAD_S:
            log.info("panel stopped answering; reconnecting")
            self.link.close()
            return
        screen = self._art(self.m.screen(self.clock()))
        if self.sent is None or _key(screen) != _key(self.sent) or mono - self.sent_at >= RESEND_S:
            self.seq += 1
            if self.link.send({"t": "show", "seq": self.seq, "screen": screen}):
                self.sent, self.sent_at = screen, mono

    # ---------- component status ----------
    def component(self):
        """Status: red = no screen on the serial port; yellow = a screen that stopped answering pings, or one that
        can't reach the servers (it shows what it last knew); green = showing what the events say."""
        from needlestack.component import Action, Component, Refused

        def active():
            mono = self.mono()
            r = self.ready or {}
            screen = f"{r.get('fw', '?')} {r.get('w', '?')}x{r.get('h', '?')} on {self.link.name}" if self.link.up else "not connected"
            pong = f"{mono - self.pong_at:.0f} s ago" if self.pong_at is not None else "never"
            det = [("screen", screen, "green" if self.link.up else "red"), ("last pong", pong),
                   ("servers", f"can't reach them: {self.net_err}" if self.net_err else "reachable", "yellow" if self.net_err else "green")]
            if not self.link.up:
                return "red", "no screen: nothing answering on the serial port (unplugged, or it hung)", det
            if self.waiting is not None and mono - self.waiting > 2 * PING_S:
                return "yellow", f"the screen hasn't answered pings for {mono - self.waiting:.0f} s", det
            kind = (self.sent or {}).get("kind")
            if self.net_err:
                return "yellow", "the servers can't be reached: the screen shows what it last knew", det
            return "green", f"showing {kind or 'nothing yet'}", det

        def reset():
            if not self.link.up:
                raise Refused("no screen is connected to reset")
            self.reset_wanted = True
            return "the screen is rebooting: back in a few seconds"
        return Component("panel", active, [Action("reset-screen", "Restart screen hardware", reset,
                                                  confirm="Reboot the screen? It goes blank for a few seconds.")])

    def run(self, every=0.25):
        self.background = True
        threading.Thread(target=self._network, daemon=True, name="panel-network").start()
        if self.listen:
            from needlestack import component
            try:
                srv = component.serve(self.component(), self.listen, self.token)
                threading.Thread(target=srv.serve_forever, daemon=True, name="panel-status").start()
                log.info("component status on %s", self.listen)
            except OSError as e:
                log.warning("component status not served on %s: %s", self.listen, e)
        while True:
            try:
                self.step()
            except Stuck as e:
                log.error("watchdog: %s; exiting so the service restarts the host", e)
                self.link.close()
                raise SystemExit(3)
            except Exception:
                log.exception("panel step failed")
            time.sleep(every if self.link.up else 2.0)
