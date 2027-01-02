"""Record every side losslessly: raw PCM in, one FLAC + manifest per take out.

The identifier announces takes in a small state file (side.json: {"take", "state": building|closed, "status",
"started", "record_id", "side", "replay"}); the identifier hears audio later than the raw input (it listens to the
stream), so a take starts `pre_s` before its announcement (ring buffer) and ends `post_s` after it closes. Exact
start/end come later from the loudness envelope (levels.trim).

A recorder that stops mid-take (a restart, a crash) leaves its file as a ``.part``. At start, each one left in the
spool is finished under a chunk name (``take-T.cNNN.flac``: in chunk mode the number it had, otherwise a numbered
partial ``c9NN``, whichever is free) rather than overwritten (with all of c900..c999 taken it is kept as
``take-T.kept-….flac``, which nothing deletes: a person decides), and in chunk mode the take's next chunks number on after it. No manifest
ever claims it, so the mover ships it and the keeper moves it to the trash as an orphan chunk after ORPHAN_S: the
audio from before the restart is kept there, not lost."""
from __future__ import annotations

import collections
import json
import os
import re
import subprocess
import time
from pathlib import Path

from .levels import Meter, trim


def ffmpeg_writer(path, rate, channels):
    p = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "s16le", "-ar", str(rate),
                          "-ac", str(channels), "-i", "-", "-c:a", "flac", "-compression_level", "5", "-f", "flac",
                          str(path)], stdin=subprocess.PIPE)

    class W:
        def write(self, b):
            p.stdin.write(b)

        def close(self):
            p.stdin.close()
            p.wait(60)
            if p.returncode:
                raise OSError(f"ffmpeg exited {p.returncode}")
    return W()


