"""Loudness of 16-bit little-endian PCM, without numpy."""
from __future__ import annotations

import array
import math
import sys

FULL = 32767


def _db(x):
    return -120.0 if x <= 0 else max(-120.0, 20 * math.log10(x))


class Meter:
    """Feed s16le PCM; keeps peak, clipped-sample count, total energy and a per-second RMS envelope."""
    def __init__(self, rate=44100, channels=2):
        self.per_s = rate * channels
        self.peak = 0
        self.clipped = 0
        self.sumsq = 0.0
        self.n = 0
        self.envelope = []
        self._acc, self._acc_n = 0.0, 0

    def feed(self, pcm: bytes):
        a = array.array("h")
        a.frombytes(pcm[: len(pcm) - len(pcm) % 2])
        if sys.byteorder == "big":
            a.byteswap()
        i = 0
        while i < len(a):
            take = min(len(a) - i, self.per_s - self._acc_n)
            seg = a[i:i + take]
            s = float(sum(v * v for v in seg))
            hi = max(seg, default=0)
            lo = min(seg, default=0)
            self.peak = max(self.peak, hi, -lo if lo > -32768 else FULL)
            self.clipped += sum(1 for v in seg if v >= FULL or v <= -FULL)
            self.sumsq += s
            self.n += take
            self._acc += s
            self._acc_n += take
            if self._acc_n == self.per_s:
                self.envelope.append(round(_db(math.sqrt(self._acc / self._acc_n) / FULL), 1))
                self._acc, self._acc_n = 0.0, 0
            i += take

    def summary(self):
        env = sorted(self.envelope)
        floor = env[max(0, len(env) // 10 - 1)] if env else -120.0
        return {"peak_db": round(_db(self.peak / FULL), 2),
                "rms_db": round(_db(math.sqrt(self.sumsq / self.n) / FULL), 2) if self.n else -120.0,
                "floor_db": floor, "clipped": self.clipped}


def trim(envelope, floor_db, margin_db=12.0, pad_s=1.0, min_run=2):
    """(start_s, end_s) of the music in a take: from the first to the last run of `min_run`+ seconds louder than
    floor + margin, padded. None if nothing is loud enough (a take with no music)."""
    bar = floor_db + margin_db
    loud = [v > bar for v in envelope]
    runs = [i for i in range(len(loud) - min_run + 1) if all(loud[i:i + min_run])]
    if not runs:
        return None
    start = max(0.0, runs[0] - pad_s)
    end = min(float(len(envelope)), runs[-1] + min_run + pad_s)
    return {"start_s": start, "end_s": end}
