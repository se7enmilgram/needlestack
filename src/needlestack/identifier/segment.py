"""Levels and segmentation (docs/identifier.md section 1): 0.5 s windows of level in, plays and track starts out.

Pure: give it each window's level in dBFS, in order; it keeps its own clock (window i covers [i*0.5, (i+1)*0.5)).
Ported from the prototype's Tracker.feed, which every rule below was tuned on.
"""
from __future__ import annotations

from collections import deque

WIN = 0.5
FLOOR_DB = -70.0            # always quiet below this (stylus up ~ -79)
DROP_DB = 18.0              # quiet = this far below the sound level
NOISE_MARGIN_DB = 10.0      # sound = this far above the measured idle floor
SIDE_START_DROP_DB = 24.0   # between sides, sound = within this of the music level
GAP_SECS = 1.5              # quiet this long = a track boundary
SIDE_END_SECS = 10.0        # quiet this long = side over
SIDE_MORE_SECS = 20.0       # ...when the known record has more on this side
MUSIC_DEFAULT_DB = -30.0    # assumed music level until 20 music windows are measured
REF_WINDOWS = 120           # sound / music level = p75 of the last 60 s
IDLE_WINDOWS = 40           # levels heard in long silences (the idle noise floor)


def _p75(xs):
    s = sorted(xs)
    return s[int(len(s) * 0.75)]


class Segmenter:
    """feed(db) -> events, each a dict with "type":
       play.started {t}           first music (after a side ended, or at start-up)
       track.started {t}          sound after a gap (not the play's first track: play.started is that)
       gap {t}                    GAP_SECS of quiet reached (t = when)
       play.ended {end, closed_at}  the side-over wait ran out; end = last sound
    more_on_side() -> bool: the known record has another track after the current one on this side (the identifier
    answers this from the matcher; False = unknown record or its last track)."""

    def __init__(self, more_on_side=lambda: False):
        self.more_on_side = more_on_side
        self.t = 0.0
        self.music = deque(maxlen=REF_WINDOWS)     # music levels, kept across sides
        self.levels = deque(maxlen=REF_WINDOWS)    # levels above the floor this side -> sound level
        self.idle = deque(maxlen=IDLE_WINDOWS)
        self.quiet_n = 0                          # windows of continuous quiet
        self.playing = False
        self.side_over = False

    @property
    def music_db(self):
        return _p75(self.music) if len(self.music) >= 20 else MUSIC_DEFAULT_DB

    @property
    def floor_db(self):
        if len(self.idle) >= 6:
            return max(FLOOR_DB, sorted(self.idle)[len(self.idle) // 2] + NOISE_MARGIN_DB)
        return FLOOR_DB

    def threshold(self, floor):
        return max(floor, _p75(self.levels) - DROP_DB) if len(self.levels) >= 20 else floor

    def feed(self, db):
        t0, t1 = self.t, self.t + WIN
        self.t = t1
        mref = self.music_db
        is_music = db >= max(FLOOR_DB, mref - DROP_DB)
        if is_music:
            self.music.append(db)
        floor = self.floor_db
        if db >= floor and not (self.side_over and db < mref - SIDE_START_DROP_DB):   # run-out noise isn't a level
            self.levels.append(db)
        threshold = self.threshold(floor)
        bar = max(threshold, mref - SIDE_START_DROP_DB) if self.side_over else threshold
        out = []
        if db < bar:
            self.quiet_n += 1
            quiet = self.quiet_n * WIN
            if quiet >= GAP_SECS and db < threshold:
                self.idle.append(db)                     # what silence sounds like here
            if not self.playing:
                return out
            if self.quiet_n == round(GAP_SECS / WIN):
                out.append({"type": "gap", "t": t1})
            wait = SIDE_MORE_SECS if self.more_on_side() else SIDE_END_SECS
            if quiet >= wait:
                out.append({"type": "play.ended", "end": t1 - quiet, "closed_at": t1})
                self.playing, self.side_over = False, True
                self.levels.clear()                      # the next record may be much quieter / louder
            return out
        gap = self.quiet_n * WIN >= GAP_SECS
        if not self.playing:
            if is_music or self.side_over:
                out.append({"type": "play.started", "t": t0})
                self.playing, self.side_over = True, False
        elif gap:
            out.append({"type": "track.started", "t": t0})
        self.quiet_n = 0
        return out
