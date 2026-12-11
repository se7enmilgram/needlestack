"""The fingerprinting boundary, independent of any engine.

An engine adapter (Olaf, or anything else) implements ``Fingerprinter``. Tests never depend on
what the prints *are*; they depend on properties every usable engine must have, checked by
``check_properties`` against synthetic audio:

* deterministic    - the same audio produces the same prints
* repeatable       - two plays of the same song (different surface noise) share many prints
* discriminative   - different songs share few
* quiet on noise   - silence / surface noise / run-out produce few prints per second
* timed            - every print's time lies inside the audio, in order

Each adapter declares its own thresholds (``contract``). ``ToyFingerprinter`` is a tiny
landmark fingerprinter used as the reference implementation in tests; it is not for production.
"""
from __future__ import annotations

from typing import Protocol

import numpy as np

from . import synth


class Fingerprinter(Protocol):
    name: str
    sample_rate: int
    contract: dict

    def prints(self, pcm: np.ndarray) -> list[tuple[float, int]]:
        """mono float32 PCM at sample_rate -> [(time_s, hash)], time-ordered."""


DEFAULT_CONTRACT = {"repeat_min": 0.25, "cross_max": 0.05, "noise_max_per_s": 3.0}


def overlap(a, b):
    """Fraction of a's distinct hashes also present in b."""
    ha, hb = {h for _, h in a}, {h for _, h in b}
    return len(ha & hb) / max(1, len(ha))


class ToyFingerprinter:
    name = "toy"
    sample_rate = synth.SR
    contract = DEFAULT_CONTRACT

    def __init__(self, n_fft=2048, hop=256, peaks=3, fan=3, span=12, min_db=-45.0, rel_db=15.0):
        self.n_fft, self.hop, self.peaks, self.fan, self.span = n_fft, hop, peaks, fan, span
        self.min_db, self.rel_db = min_db, rel_db

    def _spec(self, pcm):
        if len(pcm) < self.n_fft:
            return np.zeros((0, self.n_fft // 2 + 1))
        idx = np.arange(0, len(pcm) - self.n_fft + 1, self.hop)
        frames = np.stack([pcm[i:i + self.n_fft] for i in idx]) * np.hanning(self.n_fft)
        mag = np.abs(np.fft.rfft(frames, axis=1)) / (self.n_fft / 4)
        return 20 * np.log10(mag + 1e-9)

    def prints(self, pcm):
        S = self._spec(np.asarray(pcm, np.float32))
        lo, hi = 4, S.shape[1] - 1 if S.size else 0
        peaks = []
        for t, row in enumerate(S):
            band = row[lo:hi]
            if not band.size:
                continue
            thr = max(self.min_db, float(np.median(band)) + self.rel_db)
            loc = np.where((band[1:-1] > band[:-2]) & (band[1:-1] >= band[2:]) & (band[1:-1] > thr))[0] + 1
            top = loc[np.argsort(band[loc])[::-1][:self.peaks]]
            peaks += [(t, int(f + lo)) for f in sorted(top)]
        out = []
        for i, (t1, f1) in enumerate(peaks):
            n = 0
            for t2, f2 in peaks[i + 1:]:
                if t2 - t1 > self.span:
                    break
                if t2 == t1:
                    continue
                out.append((t1 * self.hop / self.sample_rate, (f1 << 18) | (f2 << 6) | (t2 - t1)))
                n += 1
                if n >= self.fan:
                    break
        return out


def check_properties(fp: Fingerprinter, song_s=20.0):
    """Run the property contract; returns {property: (value, limit, ok)}."""
    c = {**DEFAULT_CONTRACT, **getattr(fp, "contract", {})}
    sr = fp.sample_rate
    a1, _ = synth.render(synth.Side([synth.Song(1, song_s)], play_seed=1), sr)
    a1b, _ = synth.render(synth.Side([synth.Song(1, song_s)], play_seed=2), sr)
    a2, _ = synth.render(synth.Side([synth.Song(2, song_s)], play_seed=1), sr)
    noise, _ = synth.render(synth.Side([synth.Gap(10), synth.RunOut(10)], play_seed=3), sr)
    p1, p1b, p2, pn = fp.prints(a1), fp.prints(a1b), fp.prints(a2), fp.prints(noise)
    times = [t for t, _ in p1]
    res = {
        "deterministic": (float(fp.prints(a1) == p1), 1.0, fp.prints(a1) == p1),
        "repeatable": (overlap(p1, p1b), c["repeat_min"], overlap(p1, p1b) >= c["repeat_min"]),
        "discriminative": (overlap(p1, p2), c["cross_max"], overlap(p1, p2) <= c["cross_max"]),
        "quiet_on_noise": (len(pn) / (len(noise) / sr), c["noise_max_per_s"], len(pn) / (len(noise) / sr) <= c["noise_max_per_s"]),
        "timed": (float(bool(p1)), 1.0, bool(p1) and times == sorted(times) and 0 <= times[0] and times[-1] <= len(a1) / sr),
    }
    return res
