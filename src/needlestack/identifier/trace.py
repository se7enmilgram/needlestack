"""Print traces (``[identifier] traces``, off by default; decision 72): what a play gave the identifier, kept for
training and tuning instead of its audio.

One gzipped JSON-lines file per play, ``<traces_dir>/<UTC start>-<play key>.jsonl.gz``:

- a header: ``{"kind": "needlestack.print-trace", "v": 1, "scope": "play", "engine": {...}, "rate", "win",
  "step_s", "started", "mode", "key", "pre_db": [...]}``, where ``pre_db`` is the level of each window in the two
  minutes before the play (the segmenter's noise floor and music level come from them). A trace built from a whole
  recording rather than a live play says ``"scope": "file"``: it starts at the recording's first sample and isn't
  split into plays;
- one line a window of the play, in order: ``{"t": <s since the play started>, "db": <level>, "p": [raw prints]}``
  (``p`` left out when the window gave none). Raw prints are the engine's own ``[t1, f1, t2, f2, t3, f3]`` on the
  play's clock, unhashed, so a lookup can still re-hash them over the speed grid;
- a recognizer's answers as they come: ``{"t": ..., "id": {...}}`` (a replay can't ask the recognizer again);
- a footer: ``{"end": {"t": <the music's end>, "closed": <the last window: the side-end wait later>,
  "record_id": ..., "side": ..., "play_id": ...}}``, the identifier's own view when the play ended. A trace that
  was cut short says ``"truncated": true`` in its footer (see ``scan``).

Levels and raw prints are everything segmentation and local lookups use, so a trace replays the schedule, the
lookups, naming, track starts and side ends. Not what the engine itself does (another engine or other engine
settings need the audio) and not locked-groove detection (it compares spectrograms). A trace is a few hundred KB a
side; it holds no audio.

**Writing never blocks the audio.** A writer thread owns the file; the loop only queues lines. Traces usually live
on a network share, which can stall (a hard NFS mount waits for the server): when the queue fills, the rest of that
play is dropped and the trace is closed as truncated once the share answers again. While open a trace is
``<name>.part``, flushed every ``FLUSH_S``, and renamed when it closes, so a trace a crash or a restart cut short is
simply a ``.part`` nobody is writing: ``scan`` finds those, keeps what is readable and closes them as truncated.
"""
from __future__ import annotations

import gzip
import json
import os
import queue
import threading
import time
import zlib
from pathlib import Path

KIND = "needlestack.print-trace"
VERSION = 1
PART = ".part"
FLUSH_S = 30.0
QUEUE_MAX = 1200          # windows: ten minutes of a stalled share before a play's trace gives up
STALE_S = 600.0           # a .part untouched this long is no one's (an open trace is flushed every FLUSH_S)

_open_lock = threading.Lock()
_open_paths: set[str] = set()      # .part files this process is writing: scan leaves them alone


def trace_name(started, key):
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(started)) + f"-{key}.jsonl.gz"


