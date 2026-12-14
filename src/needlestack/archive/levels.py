"""Loudness of 16-bit little-endian PCM: numpy when installed (about 1/20 of the CPU on a Pi), plain Python otherwise."""
from __future__ import annotations

import array
import math
import sys

try:
    import numpy as np
except ImportError:                                     # optional: the stdlib path gives the same numbers
    np = None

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
        v = np.frombuffer(a, dtype=np.int16).astype(np.int64) if np is not None else None
        i = 0
        while i < len(a):
            take = min(len(a) - i, self.per_s - self._acc_n)
            if v is not None:
                seg = v[i:i + take]
                s = float(np.dot(seg, seg))
                hi, lo = (int(seg.max()), int(seg.min())) if take else (0, 0)
                self.clipped += int(np.count_nonzero((seg >= FULL) | (seg <= -FULL)))
            else:
                seg = a[i:i + take]
                s = float(sum(x * x for x in seg))
                hi, lo = max(seg, default=0), min(seg, default=0)
                self.clipped += sum(1 for x in seg if x >= FULL or x <= -FULL)
            self.peak = max(self.peak, hi, -lo if lo > -32768 else FULL)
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
        # the quietest ~3% of seconds: lead-in / run-out / gaps. (10% reached into the music on full sides.)
        floor = env[len(env) // 33] if env else -120.0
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
