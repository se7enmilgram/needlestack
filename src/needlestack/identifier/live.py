"""The identifier's live loop (docs/identifier.md): 0.5 s of 16 kHz mono PCM at a time in; plays, track starts,
names and side state out.

Built from the decision core (segment.Segmenter, matcher.SideMatcher) plus what live use taught,
rule by rule: local prints first (two in a row, thin clips wait, follow the predicted end, back off), recognizers
when enabled (tries at fixed ages, a second opinion before announcing a name that doesn't fit, the length schedule),
record changes split the play, an announcement is a preference, a restart within RESUME_MAX_GAP continues the play.

Everything outside is injected: an engine factory (prints), a prints client (the store; None = no library), the
recognizers, a feed (events), a catalog function, ``submit`` (where lookups run: one worker live, inline in tests),
``closer`` (where closing a play runs) and a wall clock. Scheduling runs on the **audio's own clock** (seconds fed),
so a recording replayed faster than real time behaves as the live stream did.

Modes: ``live`` stores every play and writes the side state the archive recorder follows; ``staging`` only looks
plays up (nothing is stored, no side state, no identification log) and its events go to a file, so it can run beside
another identifier on the same library (decision 68).
"""
from __future__ import annotations

import array
import collections
import json
import math
import os
import secrets
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from needlestack import durable

from . import groove as groove_mod
from .matcher import SideMatcher
from .outbox import iso
from .printsclient import Building, Rejected, StagingBuilding, Unavailable
from .quality import judge
from .records import START_TOL_S, owns, positions, preferences, side_letter
from .segment import DROP_DB, FLOOR_DB, WIN, Segmenter
from .titles import hit, key as title_key
from . import trace as trace_mod
from .trace import TraceWriter, trace_name

RATE = 16000
CHUNK_BYTES = int(RATE * WIN) * 2

DEFAULTS = {
    "local_every": 3.0, "local_min_age": 4.0, "local_after_end": 4.0, "local_misses": 3, "local_backoff": 30.0,
    "local_thin_retry": 1.5, "id_at": [8, 30, 60], "id_at_with_library": [20, 35, 60], "recheck_s": 150,
    "suspect_recheck_s": 15, "len_id_after": 12, "len_retry": 10, "boundary_lead": 3.0,
    "on_deck_s": 2700, "flip_s": 600, "resume_max_gap": 60, "rejoin_s": 90, "retain_min_s": 30, "idle_s": 300,
    "hold_start_s": 90, "join_break_s": 30,
    # local lookups (decision 70): a thin answer (too little audio yet) retries after local_thin_retry without
    # counting as a miss, however long the run (local_thin_max > 0 caps it, then backs off); a close answer (score >= local_close_score, not confident;
    # 0 = off) retries at local_every without counting; a miss waits local_every + local_miss_k x its own cost x the
    # misses in a row (cheap misses retry fast, slow ones back off), at most local_backoff; two answers naming the same
    # track of the same record in a row are enough even when their positions disagree (local_pair_by_title).
    # Stopping: with a recognizer, its decision does it (a side the library lacks stops local for the side; no match
    # after every try, with local only missing, stops it for the track: local_stop_on_recognizer). Local only:
    # local_give_up_s of a track with nothing but misses stops local until the next break ("track") or the side's
    # end ("side"); 0 = never.
    "local_thin_max": 0, "local_close_score": 15, "local_miss_k": 4.0, "local_pair_by_title": True,
    "local_stop_on_recognizer": True, "local_give_up_s": 120, "local_give_up": "track",
    # a long thin intro narrows the store's cutoff (decision 71): after k thin answers in a track a lookup needs
    # local_rare_start - k x local_rare_step distinctive prints (at least local_rare_floor); it stays narrowed for the
    # rest of the track, and a clip let in only by the narrowed cutoff counts only when it names something
    # (otherwise it's thin again, not a miss). local_rare_step 0 = never narrow.
    "local_rare_start": 40, "local_rare_step": 5, "local_rare_floor": 15,
    # the first local_free_misses misses of a track retry at local_every; the cost-based backoff starts after them
    "local_free_misses": 1,
    # print traces for training (decision 72, off by default): each play's levels and raw prints, no audio, to
    # traces_dir ("" = <data>/traces)
    "traces": False, "traces_dir": "",
}
LEN_K_RANGE = (0.9, 1.1)
CLIP_S = 12
CLOSE_RETRY_S = 10
CLOSE_GIVE_UP_S = 900
SUSPEND_FLUSH_S = 20      # at shutdown, queued prints get this long to reach the store (the rest: the resume file)


def level_db(pcm):
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    if sys.byteorder == "big":
        a.byteswap()
    if not a:
        return -120.0
    rms = math.sqrt(sum(x * x for x in a) / len(a))
    return 20 * math.log10(rms / 32768) if rms > 0 else -120.0


def track_len(rec, title):
    """(track index, published length) of title on rec, or (None, None)."""
    if not rec or not title:
        return None, None
    pos = positions(rec, [title])
    if not pos:
        return None, None
    return pos[0], (rec["tracks"][pos[0]].get("len") or None)


def _probe(m):
    """A copy of a SideMatcher to try a song on without changing the real one (no catalog copy)."""
    return m.probe()


def archive_status(closed, duration_s):
    """The recorder's status for a closed play (archive.md): about keeping audio, not trusting prints."""
    st = (closed or {}).get("status")
    if (closed or {}).get("joined_into"):
        return "joined"
    if (closed or {}).get("record_id"):
        return "labelled" if st == "labelled" else "provisional"
    if st == "pending":
        return "pending"
    return "unknown" if duration_s >= 60 and st != "rejected" else "rejected"


FRAGMENT_MIN_S = 5.0     # decision 82: a piece this long between parts of one side is kept (pending) to join them


def _songs_in_order(titles):
    """Titles heard across the pieces of one side, a song carried past a quiet passage counted once."""
    out = []
    for t in titles:
        if not out or title_key(out[-1]) != title_key(t):
            out.append(t)
    return out


class Play:
    def __init__(self, t0, started, key):
        self.t0, self.started, self.key = t0, started, key
        self.id = None
        self.building = None
        self.engine = None
        self.marks, self.cuts = [], []
        self.index = 0
        self.how = None
        self.announced = None          # record_ref this play was announced as
        self.held = []                 # events waiting for the store to give this play an id
        self.rejoin = None             # decision 82: the play this one goes on (same side, its next songs)
        self.rejoin_checked = False


