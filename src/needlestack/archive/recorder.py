"""Record every side losslessly: raw PCM in, one FLAC + manifest per take out.

The identifier announces takes in a small state file (side.json: {"take", "state": building|closed, "status",
"started", "record_id", "side", "replay"}); the identifier hears audio later than the raw input (it listens to the
stream), so a take starts `pre_s` before its announcement (ring buffer) and ends `post_s` after it closes. Exact
start/end come later from the loudness envelope (levels.trim)."""
from __future__ import annotations

import collections
import json
import os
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
                 clock=time.time, log=None, validate=None):
        self.spool = Path(spool)
        self.spool.mkdir(parents=True, exist_ok=True)
        self.rate, self.channels = rate, channels
        self.bps = rate * channels * 2
        self.pre = collections.deque()
        self.pre_bytes, self.pre_max = 0, int(pre_s * self.bps)
        self.post_s, self.max_s = post_s, max_s
        self.writer, self.clock, self.log, self.validate = writer, clock, log or (lambda *a: print(*a, flush=True)), validate
        self.cur = None                                    # the take being recorded
        self.finished = set()                              # takes already written (don't restart on a stale file)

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
            c["w"].write(pcm)
            c["meter"].feed(pcm)
            c["bytes"] += len(pcm)
            c["replay"] = c["replay"] or bool(st.get("replay"))
            if take == c["take"] and st.get("state") == "closed" and c["closing_at"] is None:
                c["closing_at"] = now + self.post_s
                c["final"] = st
            if (c["closing_at"] is not None and now >= c["closing_at"]) or c["bytes"] >= self.max_s * self.bps:
                self._close(c, (c["final"] or {}).get("status", "unknown"))
        # the ring always runs, so a take that starts during the previous one's post-roll still gets its pre-roll
        self.pre.append(pcm)
        self.pre_bytes += len(pcm)
        while self.pre_bytes - len(self.pre[0]) >= self.pre_max:
            self.pre_bytes -= len(self.pre.popleft())

    def _open(self, take, st, now):
        part = self.spool / f"take-{take}.flac.part"
        c = {"take": take, "part": part, "w": self.writer(part, self.rate, self.channels), "meter": Meter(self.rate, self.channels),
             "bytes": 0, "start": now - self.pre_bytes / self.bps, "take_start": st.get("started"), "closing_at": None,
             "final": None, "replay": bool(st.get("replay"))}
        for b in self.pre:
            c["w"].write(b)
            c["meter"].feed(b)
            c["bytes"] += len(b)
        self.pre.clear()
        self.pre_bytes = 0
        self.cur = c
        self.log(f"archive: recording take {take}")

    def _close(self, c, status):
        self.cur = None
        self.finished.add(c["take"])
        c["w"].close()
        flac = self.spool / f"take-{c['take']}.flac"
        if status == "rejected" or c["replay"]:
            c["part"].unlink(missing_ok=True)
            self.log(f"archive: take {c['take']} discarded ({'replay' if c['replay'] else status})")
            return None
        os.replace(c["part"], flac)
        f = c["final"] or {}
        lv = c["meter"].summary()
        man = {"v": 1, "take": c["take"], "status": status, "record_id": f.get("record_id"), "side": f.get("side"),
               "replay": False,
               "audio": {"file": flac.name, "rate": self.rate, "bits": 16, "channels": self.channels,
                         "seconds": round(c["bytes"] / self.bps, 2), "bytes": flac.stat().st_size},
               "recorded": {"start": round(c["start"], 3), "end": round(self.clock(), 3), "take_start": c["take_start"]},
               "levels": lv, "envelope": c["meter"].envelope,
               "trim": trim(c["meter"].envelope, lv["floor_db"]), "quality": f.get("quality"),
               "marks": f.get("marks") or [], "overlap": None, "kept": None}
        if self.validate:
            self.validate(man)
        tmp = self.spool / f"take-{c['take']}.json.tmp"
        tmp.write_text(json.dumps(man))
        os.replace(tmp, self.spool / f"take-{c['take']}.json")     # the manifest last: its presence = finished
        self.log(f"archive: take {c['take']} {status}, {man['audio']['seconds']:.0f}s, peak {lv['peak_db']} dB"
                 + (f", {lv['clipped']} clipped samples" if lv["clipped"] else ""))
        return man


def read_state(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def run(device, state_file, spool, chunk_s=0.5, **kw):
    """arecord from `device` (e.g. the dsnoop tap) forever; the identifier's state from `state_file`.

    A reader thread only drains arecord into a queue, so a slow FLAC write, the meter or a loaded host never backs
    up the capture pipe (an ALSA overrun = lost samples); the queue absorbs the stall instead."""
    import queue
    import threading
    import needlestack.contracts as vc
    rec = Recorder(spool, validate=lambda m: vc.validate("archive", m), **kw)
    n = int(rec.bps * chunk_s)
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
        rec.feed(b, read_state(state_file))

def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="python -m needlestack.archive.recorder", description=__doc__.splitlines()[0])
    ap.add_argument("--device", default="turntable", help="ALSA capture device shared with the encoder (dsnoop)")
    ap.add_argument("--state", required=True, help="the identifier's side.json")
    ap.add_argument("--spool", required=True, help="where finished takes are written for upload")
    ap.add_argument("--pre", type=float, default=20)
    ap.add_argument("--post", type=float, default=10)
    ap.add_argument("--max", type=float, default=3600)
    a = ap.parse_args(argv)
    run(a.device, a.state, a.spool, pre_s=a.pre, post_s=a.post, max_s=a.max)


if __name__ == "__main__":
    main()
