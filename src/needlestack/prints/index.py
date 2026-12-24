"""Hashing and lookups (docs/prints.md "Prints and engines", "Lookups"). Ported from the prototype's fpstore.

Raw prints are Olaf triples (t1, f1, t2, f2, t3, f3): t in 8 ms steps, f in frequency bins. They are hashed here
(not by the caller) so a lookup can re-hash a clip over a speed grid: a turntable running 0.5 % off moves every
frequency bin, and Olaf's hash encodes exact bins.
"""
from __future__ import annotations

import collections

STEP_S = 128 / 16000                                     # one Olaf time step
SPEEDS = [round(-0.015 + 0.0025 * i, 4) for i in range(13)]   # -1.5 % .. +1.5 %, includes 0
BIN = 0.1                                                # seconds: offset histogram bin
MIN_SCORE = 15                                           # votes (3 adjacent bins) for a confident match
MIN_RATIO = 4                                            # ...and this many times the best rival
RARE_TOP = 0.02                                          # most common share of distinct hashes left out of the rare passes
RARE_FLOOR = 8                                           # never call a hash common below this many occurrences
MIN_RARE = 40                                            # rare prints a clip needs before it's worth a lookup


def fp_hash(t1, f1, t2, f2, t3, f3):
    """olaf_fp_extractor_hash() in Python (Olaf forces the magnitude bits to 0)."""
    h = (t3 - t1) & 63
    h |= (f1 > f2) << 6 | (f2 > f3) << 7 | (f3 > f1) << 8
    h |= ((t2 - t1) > (t3 - t2)) << 12 | (abs(f2 - f1) > abs(f3 - f2)) << 13
    h |= ((f1 >> 1) & 255) << 14 | ((abs(f2 - f1) >> 2) & 63) << 22 | ((abs(f3 - f2) >> 2) & 63) << 28
    return h


def single_tone(f1, f2, f3):
    """All peaks at (nearly) one frequency: a steady tone (hum, a held note) that matches everywhere."""
    return abs(f2 - f1) < 4 and abs(f3 - f2) < 4


def speed_rows(raws, speeds=None):
    """{(hash, speed index, t)} for the clip at every speed in `speeds` (default: the whole grid), and the hashes
    that are single tones. Times are scaled relative to the clip's first print (scaling absolute time would move the
    offset between speed variants)."""
    speeds = SPEEDS if speeds is None else speeds
    base = min(r[0] for r in raws)
    rows, tone = set(), set()
    for si, s in enumerate(speeds):          # the clip runs k x fast vs the reference: freqs / k, times * k
        k = 1 + s
        for t1, f1, t2, f2, t3, f3 in raws:
            g1, g2, g3 = round(f1 / k), round(f2 / k), round(f3 / k)
            u1 = base + round((t1 - base) * k)
            u2, u3 = u1 + round((t2 - t1) * k), u1 + round((t3 - t1) * k)
            h = fp_hash(u1, g1, u2, g2, u3, g3)
            rows.add((h, si, u1))
            if single_tone(g1, g2, g3):
                tone.add(h)
    return rows, tone, base


def vote(hits, raws, base, step=STEP_S, speeds=None):
    """hits = [(speed index into `speeds`, play id, offset in steps, side id)] -> the best (play, offset, speed) and its
    rival."""
    speeds = SPEEDS if speeds is None else speeds
    if not hits:
        return None
    binw = BIN / step
    side_of = {tk: sd for _, tk, _, sd in hits}
    votes = collections.Counter((s, tk, round(d / binw)) for s, tk, d, _ in hits)
    (s, tk, b), _ = votes.most_common(1)[0]
    score = sum(votes.get((s, tk, b + d), 0) for d in (-1, 0, 1))
    # rivals: the same play > 1 s away, or a play of a DIFFERENT side (other plays of this side agree, not compete)
    second = 0
    for (s2, tk2, b2), _n in votes.items():
        rival = abs(b2 - b) > 10 if tk2 == tk else side_of.get(tk2) != side_of.get(tk)
        if rival:
            second = max(second, sum(votes.get((s2, tk2, b2 + d), 0) for d in (-1, 0, 1)))
    k = 1 + speeds[s]
    last = max(r[0] for r in raws)
    return {"play_id": tk, "t": (b * binw + base + (last - base) * k) * step, "speed": speeds[s], "score": score,
            "second": second, "confident": score >= MIN_SCORE and score >= MIN_RATIO * second}