class Live:
    def __init__(self, *, catalog, engine, engine_ref, feed, prints=None, recognizers=(), cfg=None, mode="live",
                 submit=None, closer=None, clock=time.time, side_state=None, data_dir=None, log=None, groove=True,
                 sync_prints=False):
        self.cfg = {**DEFAULTS, **{k: v for k, v in (cfg or {}).items() if k in DEFAULTS}}
        self.matcher_cfg = cfg or {}
        self.catalog_fn, self.engine_make, self.engine_ref = catalog, engine, engine_ref
        self.feed_out, self.prints, self.recognizers = feed, prints, list(recognizers)
        self.mode, self.clock = mode, clock
        self.log = log or (lambda *a: print(*a, flush=True))
        self.side_state = Path(side_state) if side_state and mode == "live" else None
        self.data = Path(data_dir) if data_dir else None
        self.sync_prints = sync_prints
        if submit is None:
            pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="lookup")
            submit = pool.submit
        self._submit_fn = submit
        self.closer = closer or (lambda fn: threading.Thread(target=fn, daemon=True, name="close").start())
        self.lock = threading.RLock()
        self.nonce = secrets.token_hex(3)
        self.busy = False
        self.t = 0.0
        self.level = -120.0
        self.levels = collections.deque(maxlen=int(120 / WIN))   # the last two minutes: a print trace's lead-in
        self.trace_writers = []        # this process's open print traces (tests wait on them)
        self.trace_scan = None         # the last scan for cut-short traces: {"at", "running"} or its result
        self.seg = Segmenter(more_on_side=self._more_on_side)
        clip = max([CLIP_S] + [getattr(r, "clip_s", CLIP_S) for r in self.recognizers])
        self.ring = collections.deque(maxlen=int(clip / WIN))
        self.play = None
        self.matcher = None
        self.last_side = None          # {"record_id", "ended"} of the side that just ended
        self.last_play = None          # the play that just ended, for rejoin (decision 82)
        self.announced = None          # {"record": record_ref, "at": wall}
        self.stream_live, self.last_music = False, None
        self.fp_ready = False
        self.idlog = []
        self.errors = collections.deque(maxlen=20)
        self.groove = None
        if groove:
            import importlib.util
            if importlib.util.find_spec("numpy") is None:
                self.log("identifier: numpy isn't installed: no locked-groove watch")
            else:
                self.groove = groove_mod.GrooveWatch(self._groove_lock, self._groove_clear, self._submit_raw)
        self._reset_side()
        self._new_track(0.0)
        self._resume()

    # ---------- helpers ----------
    def catalog(self):
        try:
            albums = self.catalog_fn()
        except Exception as e:
            self._err(f"catalog: {e}")
            return None
        return albums

    def _record(self, rid):
        return next((a for a in (self.catalog() or []) if str(a.get("id")) == str(rid)), None) if rid else None

    def _err(self, msg):
        self.errors.append((self.clock(), msg))
        self.log(f"identifier: {msg}")

    def _submit_raw(self, fn, *args):
        return self._submit_fn(fn, *args)

    def _submit(self, fn, *args):
        """A lookup on the worker; one at a time."""
        self.busy = True

        def job():
            try:
                fn(*args)
            except Exception as e:
                self._err(f"{fn.__name__}: {type(e).__name__}: {e}")
            finally:
                self.busy = False
        self._submit_fn(job)

    def play_t(self):
        return self.t - self.play.t0 if self.play else None

    def emit(self, typ, data, play=None, ts=None):
        ts = self.clock() if ts is None else ts
        if play is not None and play.id is None:          # the store hasn't given this play an id yet
            play.held.append((typ, data, ts))
            return
        if play is not None:
            data = {"play_id": play.id, **data}
        self.feed_out.emit(typ, data, ts)

    @property
    def local_on(self):
        return self.prints is not None and self.fp_ready and not self.fp_skip

    # ---------- the loop ----------
    def feed(self, pcm):
        with self.lock:
            self.t += WIN
            db = self.level = level_db(pcm)
            self.levels.append(round(db, 1))
            is_music = db >= max(FLOOR_DB, self.seg.music_db - DROP_DB)
            evs = self.seg.feed(db)
            self.ring.append(pcm)
            self._stream(is_music)
            for e in evs:
                if e["type"] == "play.started":
                    self._start_play(e["t"])
            p = self.play
            if p is not None:
                if p.id is None and p.building is None:
                    self._open(p)
                raws = p.engine.feed(pcm)
                if self.cfg["traces"]:
                    self._trace_window(p, db, raws)
                if p.building is not None:
                    p.building.add(raws, self.play_t())
                else:
                    p.pre = getattr(p, "pre", []) + raws        # until the store answers
            for e in evs:
                if e["type"] == "gap":
                    if self.groove:
                        self.groove.reset()
                elif e["type"] == "track.started":
                    self._track_started(e["t"])
                elif e["type"] == "play.ended":
                    self._end_play(e)
            if self.play is not None:
                if self.groove and self.seg.quiet_n == 0:
                    rec = self.matcher.record if self.matcher else None
                    self.groove.set_rpm((rec or {}).get("rpm"))
                    self.groove.feed(pcm)
                self._schedule()

    # ---------- print traces (decision 72) ----------
    def _trace_window(self, p, db, raws):
        tr = getattr(p, "trace", None)
        if tr is None:
            tr = p.trace = self._open_trace(p)
        if tr:
            tr.window(self.t - p.t0, db, raws)

    def traces_dir(self):
        if self.cfg["traces_dir"]:
            return Path(self.cfg["traces_dir"])
        return self.data / "traces" if self.data else None

    def scan_traces(self, wait=None, stale_s=trace_mod.STALE_S):
        """Close traces a crash or restart cut short (trace.scan), on a thread of its own: a share that stalls
        doesn't hold up whoever asked. wait = seconds to wait for the result. -> self.trace_scan"""
        d = self.traces_dir()
        if not self.cfg["traces"] or d is None:
            return None
        if self.trace_scan and self.trace_scan.get("running"):
            return self.trace_scan
        started = {"at": iso(self.clock()), "running": True, "dir": str(d)}
        self.trace_scan = started
        done = threading.Event()

        def run():
            try:
                r = trace_mod.scan(d, stale_s=stale_s)
                self.trace_scan = {"at": started["at"], "dir": str(d), **r}
                if r["repaired"] or r["unreadable"]:
                    self.log(f"identifier: print traces: {r['repaired']} cut-short trace(s) closed "
                             f"({r['windows']} windows kept), {r['unreadable']} unreadable")
            except OSError as e:
                self.trace_scan = {"at": started["at"], "dir": str(d), "error": str(e)}
                self.log(f"identifier: print trace scan: {e}")
            finally:
                done.set()
        threading.Thread(target=run, daemon=True, name="trace scan").start()
        if wait:
            done.wait(wait)
        return self.trace_scan

    def _open_trace(self, p):
        d = self.traces_dir()
        if d is None:
            self._err("print traces are on but there is no traces_dir or data dir: not tracing")
            self.cfg["traces"] = False
            return False
        pre = list(self.levels)[:-1]
        self.trace_writers = [w for w in self.trace_writers if not w.done.is_set()]
        try:
            w = TraceWriter(d / trace_name(p.started, p.key), {
                "scope": "play", "engine": self.engine_ref, "rate": RATE, "win": WIN, "step_s": p.engine.step_s,
                "started": iso(p.started), "mode": self.mode, "key": p.key, "pre_db": pre}, log=self.log)
            self.trace_writers.append(w)
            return w
        except OSError as e:
            self._err(f"print trace: {e}")
            return False

    def _close_trace(self, p, end_t, rid, side):
        tr = getattr(p, "trace", None)
        if tr:
            tr.close({"t": round(end_t - p.t0, 2), "closed": round(self.t - p.t0, 2), "record_id": rid,
                      "side": side, "play_id": p.id})
        p.trace = False

    def _stream(self, is_music):
        if is_music:
            self.last_music = self.t
            if not self.stream_live:
                self.stream_live = True
                self.emit("stream.changed", {"live": True})
        elif self.stream_live and self.last_music is not None and self.t - self.last_music >= self.cfg["idle_s"]:
            self.stream_live = False
            self.emit("stream.changed", {"live": False})

    # ---------- plays ----------
    def _start_play(self, t_stream):
        now = self.clock()
        started = now - (self.t - t_stream)
        p = Play(t_stream, started, f"ns-{int(started * 1000)}-{self.nonce}")   # unique even with a shared clock
        p.engine = self.engine_make(0)
        a = self.announced
        if a and now - a["at"] > self.cfg["on_deck_s"]:
            self.log(f"identifier: announcement of {a['record'].get('title') or a['record']['record_id']} lapsed")
            self.announced = a = None
        p.announced = a["record"] if a else None
        self.play = p
        self._reset_side()
        if self.mode == "staging":
            p.id = self._staging_id()
            p.building = StagingBuilding(p.id, p.engine.step_s, log=self.log)
        self._open(p)
        try:
            self.fp_ready = self.prints is not None and self.prints.labelled() > 0
        except (Unavailable, Rejected) as e:
            self._err(f"library check: {e}")
        self.emit("play.started", {"announced": p.announced} if p.announced else {}, play=p, ts=started)
        self.emit("track.started", {"index": 0, "offset_s": 0.0}, play=p, ts=started)
        p.marks.append({"start_t": 0.0, "source": "gap"})       # the play's first sound starts its first track
        self._new_track(t_stream)
        self.log(f"identifier: play {p.id or '(waiting for the store)'} started"
                 + (f", announced: {p.announced.get('title') or p.announced['record_id']}" if p.announced else ""))

    def _open(self, p):
        """Ask the store for this play's id (live). A store that's down keeps the prints until it answers (tried
        again with every chunk for the first minute, then the play goes unstored)."""
        if self.mode != "live" or self.prints is None:
            if p.id is None:
                p.id = self._staging_id()
                p.building = StagingBuilding(p.id, p.engine.step_s, log=self.log)
                self._release(p)
            return
        if p.building is not None:
            return
        last = getattr(p, "open_tried", None)
        if last is not None and self.t - last < 5:
            return
        p.open_tried = self.t
        try:
            r = self.prints.open_play(p.key, iso(p.started), self.engine_ref)
        except (Unavailable, Rejected) as e:
            if self.t - p.t0 >= 60 or isinstance(e, Rejected):
                self._err(f"play not stored ({e}); identifying it anyway")
                p.id = self._staging_id()
                p.building = StagingBuilding(p.id, p.engine.step_s, log=self.log)
                p.unstored = True
                self._release(p)
            return
        if not r["created"]:                               # a key is opened once; a resume reopens its own
            self._err(f"the store already had play key {p.key} (play {r['play_id']}): not storing this play")
            p.id = self._staging_id()
            p.building = StagingBuilding(p.id, p.engine.step_s, log=self.log)
            p.unstored = True
            self._release(p)
            return
        p.id = r["play_id"]
        p.building = Building(self.prints, p.id, p.engine.step_s, next_seq=r["next_seq"], sync=self.sync_prints,
                              log=self.log)
        if getattr(p, "pre", None):
            p.building.add(p.pre, self.t - p.t0)
            p.pre = []
        if self.side_state:
            self._write_state({"take": str(p.id), "state": "building", "started": p.started, "replay": False})
        self._release(p)

    def _release(self, p):
        held, p.held = p.held, []
        for typ, data, ts in held:
            self.emit(typ, data, play=p, ts=ts)

    def _staging_id(self):
        n = 1
        if self.data:
            f = self.data / "staging-seq"
            try:
                n = int(f.read_text()) + 1
            except (OSError, ValueError):
                n = 1
            durable.write_text(f, str(n))        # a high-water mark: never empty, so never an id reused
        else:
            self._sid = getattr(self, "_sid", 0) + 1
            n = self._sid
        return n

    def _reset_side(self):
        cat = self.catalog() or []
        prev = None
        if self.last_side:
            prev = {"record_id": self.last_side["record_id"], "ended_s_ago": self.clock() - self.last_side["ended"]}
        ann = self.play.announced["record_id"] if self.play and self.play.announced else None
        self.matcher = SideMatcher.from_config(cat, self.matcher_cfg, announced=ann, previous_side=prev,
                                               flip_secs=self.cfg["flip_s"])
        self.fp_skip = False
        self.local_stopped, self.local_thin, self.local_narrow = False, 0, 0
        self.after_gap = None          # a quiet break whose track.started waits for a name
        self.current_title = None
        self.current = self.suspect = None
        self.len_k, self.len_prev = 1.0, None

    def _track_started(self, t_stream):
        """A quiet break: a new track, or a quiet passage in this one. Its track.started waits until the track is
        named: the same song again folds the break back in (no event, no boundary mark); anything else announces it
        with the break's time. More breaks before the name join the same wait (they're after the same song): the
        same song folds them all, another song starts at the break nearest where the match says it began and the
        rest are dropped. A break more than join_break_s after the last one announces the waiting one and waits
        anew, still remembering the last named song. Unnamed for hold_start_s after the first break, or at the
        play's end, the first break is announced anyway."""
        p = self.play
        pt = t_stream - p.t0
        mk = {"start_t": round(pt, 2), "source": "gap"}
        p.marks.append(mk)
        start = {"start_t": mk["start_t"], "offset_s": round(max(0.0, pt), 2), "ts": self.clock() - (self.t - t_stream),
                 "t": t_stream}
        g = self.after_gap
        if g and not g["emitted"] and t_stream - g["starts"][-1]["t"] <= self.cfg["join_break_s"]:
            g["starts"].append(start)                  # still waiting for a name since a break moments ago
        else:
            prev, prev_title = self.current, self.current_title if self.current else None
            if g and self.current is None:             # nothing named since that break: remember the song before it
                prev, prev_title = g["prev"], g["prev_title"]
            self._flush_start()
            p.index += 1
            self.after_gap = {"prev": prev, "prev_title": prev_title,
                              "t": t_stream, "emitted": False, "index": p.index, "starts": [start]}
        self.current = None
        self._new_track(t_stream)

    def _drop_gap_marks(self, starts):
        drop = {x["start_t"] for x in starts}
        p = self.play
        p.marks = [mk for mk in p.marks if not (mk.get("source") == "gap" and not mk.get("title")
                                                 and mk["start_t"] in drop)]

    def _flush_start(self, near=None):
        """Announce a waiting break: the one nearest `near` (where the named track began), else the first."""
        g = self.after_gap
        if not g or g["emitted"] or self.play is None:
            return
        starts = g["starts"]
        pick = min(starts, key=lambda x: abs(x["start_t"] - near)) if near is not None else starts[0]
        self._drop_gap_marks([x for x in starts if x is not pick])
        g["starts"] = [pick]
        self.emit("track.started", {"index": g["index"], "offset_s": pick["offset_s"]}, play=self.play, ts=pick["ts"])
        g["emitted"] = True

    def _same_as_before_gap(self, song):
        g = self.after_gap
        if not g or g["prev"] is None:
            return False
        return song["key"] == g["prev"] or bool(g["prev_title"]) and title_key(song["title"]) == title_key(g["prev_title"])

    def _fold(self, song):
        """The song after a quiet break is the one before it: it was a quiet passage, not a new track."""
        g, p = self.after_gap, self.play
        self.after_gap = None
        self._drop_gap_marks(g["starts"])
        self.current, self.current_title = song["key"], song["title"]
        where = ", ".join(f"{x['start_t']:.0f}s" for x in g["starts"])
        if g["emitted"]:
            self.log(f"identifier: the break at {where} was inside {song['title']} "
                     f"(already announced as track {g['index']})")
        else:
            p.index -= 1
            self.log(f"identifier: quiet passage at {where} inside {song['title']}: not a new track")

    def _new_track(self, t_stream):
        self.track_start = t_stream
        self.attempts = list(self.cfg["id_at_with_library"] if self.local_on else self.cfg["id_at"]) \
            if self.recognizers else []
        self.next_recheck = None
        self.matched = False
        self.next_local = t_stream + self.cfg["local_min_age"]
        self.local_until = -1e9
        self.local_prev = None
        self.local_misses = 0
        self.local_thin = self.local_narrow = 0
        self.local_stopped = False

    def _local_stop(self, scope, why):
        """No more local lookups: for this track (until the next break) or the rest of the side."""
        if scope == "side":
            self.fp_skip = True
        else:
            self.local_stopped = True
        self.log(f"identifier: local lookups stopped for the {'side' if scope == 'side' else 'track'} ({why})")
        self._idlog(source="local", play_id=self.play.id if self.play else None, result=f"stopped ({scope}): {why}")

    def _more_on_side(self):
        m = self.matcher
        if m is None:
            return False
        rec, pos = m.record, m.pos
        if rec and pos:
            tr = rec.get("tracks") or []
            i = pos[-1]
            if i + 1 >= len(tr):
                return False
            a, b = side_letter(tr[i].get("n")), side_letter(tr[i + 1].get("n"))
            return a == b
        if self.play and self.play.announced:              # announced: the record is known from the first second
            return True
        return self._side_goes_on()

    def _side_goes_on(self):
        """Decision 82: this play started soon after one that ended with more of its side to come: until a song says
        otherwise, it may be that side going on (a quiet passage), so it gets the longer side-over wait."""
        lp, p = self.last_play, self.play
        return bool(lp and p and lp.get("more") and p.started - lp["ended"] <= self.cfg["rejoin_s"])

    # ---------- scheduling ----------
    def _schedule(self):
        p, now, c = self.play, self.t, self.cfg
        g = self.after_gap
        if g and not g["emitted"] and now - g["t"] >= c["hold_start_s"]:
            self._flush_start()
        pt, age = self.play_t(), now - self.track_start
        if (self.local_on and not self.local_stopped and p.building is not None and now >= self.next_local
                and pt >= c["local_min_age"] and not self.busy):
            self.next_local = now + c["local_every"]
            secs = min(CLIP_S, max(c["local_min_age"], age))
            if self.local_until > 0 and now > self.local_until:     # past a predicted end: only the audio since it
                secs = min(secs, max(4.0, now - self.local_until))
            raws = p.building.recent(secs, pt)
            if raws:
                self._submit(self._run_local, raws, pt, now, p)
        if not self.recognizers:
            return
        due = bool((self.attempts and age >= self.attempts[0]) or
                   (self.next_recheck is not None and now >= self.next_recheck))
        if due and self._local_tracking(now):         # the library knows this record: no recognizer needed
            if self.attempts and age >= self.attempts[0]:
                self.attempts.pop(0)
            self.next_recheck = now + c["recheck_s"]
            due = False
        if due and len(self.ring) == self.ring.maxlen and not self.busy:
            if self.attempts and age >= self.attempts[0]:
                self.attempts.pop(0)
            self.next_recheck = None
            last_try = not self.attempts and not self.matched
            self._submit(self._run_id, b"".join(self.ring), last_try, pt, now, p)

    def _local_tracking(self, now):
        c = self.cfg
        return self.prints is not None and now < self.local_until + c["local_after_end"] + 2 * c["local_every"]

    # ---------- local prints ----------
    def _scope(self):
        if self.matcher and self.matcher.record:
            return str(self.matcher.record["id"])
        return self.play.announced["record_id"] if self.play and self.play.announced else None

    def _idlog(self, **e):
        e = {k: v for k, v in e.items() if v is not None}
        tr = getattr(self.play, "trace", None) if self.play is not None else None
        if tr and e.get("source") != "local":          # a recognizer's answer: a replay can't ask it again
            tr.note(self.t - self.play.t0, "id", e)
        if self.mode == "live":
            e.pop("min_rare", None)                   # the store's lookup log has no column for it
        if self.mode == "live" and self.play is not None and not getattr(self.play, "unstored", False):
            self.idlog.append({"at": iso(self.clock()), **e})
        elif self.mode == "staging" and self.data is not None:
            # a staging identifier writes nothing to the store: its lookups go to <data>/lookups.jsonl, with the track's age
            row = {"at": iso(self.clock()), **e}
            if self.play is not None:
                row["track_age"] = round(self.t - self.track_start, 1)
                row["track_index"] = self.play.index
            try:
                with open(self.data / "lookups.jsonl", "a") as f:
                    f.write(json.dumps(row) + "\n")
            except OSError:
                pass

    def _run_local(self, raws, pt, now, p):
        c = self.cfg
        t0 = time.monotonic()
        cut = None
        if c["local_rare_step"] and self.local_narrow:
            cut = max(c["local_rare_floor"], c["local_rare_start"] - c["local_rare_step"] * self.local_narrow)
            cut = cut if cut < c["local_rare_start"] else None
        try:
            r = self.prints.query(raws, record_id=self._scope(),
                                  exclude_play=p.id if self.mode == "live" and not getattr(p, "unstored", False)
                                  else None, learn=self.mode == "live", **({"min_rare": cut} if cut else {}))
        except (Unavailable, Rejected) as e:
            with self.lock:
                self._err(f"lookup: {e}")
                self.local_misses += 1
                self.next_local = now + c["local_backoff"]
            return
        ms = round((time.monotonic() - t0) * 1000, 1)
        with self.lock:
            if p is not self.play:
                return
            m0 = r.get("match") or {}
            relaxed = (cut is not None and not r.get("thin") and (r.get("rare") or 0) < c["local_rare_start"]
                       and not (m0.get("confident") and (m0.get("track") or {}).get("title")))
            if r.get("thin") or relaxed:   # nothing distinctive yet (a held note, hum): cheap, so keep retrying
                self._idlog(source="local", play_id=p.id, t=round(pt, 2), ms=ms, result="thin", min_rare=cut)
                self.local_thin += 1
                self.local_narrow += 1
                self.next_local = now + (c["local_backoff"] if 0 < c["local_thin_max"] <= self.local_thin
                                         else c["local_thin_retry"])
                return
            self.local_thin = 0
            m = r.get("match")
            tr = (m or {}).get("track") if m and m.get("confident") else None
            if not tr or not tr.get("title"):
                self._idlog(source="local", play_id=p.id, t=round(pt, 2), ms=ms, result="none",
                            score=(m or {}).get("score"), second=(m or {}).get("second"), min_rare=cut)
                self.local_prev = None
                if c["local_close_score"] and m and (m.get("score") or 0) >= c["local_close_score"]:
                    return                                     # close, just not sure yet: next lookup as scheduled
                self.local_misses += 1
                wait = c["local_every"] + c["local_miss_k"] * (ms / 1000.0) * self.local_misses
                if self.local_misses <= c["local_free_misses"]:
                    wait = c["local_every"]      # one miss says little (a clip half lead-in, half the first note)
                self.next_local = now + min(c["local_backoff"], wait)
                if (not self.recognizers and c["local_give_up_s"] and not self.matched
                        and now - self.track_start >= c["local_give_up_s"]):
                    self._local_stop(c["local_give_up"], f"nothing matched in {now - self.track_start:.0f}s")
                return
            self.local_misses = 0
            prev, self.local_prev = self.local_prev, (m["play_id"], m["t"], pt, tr["title"], tr["record_id"])
            ok = (prev is not None and prev[0] == m["play_id"] and prev[3] == tr["title"]
                  and abs((m["t"] - prev[1]) - (pt - prev[2])) < 2.0)
            if not ok and c["local_pair_by_title"] and prev is not None and prev[3] == tr["title"] \
                    and prev[4] == tr["record_id"]:
                ok = True
            self._idlog(source="local", play_id=p.id, t=round(pt, 2), match_play=m["play_id"], match_t=m["t"],
                        speed=m["speed"], score=m["score"], second=m["second"], ms=ms, min_rare=cut,
                        result=(tr["title"] + ("" if ok else " (1st)"))[:300])
            if not ok:
                return
            left = ((tr.get("end_t") or m["t"]) - m["t"]) / (1 + m["speed"])
            self.local_until = now + max(0.0, left)
            self.next_local = self.local_until + c["local_after_end"]
            self.local_prev = None                       # the next track needs its own two in a row
            k = tr.get("shazam_key") or f"local:{tr['record_id']}:{tr['pos']}"
            start_here = pt - (m["t"] - tr["start_t"])   # where this track began on THIS play
            if k != self.current:
                self.track_start = now - (pt - start_here)
                rec = self._record(tr["record_id"])
                artist = tr.get("artist") or (rec or {}).get("artist") or ""
                self._identified("local", {"title": tr["title"], "artist": artist, "key": k, "isrc": tr.get("isrc")},
                                 record_id=tr["record_id"], mark_t=start_here,
                                 evidence=[f"{m['score']} matching prints (next best {m['second']}) at "
                                           f"{100 * m['speed']:+.2f}% speed", f"play {m['play_id']} at {m['t']:.0f}s"])

    # ---------- naming ----------
    def _identified(self, source, song, record_id=None, album=None, mark_t=None, evidence=(), method=None):
        p, m = self.play, self.matcher
        self.matched = True
        self.attempts = []
        self.suspect = None
        if song["key"] == self.current:
            return
        if self._same_as_before_gap(song):
            self._fold(song)
            return
        self._flush_start(near=mark_t)
        self.after_gap = None
        self.current, self.current_title = song["key"], song["title"]
        before = m.state("before")
        st = m.heard(source, song["title"], song.get("artist") or "", album=album, record_id=record_id, at=mark_t)
        rid = st["record_id"]
        if before["record_id"] and rid and rid != before["record_id"]:
            self._record_changed(before, song["title"])
        elif st.get("split"):
            self._rule_split(st["split"], song["title"])
        if rid and not p.rejoin_checked:
            self._check_rejoin(p, m, st)
        if source != "local":
            self._check_library(song["title"])
        if self.announced and rid and rid == self.announced["record"]["record_id"]:
            self.log("identifier: the announced record is playing: announcement fulfilled")
            self.announced = None
        if mark_t is not None:
            mk = {"start_t": round(mark_t, 2), "source": "local" if source == "local" else "recognizer",
                  "title": song["title"], "artist": song.get("artist") or ""}
            if song.get("key") and source != "local":
                mk["shazam_key"] = str(song["key"])
            if song.get("isrc"):
                mk["isrc"] = song["isrc"]
            p.marks.append(mk)
        p.how = "local" if source == "local" else "recognizer"
        rec = m.record
        track = {"title": song["title"]}
        if song.get("artist"):
            track["artist"] = song["artist"]
        if rec:
            track.update(album=rec.get("title") or "", record_id=str(rec["id"]))
            if st["side"]:
                track["side"] = st["side"]
            if m.pos and rec["tracks"][m.pos[-1]].get("n"):
                track["n"] = str(rec["tracks"][m.pos[-1]]["n"])
            if rec.get("cover"):
                track["image"] = rec["cover"]
        elif album:
            track["album"] = album
        if "image" not in track and song.get("image"):
            track["image"] = song["image"]
        data = {"index": p.index, "track": {k: v for k, v in track.items() if v != ""},
                "method": "local" if source == "local" else "recognizer", "evidence": list(evidence) or [source]}
        if p.rejoin:
            data["continues"] = p.rejoin
        if source != "local":
            data["recognizer"] = source
        self.emit("track.identified", data, play=p)
        self.log(f"identifier: {source}: {song.get('artist')} - {song['title']}"
                 + (f" -> {rec.get('title')} side {st['side']}" if rec else "") + f" ({st['why']})")

    def _check_rejoin(self, p, m, st):
        """Decision 82: a play that starts soon after one ended, whose first named songs come after that play's on
        the same side of the same record, is that side going on (a quiet passage, a long gap between tracks): it
        joins the play before when it closes. Checked once, at the play's first named record."""
        p.rejoin_checked = True
        lp = self.last_play
        if not lp or p.cuts or p.started - lp["ended"] > self.cfg["rejoin_s"]:
            return
        rec, side = m.record, st["side"]
        if not rec or not side or side.startswith("?"):
            return
        if lp["record_id"] not in (None, str(rec["id"])) or (lp["record_id"] and lp["side"] != side):
            return
        if not lp["titles"] and lp["record_id"] is None:                 # nothing says what the last play was
            return
        heard = list(m.titles)
        if heard and lp["titles"] and title_key(heard[0]) == title_key(lp["titles"][-1]):
            heard = heard[1:]                                            # the same song going on past a quiet passage
        if lp["titles"] and heard and positions(rec, lp["titles"] + heard) is None:
            return                                                       # not its next songs: a replay, a skip back
        p.rejoin = lp["play_id"]
        p.rejoin_with = list(lp.get("members") or [])
        self.log(f"identifier: play {p.id} goes on from play {p.rejoin} ({rec.get('title')} side {side}): "
                 f"joining them when it ends")

    def _record_changed(self, before, title):
        """Another owned record started on this play: note where to cut (the gap before the new record's first
        track, else that track's estimated start). The play is split there when it closes."""
        self._cut(self._song_start(title), before["record_id"], before["side"], title, "record changed")

    def _rule_split(self, sp, title):
        """Decision 89: the matcher says the play splits at sp["at"] - late_start (its side began there: what played
        before isn't it, and stays unnamed) or left_record (the settled record ended there; what follows isn't it)."""
        p = self.play
        floor = p.cuts[-1]["t"] if p.cuts else 0.0
        t0 = sp.get("at")
        if t0 is None:
            t0 = self._song_start(sp.get("title") or title)
        if sp["rule"] == "late_start":
            if t0 <= floor + START_TOL_S:
                return                                                   # the side began where this part began
            self._cut(t0, None, None, None, f"side began late ({sp['why']})")
        else:
            self._cut(t0, sp["record_id"], sp["side"], None, sp["why"])

    def _song_start(self, title):
        """Where `title` started on this play: its mark, else now less the track's elapsed time."""
        p = self.play
        starts = [mk["start_t"] for mk in p.marks if mk.get("title") and title_key(mk["title"]) == title_key(title)]
        return starts[-1] if starts else self.play_t() - (self.t - self.track_start)

    def _cut(self, t0, rid, side, title, why):
        """Note a cut at t0 (snapped to a gap within 30 s before it): the marks before it, except `title`'s, go to the
        part before, labelled rid/side (None: unnamed, it waits like any pending play). Split when the play closes."""
        p = self.play
        now_t = self.play_t()
        floor = p.cuts[-1]["t"] if p.cuts else 0.0
        gaps = [mk["start_t"] for mk in p.marks if not mk.get("title") and t0 - 30 <= mk["start_t"] <= t0 + 5
                and mk["start_t"] > floor]
        cut = max(floor + 1.0, min(now_t, gaps[-1] if gaps else t0))
        mine = lambda mk: bool(title) and bool(mk.get("title")) and title_key(mk["title"]) == title_key(title)   # noqa: E731
        p.cuts.append({"t": round(cut, 2), "record_id": rid, "side": side,
                       "how": p.how if rid else None, "marks": [mk for mk in p.marks if mk["start_t"] < cut and not mine(mk)]})
        p.marks = [dict(mk, start_t=max(mk["start_t"], round(cut, 2))) for mk in p.marks
                   if mk["start_t"] >= cut or mine(mk)]
        self.fp_skip, self.local_prev = False, None
        self.log(f"identifier: {why} on play {p.id}: split at {cut:.1f}s ({'gap' if gaps else 'track start'})")

    def _check_library(self, title):
        """A recognizer named the record: with no labelled play of this side, local lookups can't succeed: stop them
        for the rest of the side. An unknown record keeps searching (the recognizer may be misnaming one we own)."""
        rec = self.matcher.record
        if self.prints is None or not rec or self.play is None:
            return
        try:
            stored = self.prints.sides(str(rec["id"]))["sides"]
        except (Unavailable, Rejected) as e:
            self._err(f"library check: {e}")
            return
        letters = {s["side"] for s in stored}
        i, _ = track_len(rec, title)
        side = side_letter(rec["tracks"][i].get("n")) if i is not None else ""
        if not stored:
            skip = True
        elif side:
            skip = side not in letters
        elif i is not None and all(s["side"].startswith("?") for s in stored):
            skip = not any((s.get("first") or 1) - 1 <= i <= (s.get("last") or 1e9) - 1 for s in stored)
        else:
            skip = False
        if skip != self.fp_skip:
            self.fp_skip = skip
            self.log(f"identifier: {rec.get('title')} side {side or '?'} "
                     + ("isn't in the library: local lookups off for this side" if skip else "is in the library"))

    # ---------- recognizers ----------
    def _run_id(self, pcm, last_try, pt, now, p):
        got, src = None, None
        for rz in self.recognizers:
            n = int(getattr(rz, "clip_s", CLIP_S) * RATE) * 2
            t0 = time.monotonic()
            try:
                got = rz.identify(pcm[-n:], RATE)
            except Exception as e:
                self._err(f"{rz.name}: {type(e).__name__}: {e}")
                got = None
            with self.lock:
                self._idlog(source=rz.name, play_id=p.id, t=round(pt, 2), ms=round((time.monotonic() - t0) * 1000, 1),
                            result=((got or {}).get("title") or "none")[:300])
            if got:
                src, clip_s = rz, getattr(rz, "clip_s", CLIP_S)
                break
        with self.lock:
            if p is not self.play:
                return
            c, m = self.cfg, self.matcher
            if got:
                got["key"] = str(got.get("key") or f"{src.name}:{title_key(got.get('artist'))}:{title_key(got['title'])}")
            if got and got["key"] != self.current and got["key"] != self.suspect:
                why = None
                st = _probe(m).heard(src.name, got["title"], got.get("artist") or "", album=got.get("album"))
                cat = self.catalog()
                if m.record and m.fit >= m.settled_fit:
                    if st["record_id"] != str(m.record["id"]):
                        why = f"doesn't continue {m.record.get('title')}"
                elif cat and not owns(cat, got.get("artist") or "", got["title"]):
                    why = "not on any record you own"
                if why:                                  # a second opinion before announcing
                    self.suspect = got["key"]
                    self.attempts = [self.t - self.track_start + c["suspect_recheck_s"]]
                    self.log(f"identifier: held for a re-check ({why}): {got.get('artist')} - {got['title']}")
                    return
            if got:
                mark_t = None
                if got.get("offset") is not None and got["key"] != self.current:
                    mark_t = pt - clip_s - float(got["offset"])
                ev = [f"{src.name}: {got['title']}" + (f" by {got['artist']}" if got.get("artist") else "")
                      + (f" [{got['album']}]" if got.get("album") else "")]
                self._identified(src.name, got, album=got.get("album"), mark_t=mark_t, evidence=ev)
            elif last_try:
                if (c["local_stop_on_recognizer"] and self.local_on and not self.local_stopped
                        and self.local_misses and self.current is None):
                    self._local_stop("track", "the recognizer found nothing either")
                self._guess()
            self.next_recheck = now + c["recheck_s"]
            if got and got.get("offset") is not None:
                self._schedule_by_length(got, now - clip_s)

    def _guess(self):
        """No match after every try and the record is known: it's probably the record's next track."""
        m, p = self.matcher, self.play
        self.current = None
        rec, pos = m.record, m.pos
        if not (rec and pos and pos[-1] + 1 < len(rec["tracks"])):
            self.log("identifier: no match after every try")
            return
        nxt = rec["tracks"][pos[-1] + 1]
        if side_letter(nxt.get("n")) != side_letter(rec["tracks"][pos[-1]].get("n")):
            return
        track = {"title": nxt["title"], "artist": rec.get("artist") or "", "album": rec.get("title") or "",
                 "record_id": str(rec["id"])}
        if side_letter(nxt.get("n")):
            track["side"] = side_letter(nxt.get("n"))
        if nxt.get("n"):
            track["n"] = str(nxt["n"])
        self._flush_start()
        self.after_gap = None
        self.emit("track.identified", {"index": p.index, "track": {k: v for k, v in track.items() if v},
                                       "method": "guess",
                                       "evidence": [f"no match after every try; next on {rec.get('title')}"]}, play=p)
        self.log(f"identifier: no match; probably {nxt['title']} (next on {rec.get('title')})")

    def _schedule_by_length(self, got, clip_start):
        """The recognizer said where in the song this clip starts: with the published length, try again just after
        the song should end (first plays of gapless sides announce on time). clip_start = audio-clock time."""
        c = self.cfg
        i, L = track_len(self.matcher.record, got["title"])
        if not L:
            return
        start = clip_start - float(got["offset"]) * self.len_k
        pv = self.len_prev
        if pv and i == pv["i"] + 1 and LEN_K_RANGE[0] < (start - pv["start"]) / pv["len"] < LEN_K_RANGE[1]:
            self.len_k = (start - pv["start"]) / pv["len"]
            start = clip_start - float(got["offset"]) * self.len_k
        if not pv or pv["i"] != i:
            self.len_prev = {"i": i, "start": start, "len": L}
        end = start + L * self.len_k
        now = self.t
        if end < now - 120:
            return
        self.next_recheck = max(end + c["len_id_after"], now + c["len_retry"])
        self.next_local = max(self.next_local, end - c["boundary_lead"])

    # ---------- a play ends ----------
    def _end_play(self, e):
        self._flush_start()
        self.after_gap = None
        p, m = self.play, self.matcher
        self.play = None
        duration = round(max(0.0, e["end"] - p.t0), 1)
        st = m.state("side over")
        rid, side, how = st["record_id"], st["side"], p.how
        self._close_trace(p, e["end"], rid, side)
        if not rid and p.announced and not m.titles:     # nothing heard contradicts what was announced
            rid, side, how = p.announced["record_id"], p.announced.get("side"), "announced"
        self.last_side = {"record_id": rid, "ended": self.clock()} if rid else None
        ended_wall = self.clock() - (self.t - e["end"])
        lp = self.last_play
        more = self._more_on_side() if rid else False
        in_chain = bool(lp and lp.get("more") and not p.rejoin and not rid and not p.cuts and p.id is not None
                        and (lp["record_id"] or lp["titles"]) and p.started - lp["ended"] <= self.cfg["rejoin_s"])
        if in_chain:
            # nothing named this play: it may be a piece of the side before (decision 82); if the next play goes on
            # with that side, this one joins it too
            self.last_play = {**lp, "members": lp["members"] + [p.id], "ended": ended_wall}
        elif p.id is not None and not p.cuts:
            root = lp if p.rejoin else None
            self.last_play = {"play_id": root["play_id"] if root else p.id, "into": None,
                              "record_id": rid or (root or {}).get("record_id"), "side": side or (root or {}).get("side"),
                              "titles": _songs_in_order((list(root["titles"]) if root else []) + list(m.titles)),
                              "members": [], "ended": ended_wall, "more": more}
        else:
            self.last_play = None
        marks = list(p.marks)
        self.current = None
        if self.groove:
            self.groove.reset()
        ended_ts = self.clock() - (self.t - e["end"])
        if p.id is None:                                   # the store never answered: nothing to close
            self._err("play ended before the store gave it an id: not stored")
            return
        if self.mode != "live" or getattr(p, "unstored", False) or self.prints is None:
            q = self._judge_here(rid, side, marks, duration)
            status = "rejected" if duration < self.cfg["retain_min_s"] else ("labelled" if rid else "pending")
            self.emit("play.ended", {"duration_s": duration, "quality": q, "status": status}, play=p, ts=ended_ts)
            self.log(f"identifier: play {p.id} ended ({duration:.0f}s, {status}, {q})")
            return
        body = {"duration_s": duration, "marks": marks}
        if rid:
            body["record_id"] = rid
            if side:
                body["side"] = side
            body["how"] = how or "local"
        if duration < self.cfg["retain_min_s"] and not p.rejoin and not (in_chain and duration >= FRAGMENT_MIN_S):
            body = {"duration_s": duration, "marks": marks, "reason": f"too short ({duration:.0f}s)"}
        cuts = list(p.cuts)
        self.closer(lambda: self._close(p, body, cuts, duration, ended_ts))

    def _judge_here(self, rid, side, marks, duration):
        """Staging / unstored plays: judge from this play's own marks (the store does it for stored plays)."""
        rec = self._record(rid)
        if not rec or not side:
            return "partial"
        tracks = rec.get("tracks") or []
        on_side = [i for i, t in enumerate(tracks) if side_letter(t.get("n")) == side] if not side.startswith("?") \
            else list(range(len(tracks)))
        pos_of = {i: n for n, i in enumerate(on_side, 1)}
        heard = []
        for mk in sorted((x for x in marks if x.get("title")), key=lambda x: x["start_t"]):
            i = next((j for j in on_side if hit(mk["title"], tracks[j].get("title"))), None)
            if i is not None and all(h["pos"] != pos_of[i] for h in heard):
                heard.append({"pos": pos_of[i], "start_t": mk["start_t"], "end_t": None, "source": mk["source"]})
        for a, b in zip(heard, heard[1:]):
            a["end_t"] = b["start_t"]
        if not heard:
            return "partial"
        side_tracks = [{"pos": pos_of[i], "len": tracks[i].get("len")} for i in on_side]
        return judge(side, side_tracks, heard, duration)["verdict"]

    def _close(self, p, body, cuts, duration, ended_ts):
        """Closing thread: split off earlier records, close, then say how the play ended. Retries while the store
        is unreachable (CLOSE_GIVE_UP_S, the prints still being sent included), so a store restart at the end of a
        side loses nothing. Past that, the prints the store never took and the close itself go to the spool
        (<data>/prints-spool), which the background loop sends when the store answers again."""
        deadline = time.monotonic() + CLOSE_GIVE_UP_S

        def call(fn, *a):
            while True:
                try:
                    return fn(*a)
                except Unavailable as e:
                    if self.sync_prints or time.monotonic() > deadline:
                        raise
                    self._err(f"closing play {p.id}: {e}; retrying")
                    time.sleep(CLOSE_RETRY_S)
        job = {"play_id": p.id, "body": body, "cuts": [dict(c) for c in cuts], "rejoin": p.rejoin,
               "rejoin_with": getattr(p, "rejoin_with", [])}
        try:
            left = p.building.stop(timeout=None if self.sync_prints else max(0.0, deadline - time.monotonic()))
            if left:
                raise Unavailable(f"the store took none of the last {len(left)} batch(es) of prints in "
                                  f"{CLOSE_GIVE_UP_S}s")
            r = self._store_close(job, call)
        except (Unavailable, Rejected) as e:
            self._err(f"closing play {p.id} failed: {e}")
            left = p.building.left()
            if isinstance(e, Unavailable) and self._spool(job, left):
                self.log(f"identifier: play {p.id}: {len(left)} unsent batch(es) and its close kept in the spool; "
                         f"sent when the store answers")
            r = {"status": "pending"}
        q = r.get("quality") or ("partial" if r.get("status") != "rejected" else "suspect")
        with self.lock:
            self.emit("play.ended", {"duration_s": duration, "quality": q, "status": r.get("status") or "pending"},
                      play=p, ts=ended_ts)
            if self.side_state:
                doc = {"take": str(p.id), "state": "closed", "status": archive_status(r, duration),
                       "record_id": r.get("record_id"), "side": r.get("side"), "quality": r.get("qscore"),
                       "marks": [{"t": mk["start_t"], "title": mk["title"], "artist": mk.get("artist") or "",
                                  "source": mk["source"]} for mk in body["marks"] if mk.get("title")],
                       "started": p.started}
                self._write_state(doc)
        self.log(f"identifier: play {p.id} closed: {r.get('status')}"
                 + (f" ({r.get('record_id')} side {r.get('side')}, {q})" if r.get("record_id") else ""))

    def _store_close(self, job, call, save=lambda job: None):
        """Split off earlier records, close, join: the store's part of closing a play. -> play_closed. Each step done
        is written into the job (and save(job) called), so a spooled retry carries on from there: a split's part is
        kept as soon as the store makes it, and a split done leaves the job once its part is closed. (The store's
        split is idempotent too, for the answer lost on the way back.)"""
        pid, body = job["play_id"], job["body"]
        while job["cuts"]:
            cut = job["cuts"][0]
            if cut.get("part") is None:
                cut["part"] = call(self.prints.split_play, pid, cut["t"])["play_id"]
                save(job)
            pb = {"duration_s": round(cut["t"], 1), "marks": cut["marks"]}
            if cut["record_id"]:
                pb.update(record_id=cut["record_id"], how=cut["how"] or "local")
                if cut["side"]:
                    pb["side"] = cut["side"]
            r = call(self.prints.close_play, cut["part"], pb)
            job["cuts"] = job["cuts"][1:]
            save(job)
            self.log(f"identifier: play {pid} split at {cut['t']:.1f}s -> play {cut['part']} {r['status']}")
        r = call(self.prints.close_play, pid, body)
        if job.get("rejoin") and r.get("status") != "rejected":
            try:
                j = call(self.prints.join_plays, job["rejoin"], list(job.get("rejoin_with") or []) + [pid],
                         body.get("record_id"), body.get("side"))
                self.log(f"identifier: play {pid} joined into play {job['rejoin']}: {j.get('status')}")
                r = {**r, "joined_into": job["rejoin"]}
            except (Unavailable, Rejected) as e:
                self._err(f"joining play {pid} into play {job['rejoin']} failed: {e} (left as a play of its own)")
        return r

    def _spool_dir(self):
        return self.data / "prints-spool" if self.data else None

    def _spool(self, job, left):
        d = self._spool_dir()
        if d is None:
            if left:
                self._err(f"play {job['play_id']}: {len(left)} batch(es) of prints never stored (no data dir)")
            return False
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{job['play_id']}.json"
        durable.write_text(f, json.dumps({**job, "batches": left}))   # prints not stored anywhere else yet
        return True

    def send_spool(self):
        """Background: plays whose close ran out of time, sent now the store may answer: their prints (batches the
        store already has are acknowledged), then the close. Unavailable: kept for next time. -> plays closed."""
        d = self._spool_dir()
        if d is None or self.prints is None or not d.exists():
            return 0
        n = 0
        for f in sorted(d.glob("*.json")):
            try:
                job = json.loads(f.read_text())
            except (OSError, ValueError) as e:
                self._err(f"spool {f.name}: unreadable ({e}); left for a person")
                continue
            def save(job, f=f):
                durable.write_text(f, json.dumps(job))
            try:
                for seq, batch in job.get("batches") or []:
                    self.prints.add_prints(job["play_id"], seq, batch)
                if job.get("batches"):
                    job["batches"] = []
                    save(job)
                r = self._store_close(job, lambda fn, *a: fn(*a), save)
            except Unavailable:
                return n
            except Rejected as e:
                self._err(f"spool: play {job['play_id']} refused by the store ({e}); dropped")
                f.unlink(missing_ok=True)
                continue
            f.unlink(missing_ok=True)
            n += 1
            self.log(f"identifier: play {job['play_id']} stored late from the spool: {r.get('status')}")
        return n

    def _write_state(self, doc):
        tmp = self.side_state.with_name(self.side_state.name + ".tmp")
        tmp.write_text(json.dumps(doc))
        os.replace(tmp, self.side_state)

    # ---------- locked groove ----------
    def _groove_lock(self, score):
        with self.lock:
            p = self.play
            if p is None:
                return
            self.emit("groove.locked", {"t": round(self.play_t(), 1), "score": round(score, 3)}, play=p)
            self._idlog(source="groove", play_id=p.id, t=round(self.play_t(), 2), score=int(score * 100),
                        result="locked")
            self.log(f"identifier: LOCKED GROOVE? the same revolution repeating (similarity {score:.2f})")

    def _groove_clear(self):
        with self.lock:
            p = self.play
            if p is None:
                return
            self.emit("groove.cleared", {"t": round(self.play_t(), 1)}, play=p)
            self._idlog(source="groove", play_id=p.id, t=round(self.play_t(), 2), result="cleared")

    # ---------- announcements ----------
    def announce(self, record_ref):
        """record_ref = {"record_id", "artist"?, "title"?, "side"?} (already resolved). -> play id it applies to,
        or None (the next play)."""
        with self.lock:
            self.announced = {"record": record_ref, "at": self.clock()}
            p, m = self.play, self.matcher
            if p is not None and m is not None and m.record is None:
                p.announced = record_ref
                prev = None
                if self.last_side:
                    prev = {"record_id": self.last_side["record_id"],
                            "ended_s_ago": self.clock() - self.last_side["ended"]}
                m.prefer = preferences(record_ref["record_id"], prev, self.cfg["flip_s"])
                return p.id
            return None

    # ---------- restarts ----------
    def _resume_file(self):
        return self.data / "resume.json" if self.data else None

    def suspend(self):
        """Shutdown mid-side: save what a restart needs to carry on with the same play. The prints still queued get
        SUSPEND_FLUSH_S to reach the store, outside the lock (nothing waits on the network holding it); what didn't
        goes into the resume file and is sent first when the play resumes."""
        f = self._resume_file()
        if f is None or self.mode != "live":
            return
        with self.lock:
            p = self.play
            if f.exists():
                f.unlink()
            if p is None or p.id is None or getattr(p, "unstored", False):
                return
            self._flush_start()
            m = self.matcher
            st = {"saved": self.clock(), "key": p.key, "play_id": p.id, "started": p.started, "t": self.play_t(),
                  "marks": p.marks, "cuts": p.cuts, "index": p.index, "how": p.how, "announced": p.announced,
                  "current": self.current,
                  "matcher": {"titles": m.titles, "record_id": str(m.record["id"]) if m.record else None,
                              "pos": m.pos, "misfits": m.misfits, "albums": dict(m.albums),
                              "not_this": sorted(m.not_this), "starts": m.starts,
                              "late_checked": sorted(m.late_checked), "misfit_at": m.misfit_at,
                              "misfit_title": m.misfit_title}}
            building = p.building
            if not self.sync_prints:
                building._queue()             # everything heard so far, in batches, before the lock is let go
        try:
            building.stop(timeout=None if self.sync_prints else SUSPEND_FLUSH_S)
        except Unavailable as e:
            self._err(f"suspending play {p.id}: {e}")
        st["unsent"] = building.left()
        durable.write_text(f, json.dumps(st))   # a power cut leaves the old state or this, never half of it
        self.log(f"identifier: play {p.id} suspended at {st['t']:.0f}s "
                 f"(resumable for {self.cfg['resume_max_gap']:.0f}s"
                 + (f"; {len(st['unsent'])} batch(es) of prints to send first" if st["unsent"] else "") + ")")

    def _resume(self):
        f = self._resume_file()
        if f is None or self.mode != "live" or self.prints is None or not f.exists():
            return
        try:
            st = json.loads(f.read_text())
            f.unlink()
        except (OSError, ValueError):
            return
        gap = self.clock() - st.get("saved", 0)
        if gap > self.cfg["resume_max_gap"]:
            self.log(f"identifier: not resuming play {st.get('play_id')} (stopped {gap:.0f}s ago)")
            return
        try:
            r = self.prints.open_play(st["key"], iso(st["started"]), self.engine_ref)
        except (Unavailable, Rejected) as e:
            self.log(f"identifier: not resuming play {st.get('play_id')}: {e}")
            return
        if r["created"] or r["play_id"] != st["play_id"]:
            self.log(f"identifier: not resuming play {st['play_id']}: it's no longer building")
            return
        pt = st["t"] + gap                                  # the audio missed during the restart advances the clock
        p = Play(self.t - pt, st["started"], st["key"])
        p.id = r["play_id"]
        p.engine = self.engine_make(round(pt / (128 / 16000)))
        p.building = Building(self.prints, p.id, p.engine.step_s, next_seq=r["next_seq"], sync=self.sync_prints,
                              log=self.log)
        try:
            p.building.requeue([(seq, b) for seq, b in st.get("unsent") or [] if seq >= r["next_seq"]])
        except (Unavailable, Rejected) as e:
            self._err(f"resuming play {p.id}: prints saved at shutdown not stored ({e})")
        p.marks, p.cuts, p.index, p.how, p.announced = st["marks"], st["cuts"], st["index"], st["how"], st["announced"]
        self.play = p
        self._reset_side()
        ms, m = st["matcher"], self.matcher
        m.titles, m.pos, m.misfits = ms["titles"], ms["pos"], ms["misfits"]
        m.albums, m.not_this = collections.Counter(ms["albums"]), set(ms["not_this"])
        m.starts = list(ms.get("starts") or [None] * len(m.titles))       # older files: start times unknown
        m.late_checked = set(ms.get("late_checked") or ([str(ms["record_id"])] if ms["record_id"] else []))
        m.misfit_at, m.misfit_title = ms.get("misfit_at"), ms.get("misfit_title")
        m.record = m.by_id.get(ms["record_id"]) if ms["record_id"] else None
        self.current = st.get("current")
        self.seg.playing = True
        try:
            self.fp_ready = self.prints.labelled() > 0
        except (Unavailable, Rejected):
            pass
        self._new_track(self.t)
        self.log(f"identifier: play {p.id} RESUMED at {pt:.0f}s ({gap:.1f}s missed)")

    # ---------- background ----------
    def flush(self):
        """Background: deliver queued events and the identification log; send spooled closes."""
        sent = self.feed_out.flush()
        try:
            self.send_spool()
        except Exception as e:                           # never let the spool stop the feed
            self._err(f"spool: {type(e).__name__}: {e}")
        if self.idlog and self.prints is not None:
            with self.lock:
                batch, self.idlog = self.idlog[:500], self.idlog[500:]
            try:
                self.prints.log(batch)
            except (Unavailable, Rejected) as e:
                if isinstance(e, Unavailable):
                    with self.lock:
                        self.idlog = (batch + self.idlog)[-5000:]
        return sent

    def state(self):
        with self.lock:
            p = self.play
            out = {"playing": p is not None, "level_db": round(min(0.0, self.level), 1),
                   "music_db": round(self.seg.music_db, 1), "floor_db": round(self.seg.floor_db, 1),
                   "outbox": self.feed_out.depth()}
            if p is not None and p.id is not None:
                out.update(play_id=p.id, track_index=p.index)
            return out
