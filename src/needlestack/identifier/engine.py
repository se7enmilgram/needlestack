"""Print extraction for the live loop: 16 kHz mono PCM in, raw prints out (docs/identifier.md, "Interfaces").

An engine turns audio into *raw* prints, three event points [t1, f1, t2, f2, t3, f3] with t in engine time steps on
the play's clock, the shape the fingerprint store takes (prints.md, "Prints and engines"). The store hashes them,
so a lookup can re-hash a clip over a speed grid.

``OlafEngine`` loads Olaf (AGPL-3.0, like Needlestack) through cffi from ``olaf_dir``, a directory built from a
pinned Olaf commit by ``needlestack.identifier.olaf_build`` (setup offers it): it must hold ``libolaf`` and the ``olaf_cffi`` module (put on ``sys.path``), and a
``COMMIT`` file naming the Olaf commit (the engine version). ``needlestack.testkit.fingerprint.ToyRawEngine``
is a stand-in for tests. One engine object per play: its clock starts at the play's first sample (``offset_steps``
moves it on, for a play resumed after a restart).
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Protocol

RATE = 16000
EPS_PER_FP = 2                 # 2 event points per print: Olaf's recommendation for noisy input (vinyl)


class Engine(Protocol):
    name: str
    version: str
    rate: int
    step_s: float

    def feed(self, pcm: bytes) -> list[list[int]]:
        """s16le mono PCM at `rate`, any length -> the new raw prints, time-ordered."""

    def close(self) -> None: ...


_OLAF = {}


def _olaf(olaf_dir):
    d = str(Path(olaf_dir).expanduser())
    if d not in _OLAF:
        if d not in sys.path:
            sys.path.insert(0, d)
        from olaf_cffi import ffi, lib          # noqa: PLC0415  (built outside Needlestack)
        _OLAF[d] = (ffi, lib)
    return _OLAF[d]


def olaf_version(olaf_dir, eps_per_fp=EPS_PER_FP):
    """'<commit>-eps<N>': what the store records as the engine version (a store indexes one engine)."""
    try:
        commit = (Path(olaf_dir).expanduser() / "COMMIT").read_text().strip()[:7]
    except OSError:
        commit = "unknown"
    return f"{commit}-eps{eps_per_fp}"


class OlafEngine:
    name = "olaf"

    def __init__(self, olaf_dir, offset_steps=0, eps_per_fp=EPS_PER_FP):
        import numpy as np                       # the archive / test extras bring numpy; Olaf needs it here
        self.np = np
        self.ffi, self.lib = _olaf(olaf_dir)
        c = self.c = self.lib.olaf_config_default()
        c.numberOfEPsPerFP = eps_per_fp
        self.fft = self.lib.olaf_fft_new(c)
        self.ep = self.lib.olaf_ep_extractor_new(c)
        self.fp = self.lib.olaf_fp_extractor_new(c)
        if self.ffi.NULL in (self.fft, self.ep, self.fp):
            raise RuntimeError("olaf init failed")
        self.B, self.S, self.rate = c.audioBlockSize, c.audioStepSize, c.audioSampleRate
        self.step_s = self.S / self.rate
        self.version = olaf_version(olaf_dir, eps_per_fp)
        self.buf = np.zeros(0, np.float32)
        self.idx = 0
        self.off = int(offset_steps)

    def feed(self, pcm):
        np, ffi, lib = self.np, self.ffi, self.lib
        y = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768
        self.buf = np.concatenate([self.buf, y])
        out, o = [], self.off
        while len(self.buf) >= self.B:
            blk = self.buf[:self.B].copy()                       # the FFT works in place
            p = ffi.cast("float *", blk.ctypes.data)
            lib.olaf_fft_forward(self.fft, p)
            eps = lib.olaf_ep_extractor_extract(self.ep, p, self.idx)
            if eps.eventPointIndex > self.c.eventPointThreshold:
                fps = lib.olaf_fp_extractor_extract(self.fp, eps, self.idx)
                for i in range(fps.fingerprintIndex):
                    f = fps.fingerprints[i]
                    out.append([f.timeIndex1 + o, f.frequencyBin1, f.timeIndex2 + o, f.frequencyBin2,
                                f.timeIndex3 + o, f.frequencyBin3])
                fps.fingerprintIndex = 0
            self.idx += 1
            self.buf = self.buf[self.S:]
        return out

    def close(self):
        for fn, obj in (("olaf_fp_extractor_destroy", self.fp), ("olaf_ep_extractor_destroy", self.ep),
                        ("olaf_fft_destroy", self.fft)):
            if obj is not None and hasattr(self.lib, fn):
                getattr(self.lib, fn)(obj)
        self.fp = self.ep = self.fft = None


def factory(cfg):
    """[identifier] -> (make(offset_steps) -> Engine, {"name", "version"}) for the configured engine."""
    ic = cfg["identifier"]
    if ic["engine"] != "olaf":
        raise ValueError(f"unknown print engine {ic['engine']!r}")
    d = ic["olaf_dir"]
    if not d:
        raise ValueError("[identifier] olaf_dir is empty: `needlestack setup identifier` builds Olaf and sets it")
    return (lambda offset_steps=0: OlafEngine(d, offset_steps)), {"name": "olaf", "version": olaf_version(d)}