class Recorder:
    def __init__(self, spool, rate=44100, channels=2, pre_s=20, post_s=10, max_s=3600, writer=ffmpeg_writer,
                 clock=time.time, log=None, validate=None, chunk_s=0):
        self.spool = Path(spool)
        self.spool.mkdir(parents=True, exist_ok=True)
        self.rate, self.channels = rate, channels
        self.bps = rate * channels * 2
        self.pre = collections.deque()
        self.pre_bytes, self.pre_max = 0, int(pre_s * self.bps)
        self.post_s, self.max_s = post_s, max_s
        self.chunk_bytes = int(chunk_s * self.bps) if chunk_s else 0   # 0 = one FLAC per take; else close a chunk this often
        self.writer, self.clock, self.log, self.validate = writer, clock, log or (lambda *a: print(*a, flush=True)), validate
        self.cur = None                                    # the take being recorded
        self.last = None                                   # {"take", "what", "at"}: the last take closed (status)
        self.device = None                                 # the input's name, for status
        self.finished = set()                              # takes already written (don't restart on a stale file)
        self.resume_at = {}                                # take -> the chunk number its next chunk takes (after a restart)
        self._recover()

    def _recover(self):
        """A .part in the spool at start is from a recorder that stopped mid-take: finish it under a chunk name (see
        the module doc) so this run never overwrites it."""
        for f in sorted(self.spool.glob("take-*.flac.part")):
            m = re.fullmatch(r"take-(.+?)(?:\.c(\d{3}))?\.flac\.part", f.name)
            if not m:
                continue
            take = m.group(1)
            free = lambda k: not (self.spool / self._name(take, k)).exists()   # noqa: E731
            if m.group(2) and free(int(m.group(2))):
                n = int(m.group(2))
            else:                                          # a numbered partial: any free c900..c999, never a taken one
                start = int(self.clock()) % 100
                n = next((900 + (start + i) % 100 for i in range(100) if free(900 + (start + i) % 100)), None)
            if n is None:
                keep = self.spool / f"take-{take}.kept-{int(self.clock())}-{f.stat().st_ino}.flac"
                os.replace(f, keep)
                self.log(f"archive: take {take}: a recording was cut short, and c900..c999 are all taken: kept as "
                         f"{keep.name} (the mover ships it; nothing deletes it: a person decides)")
                continue
            used = [int(x.group(1)) for x in (re.fullmatch(rf"take-{re.escape(take)}\.c(\d{{3}})\.flac(?:\.part)?", g.name)
                                             for g in self.spool.glob(f"take-{take}.c*.flac*")) if x]
            os.replace(f, self.spool / self._name(take, n))
            if self.chunk_bytes and n < 900:
                self.resume_at[take] = max([n, *used]) + 1
            self.log(f"archive: take {take}: a recording was cut short (a restart?); its audio so far is kept as "
                     f"{self._name(take, n)} (an orphan chunk: it goes to the archive's trash after a while)")

    @staticmethod
    def _name(take, n):
        return f"take-{take}.c{n:03d}.flac"

    # ---------- the loop ----------
    def feed(self, pcm, state):
        """One chunk of raw input plus the identifier's current side state (or None)."""
        now = self.clock()
        st = state or {}
        take = str(st["take"]) if st.get("take") is not None else None
        if self.cur and take and take != self.cur["take"]:   # a new take began during this one's post-roll (quick flip)
            self._close(self.cur, (self.cur["final"] or {}).get("status", "unknown"))
        if self.cur is None and take and st.get("state") == "building" and take not in self.finished:
            self._open(take, st, now)
        if self.cur is not None:
            c = self.cur
            self._write(c, pcm)
            c["meter"].feed(pcm)
            c["replay"] = c["replay"] or bool(st.get("replay"))
            if take == c["take"] and st.get("state") == "closed" and c["closing_at"] is None:
                c["closing_at"] = now + self.post_s
                c["final"] = st
            if (c["closing_at"] is not None and now >= c["closing_at"]) or c["bytes"] >= self.max_s * self.bps:
                self._close(c, (c["final"] or {}).get("status", "unknown"))
        # the ring always runs, so a take that starts during the previous one's post-roll still gets its pre-roll
        self.pre.append(pcm)
        self.pre_bytes += len(pcm)
        while self.pre and self.pre_bytes - len(self.pre[0]) >= self.pre_max:
            self.pre_bytes -= len(self.pre.popleft())

    def _start_file(self, c):
        """Open the take's FLAC (or its next chunk) as a .part: the mover never touches a .part."""
        if self.chunk_bytes:
            n = int(c["chunks"][-1][-8:-5]) + 1 if c["chunks"] else self.resume_at.get(c["take"], 1)
            while (self.spool / self._name(c["take"], n)).exists() and n < 899:
                n += 1                                 # a chunk of this take from before a restart: never over it
            c["chunks"].append(self._name(c["take"], n))
            c["part"] = self.spool / (c["chunks"][-1] + ".part")
        else:
            c["part"] = self.spool / f"take-{c['take']}.flac.part"
        c["w"], c["in_chunk"] = self.writer(c["part"], self.rate, self.channels), 0

    def _end_file(self, c, keep=True):
        c["w"].close()
        if not keep:
            c["part"].unlink(missing_ok=True)
        elif self.chunk_bytes:
            os.replace(c["part"], self.spool / c["chunks"][-1])           # finished: the mover may ship it now

    def _write(self, c, pcm):
        if self.chunk_bytes and c["in_chunk"] + len(pcm) > self.chunk_bytes and c["in_chunk"]:
            self._end_file(c)
            self._start_file(c)
        c["w"].write(pcm)
        c["bytes"] += len(pcm)
        c["in_chunk"] += len(pcm)

    def _open(self, take, st, now):
        c = {"take": take, "chunks": [], "meter": Meter(self.rate, self.channels),
             "bytes": 0, "start": now - self.pre_bytes / self.bps, "take_start": st.get("started"), "closing_at": None,
             "final": None, "replay": bool(st.get("replay"))}
        self._start_file(c)
        for b in self.pre:
            self._write(c, b)
            c["meter"].feed(b)
        self.pre.clear()
        self.pre_bytes = 0
        self.cur = c
        self.log(f"archive: recording take {take}")

    def _close(self, c, status):
        self.cur = None
        self.finished.add(c["take"])
        flac = self.spool / f"take-{c['take']}.flac"
        if status == "rejected" or c["replay"]:
            self._end_file(c, keep=False)
            for ch in c["chunks"]:                     # chunks already shipped have no manifest: the keeper sweeps them
                (self.spool / ch).unlink(missing_ok=True)
            self.log(f"archive: take {c['take']} discarded ({'replay' if c['replay'] else status})")
            self.last = {"take": c["take"], "what": f"discarded ({'replay' if c['replay'] else status})", "at": self.clock()}
            return None
        self._end_file(c)
        if not self.chunk_bytes:
            os.replace(c["part"], flac)
        f = c["final"] or {}
        lv = c["meter"].summary()
        man = {"v": 1, "take": c["take"], "status": status, "record_id": f.get("record_id"), "side": f.get("side"),
               "replay": False,
               "audio": {"file": flac.name, "rate": self.rate, "bits": 16, "channels": self.channels,
                         "seconds": round(c["bytes"] / self.bps, 2),
                         **({"chunks": c["chunks"]} if self.chunk_bytes else {"bytes": flac.stat().st_size})},
               "recorded": {"start": round(c["start"], 3), "end": round(self.clock(), 3), "take_start": c["take_start"]},
               "levels": lv, "envelope": c["meter"].envelope,
               "trim": trim(c["meter"].envelope, lv["floor_db"]), "quality": f.get("quality"),
               "marks": f.get("marks") or [], "overlap": None, "kept": None}
        if self.validate:
            self.validate(man)
        tmp = self.spool / f"take-{c['take']}.json.tmp"
        tmp.write_text(json.dumps(man))
        os.replace(tmp, self.spool / f"take-{c['take']}.json")     # the manifest last: its presence = finished
        self.last = {"take": c["take"], "at": self.clock(),
                     "what": f"{status}, {man['audio']['seconds'] / 60:.0f} min, peak {lv['peak_db']} dB"
                             + (f", {lv['clipped']} clipped samples" if lv["clipped"] else "")}
        self.log(f"archive: take {c['take']} {status}, {man['audio']['seconds']:.0f}s, peak {lv['peak_db']} dB"
                 + (f", {lv['clipped']} clipped samples" if lv["clipped"] else ""))
        return man


