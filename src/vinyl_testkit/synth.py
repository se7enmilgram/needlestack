"""Synthetic record sides that look like real ones to a level detector and a fingerprinter.

Levels are modelled on measurements from a real install (USB interface, MM cartridge, LPs):

=====================  ==========================  =========================================
thing                  typical                     why it matters
=====================  ==========================  =========================================
music (RMS, 0.5 s)     -22 .. -14 dBFS             reference level for side start / gaps
inter-track gap        1.5 .. 4 s at -55 .. -45    track boundaries
quiet intro            -40 .. -34 for 5 .. 20 s    must NOT end a side or split it
surface noise floor    -58 .. -50, clicks ~0.5/s   differs every play (fingerprints must not)
lead-in groove         2 .. 8 s noise + drop thump
run-out groove         -55 with a click per rev    must NOT start a side (1.8 s at 33 1/3)
speed error            within +/-0.5 %             matcher speed tolerance
skid                   0.5 .. 30 s jump + click    play continues, coverage drops
=====================  ==========================  =========================================

Everything is deterministic: a song is defined by its seed (same seed = same music on every
play); surface noise, clicks and jitter come from the play seed.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

SR = 11025
REV_S = {33: 60 / (100 / 3), 45: 60 / 45, 78: 60 / 78}


def db(x):
    return 10 ** (x / 20)


def rms_db(x):
    return float(20 * np.log10(np.sqrt(np.mean(np.square(x), dtype=np.float64)) + 1e-12))


def levels(pcm, sr=SR, win_s=0.5):
    """RMS dBFS per window - what a level detector sees."""
    n = int(sr * win_s)
    k = len(pcm) // n
    return np.array([rms_db(pcm[i * n:(i + 1) * n]) for i in range(k)])


@dataclass(frozen=True)
class Song:
    seed: int
    seconds: float = 30.0
    level_db: float = -18.0
    intro_s: float = 0.0          # quiet intro length
    intro_db: float = -38.0
    title: str = ""


@dataclass(frozen=True)
class Gap:
    seconds: float = 2.5


@dataclass(frozen=True)
class LeadIn:
    seconds: float = 4.0


@dataclass(frozen=True)
class RunOut:
    seconds: float = 20.0
    level_db: float = -55.0


@dataclass(frozen=True)
class Skid:
    at_s: float                   # position in the side (before speed) where the needle jumps
    jump_s: float                 # seconds of programme skipped


@dataclass
class Side:
    segments: list
    play_seed: int = 0
    speed: float = 1.0            # 1.003 = 0.3 % fast
    floor_db: float = -54.0
    clicks_per_s: float = 0.5
    rpm: int = 33
    skids: list = field(default_factory=list)


def _song_audio(song: Song, sr: int) -> np.ndarray:
    rng = np.random.default_rng(10_000 + song.seed)
    n = int(song.seconds * sr)
    out = np.zeros(n, np.float32)
    key = rng.uniform(90.0, 180.0)                                # every song its own key and mode
    scale = key * 2 ** (np.sort(rng.choice(12, 7, replace=False)) / 12)
    t0 = 0
    while t0 < n:
        dur = int(rng.uniform(0.15, 0.5) * sr)
        t1 = min(n, t0 + dur)
        tt = np.arange(t1 - t0) / sr
        env = np.minimum(1, tt / 0.01) * np.exp(-tt * rng.uniform(2, 6))
        for _ in range(rng.integers(1, 4)):                       # chord of 1-3 notes
            f = scale[rng.integers(0, 7)] * 2 ** rng.integers(0, 4)
            for h, a in ((1, 1.0), (2, 0.5), (3, 0.25)):
                out[t0:t1] += (a * env * np.sin(2 * np.pi * f * h * tt)).astype(np.float32)
        t0 = t1
    beat = int(0.5 * sr)                                          # soft percussion
    for b in range(0, n - 400, beat):
        out[b:b + 400] += (rng.standard_normal(400) * np.exp(-np.arange(400) / 80) * 0.6).astype(np.float32)
    body = slice(int(song.intro_s * sr), n)
    out *= db(song.level_db) / (np.sqrt(np.mean(out[body] ** 2)) + 1e-12)
    if song.intro_s:
        k = int(song.intro_s * sr)
        out[:k] *= db(song.intro_db - song.level_db)
    return out


def _noise(n, side: Side, rng, sr):
    white = rng.standard_normal(n).astype(np.float32)
    pink = np.convolve(white, np.ones(8) / 8, mode="same").astype(np.float32)   # roll off highs
    pink *= db(side.floor_db) / (np.sqrt(np.mean(pink ** 2)) + 1e-12)
    for c in rng.random(int(side.clicks_per_s * n / sr)) * n:
        i = int(c)
        pink[i:i + 20] += db(-24) * np.exp(-np.arange(min(20, n - i)) / 4).astype(np.float32)
    return pink


def render(side: Side, sr: int = SR):
    """-> (pcm float32 mono in [-1, 1], truth). truth = [{kind, start_s, end_s, song?}] in output time."""
    rng = np.random.default_rng(side.play_seed)
    parts, truth, pos = [], [], 0.0
    for seg in side.segments:
        if isinstance(seg, Song):
            a, kind = _song_audio(seg, sr), "song"
        elif isinstance(seg, RunOut):
            a = np.zeros(int(seg.seconds * sr), np.float32)
            rev = int(REV_S[side.rpm] * sr)
            for i in range(int(rng.integers(0, rev)), len(a) - 40, rev):
                a[i:i + 40] += db(seg.level_db + 25) * np.exp(-np.arange(40) / 6)
            kind = "runout"
        elif isinstance(seg, LeadIn):
            a = np.zeros(int(seg.seconds * sr), np.float32)
            a[:200] += db(-20) * np.exp(-np.arange(200) / 30)      # needle drop
            kind = "leadin"
        else:
            a, kind = np.zeros(int(seg.seconds * sr), np.float32), "gap"
        parts.append(a)
        truth.append({"kind": kind, "start_s": pos, "end_s": pos + len(a) / sr,
                      **({"song": seg.seed, "title": seg.title} if kind == "song" else {})})
        pos += len(a) / sr
    pcm = np.concatenate(parts) if parts else np.zeros(0, np.float32)
    for sk in sorted(side.skids, key=lambda s: s.at_s, reverse=True):    # cut programme, add a click
        i, j = int(sk.at_s * sr), int((sk.at_s + sk.jump_s) * sr)
        pcm = np.concatenate([pcm[:i], pcm[j:]])
        pcm[i:i + 30] += db(-12) * np.exp(-np.arange(min(30, len(pcm) - i)) / 5)
        for t in truth:
            for k in ("start_s", "end_s"):
                if t[k] > sk.at_s:
                    t[k] = max(sk.at_s, t[k] - sk.jump_s)
        truth.append({"kind": "skid", "start_s": sk.at_s, "end_s": sk.at_s})
    pcm = pcm + _noise(len(pcm), side, rng, sr)
    if side.speed != 1.0:                                                  # faster = shorter, higher
        n2 = int(len(pcm) / side.speed)
        pcm = np.interp(np.arange(n2) * side.speed, np.arange(len(pcm)), pcm).astype(np.float32)
        for t in truth:
            t["start_s"] /= side.speed
            t["end_s"] /= side.speed
    truth = [t for t in truth if t["kind"] == "skid" or t["end_s"] > t["start_s"]]
    return np.clip(pcm, -1, 1).astype(np.float32), sorted(truth, key=lambda t: (t["start_s"], t["kind"] != "skid"))


def album_side(seeds, play_seed=0, gap_s=2.5, song_s=30.0, **kw):
    """Typical side: lead-in, songs separated by gaps, run-out."""
    segs = [LeadIn()]
    for i, s in enumerate(seeds):
        segs += ([Gap(gap_s)] if i else []) + [s if isinstance(s, Song) else Song(s, song_s)]
    return Side(segs + [RunOut()], play_seed=play_seed, **kw)
