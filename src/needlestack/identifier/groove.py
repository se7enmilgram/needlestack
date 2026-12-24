"""Locked groove (docs/identifier.md, "Robustness"): the same audio repeating once per platter revolution (1.8 s at
33 1/3, 1.33 s at 45). Ported from the prototype's groove watcher.

Every STEP seconds of music the last WIN seconds become a log spectrogram (10 ms frames), compared with itself
shifted by one revolution (+-3 %: platter drift). A stuck needle replays the groove, crackle and all, so the
similarity is ~0.9; music doesn't (calibrated 2026-12-06 on whole-side captures: a clean side plus four skidding
plays and loop-based electronic music: max 0.73; two real locks: 0.92-0.95). FIRE checks in a row at >= THRESHOLD
= locked (~17 s of audio); CLEAR checks below RELEASE = playing again. Needs numpy.
"""
from __future__ import annotations

import collections
import threading

RATE = 16000
WIN, STEP = 12.0, 2.5
THRESHOLD, RELEASE = 0.80, 0.60
FIRE, CLEAR = 3, 2
HOP, NFFT = 160, 1024


def _spec(np, x):
    fr = np.lib.stride_tricks.sliding_window_view(x, NFFT)[::HOP] * np.hanning(NFFT)
    S = np.log1p(np.abs(np.fft.rfft(fr, axis=1))[:, 4:300])
    return S - S.mean(axis=0)


def _sim(np, S, lag):
    a, b = S[:-lag], S[lag:]
    return float((a * b).sum() / (np.sqrt((a * a).sum() * (b * b).sum()) + 1e-9))


def score(pcm, rpms=(33.333, 45.0), rate=RATE):
    """Best revolution-lag self-similarity of s16le mono PCM over the given speeds (0..1)."""
    import numpy as np
    x = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    if rate != RATE:
        x = np.interp(np.arange(int(len(x) * RATE / rate)) * rate / RATE, np.arange(len(x)), x).astype(np.float32)
    if len(x) < RATE * 6 or np.sqrt((x ** 2).mean()) < 50:
        return 0.0
    S = _spec(np, x)
    best = 0.0
    for rpm in rpms:
        p = 60.0 / rpm
        for lag in range(int(p * 0.97 * 100), int(p * 1.03 * 100) + 1):
            best = max(best, _sim(np, S, lag))
    return best


def rpms_for(rpm):
    return (33.333,) if rpm == 33 else (45.0,) if rpm == 45 else (33.333, 45.0)


class GrooveWatch:
    """feed() 0.5 s chunks of music; reset() on a gap or a new side. on_lock(score) / on_clear() are called from
    whatever runs submit()'s jobs (a worker thread live, inline in tests)."""

    def __init__(self, on_lock, on_clear, submit, chunk_s=0.5):
        self.on_lock, self.on_clear, self.submit = on_lock, on_clear, submit
        self.buf = collections.deque(maxlen=int(WIN / chunk_s))
        self.every = int(STEP / chunk_s)
        self.n = self.hits = self.misses = 0
        self.locked = False
        self.rpms = rpms_for(None)
        self.busy = threading.Lock()
        self.last = 0.0

    def set_rpm(self, rpm):
        self.rpms = rpms_for(rpm)

    def reset(self):
        self.buf.clear()
        self.n = self.hits = self.misses = 0
        if self.locked:
            self.locked = False
            self.on_clear()

    def feed(self, chunk):
        self.buf.append(chunk)
        self.n += 1
        if self.n % self.every or len(self.buf) < self.buf.maxlen or self.busy.locked():
            return
        self.submit(self._check, b"".join(self.buf), self.rpms)

    def _check(self, pcm, rpms):
        with self.busy:
            s = self.last = score(pcm, rpms)
            if s >= THRESHOLD:
                self.hits, self.misses = self.hits + 1, 0
                if self.hits >= FIRE and not self.locked:
                    self.locked = True
                    self.on_lock(s)
            else:
                self.hits = 0
                if s < RELEASE:
                    self.misses += 1
                    if self.locked and self.misses >= CLEAR:
                        self.locked = False
                        self.on_clear()
