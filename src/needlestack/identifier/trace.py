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
  "record_id": ..., "side": ..., "play_id": ...}}``, the identifier's own view when the play ended.

Levels and raw prints are everything segmentation and local lookups use, so a trace replays the schedule, the
lookups, naming, track starts and side ends. Not what the engine itself does (another engine or other engine
settings need the audio) and not locked-groove detection (it compares spectrograms). A trace is a few hundred KB a
side; it holds no audio.
"""
from __future__ import annotations

import gzip
import json
import time
from pathlib import Path

KIND = "needlestack.print-trace"
VERSION = 1


def trace_name(started, key):
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(started)) + f"-{key}.jsonl.gz"


class TraceWriter:
    """Writes one play's trace; never raises into the audio path (a failure closes the trace and says why)."""

    def __init__(self, path, header, log=print):
        self.path, self.log = Path(path), log
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.f = gzip.open(self.path, "wt", encoding="utf-8")
        self._write({"kind": KIND, "v": VERSION, **header})

    def _write(self, obj):
        if self.f is None:
            return
        try:
            self.f.write(json.dumps(obj, separators=(",", ":")) + "\n")
        except (OSError, ValueError) as e:
            self.log(f"identifier: print trace {self.path.name} stopped: {e}")
            self._close()

    def window(self, t, db, prints):
        row = {"t": round(t, 2), "db": round(db, 1)}
        if prints:
            row["p"] = prints
        self._write(row)

    def note(self, t, kind, data):
        self._write({"t": round(t, 2), kind: data})

    def close(self, end):
        self._write({"end": end})
        self._close()

    def _close(self):
        f, self.f = self.f, None
        if f is not None:
            try:
                f.close()
            except OSError:
                pass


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