def read_state(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def run(device, state_file, spool, read_s=0.5, **kw):
    """arecord from `device` (e.g. the dsnoop tap) forever; the identifier's state from `state_file`.

    A reader thread only drains arecord into a queue, so a slow FLAC write, the meter or a loaded host never backs
    up the capture pipe (an ALSA overrun = lost samples); the queue absorbs the stall instead."""
    import needlestack.contracts as vc
    rec = Recorder(spool, validate=lambda m: vc.validate("archive", m), **kw)
    capture(rec, device, lambda: read_state(state_file), read_s)


def capture(rec, device, state, read_s=0.5):
    """Feed `rec` from arecord on `device` until the input fails (OSError); state() -> the side state or None.
    The CLI's loop and the recorder component's (decision 105)."""
    import queue
    import threading
    n = int(rec.bps * read_s)        # how much audio per feed(): the side state is read this often
    p = subprocess.Popen(["arecord", "-q", "-D", device, "-f", "S16_LE", "-r", str(rec.rate), "-c", str(rec.channels),
                          "-t", "raw", "--buffer-time=2000000"], stdout=subprocess.PIPE)
    q = queue.Queue()

    def drain():
        while True:
            b = p.stdout.read(n)
            q.put(b)
            if not b:
                return
    threading.Thread(target=drain, daemon=True, name="capture").start()
    while True:
        b = q.get()
        if not b:
            raise OSError(f"arecord on {device} stopped ({p.wait()})")
        rec.feed(b, state())

def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="python -m needlestack.archive.recorder", description=__doc__.splitlines()[0])
    ap.add_argument("--device", default="turntable", help="ALSA capture device shared with the encoder (dsnoop)")
    ap.add_argument("--state", required=True, help="the identifier's side.json")
    ap.add_argument("--spool", required=True, help="where finished takes are written for upload")
    ap.add_argument("--pre", type=float, default=20)
    ap.add_argument("--post", type=float, default=10)
    ap.add_argument("--max", type=float, default=3600)
    ap.add_argument("--chunk", type=float, default=0,
                    help="close a FLAC chunk every N seconds (e.g. 300), so a RAM spool holds little; the keeper joins them")
    a = ap.parse_args(argv)
    run(a.device, a.state, a.spool, pre_s=a.pre, post_s=a.post, max_s=a.max, chunk_s=a.chunk)


if __name__ == "__main__":
    main()