class TraceWriter:
    """One play's trace, written by its own thread. Nothing here raises into the caller or blocks it."""

    def __init__(self, path, header, log=print, flush_s=FLUSH_S, queue_max=QUEUE_MAX, clock=time.monotonic):
        self.path = Path(path)
        self.part = self.path.with_name(self.path.name + PART)
        self.log, self.flush_s, self.clock = log, flush_s, clock
        self.q = queue.Queue(maxsize=queue_max)
        self.dropped = False           # the queue filled: the rest of the play isn't in the trace
        self.failed = None             # why the file couldn't be written
        self.last_t = None
        self.done = threading.Event()
        with _open_lock:
            _open_paths.add(str(self.part))
        self._put({"kind": KIND, "v": VERSION, **header})
        threading.Thread(target=self._run, daemon=True, name=f"trace {self.path.name}").start()

    # -- the loop's side: queue, never wait --
    def _put(self, obj):
        if self.dropped or self.failed:
            return
        try:
            self.q.put_nowait(obj)
        except queue.Full:
            self.dropped = True
            self.log(f"identifier: print trace {self.path.name}: the share isn't keeping up, the rest of this play "
                     "is left out")

    def window(self, t, db, prints):
        self.last_t = t
        row = {"t": round(t, 2), "db": round(db, 1)}
        if prints:
            row["p"] = prints
        self._put(row)

    def note(self, t, kind, data):
        self._put({"t": round(t, 2), kind: data})

    def close(self, end):
        """Queue the footer; the thread finishes the file (even when the queue was full: it waits for room)."""
        end = dict(end)
        if self.dropped:
            end.update(truncated=True, why="dropped: the share didn't keep up", last_t=self.last_t)
        threading.Thread(target=lambda: self.q.put({"end": end}), daemon=True).start()

    def wait(self, timeout=None):
        """True when the trace is finished (renamed, or given up on)."""
        return self.done.wait(timeout)

    # -- the writer thread --
    def _run(self):
        f, last_flush = None, self.clock()
        try:
            self.part.parent.mkdir(parents=True, exist_ok=True)
            f = gzip.open(self.part, "wt", encoding="utf-8")
            while True:
                obj = self.q.get()
                f.write(json.dumps(obj, separators=(",", ":")) + "\n")
                if "end" in obj:
                    break
                if self.clock() - last_flush >= self.flush_s:
                    f.flush()
                    last_flush = self.clock()
            f.close()
            f = None
            os.replace(self.part, self.path)
        except (OSError, ValueError) as e:
            self.failed = str(e)
            self.log(f"identifier: print trace {self.path.name} stopped: {e} (a later scan closes what was written)")
            if f is not None:
                try:
                    f.close()
                except OSError:
                    pass
        finally:
            with _open_lock:
                _open_paths.discard(str(self.part))
            self.done.set()


def read(path):
    """-> (header, rows, end) of a trace (rows: windows and notes in order)."""
    header, rows, end = None, [], None
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            obj = json.loads(line)
            if header is None:
                if obj.get("kind") != KIND:
                    raise ValueError(f"{path}: not a print trace")
                header = obj
            elif "end" in obj:
                end = obj["end"]
            else:
                rows.append(obj)
    return header, rows, end


def _salvage(part):
    """The complete lines a cut-short gzip still yields (up to its last flush)."""
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    buf, lines = b"", []
    with open(part, "rb") as f:
        while True:
            chunk = f.read(1 << 16)
            if not chunk:
                break
            try:
                buf += d.decompress(chunk)
            except zlib.error:
                break
            *full, buf = buf.split(b"\n")
            lines += full
            if d.eof:
                break
    out = []
    for ln in lines:
        if ln.strip():
            try:
                out.append(json.loads(ln))
            except ValueError:
                break
    return out


def scan(directory, stale_s=STALE_S, now=time.time):
    """Close every trace a crash or restart cut short: a ``.part`` in ``directory`` that no writer here has open and
    that nothing touched for ``stale_s``. What is readable is kept and the trace gets a footer saying
    ``"truncated": true``; a ``.part`` with nothing readable is set aside as ``.unreadable``.
    -> {"repaired", "windows", "unreadable", "skipped" (still being written), "seconds"}"""
    t0 = time.monotonic()
    out = {"repaired": 0, "windows": 0, "unreadable": 0, "skipped": 0}
    d = Path(directory)
    if not d.is_dir():
        return dict(out, seconds=0.0)
    with _open_lock:
        mine = set(_open_paths)
    for part in sorted(d.glob("*" + PART)):
        if str(part) in mine or now() - part.stat().st_mtime < stale_s:
            out["skipped"] += 1
            continue
        rows = _salvage(part)
        final = part.with_name(part.name[: -len(PART)])
        if not rows or rows[0].get("kind") != KIND:
            os.replace(part, part.with_name(part.name + ".unreadable"))
            out["unreadable"] += 1
            continue
        body = [r for r in rows[1:] if "end" not in r]
        wins = [r for r in body if "db" in r]
        last = wins[-1]["t"] if wins else 0.0
        tmp = final.with_name(final.name + ".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            for r in [rows[0]] + body + [{"end": {"t": last, "closed": last, "truncated": True,
                                                   "why": "cut short (a crash or restart): repaired by a scan"}}]:
                f.write(json.dumps(r, separators=(",", ":")) + "\n")
        os.replace(tmp, final)
        os.remove(part)
        out["repaired"] += 1
        out["windows"] += len(wins)
    return dict(out, seconds=round(time.monotonic() - t0, 2))
