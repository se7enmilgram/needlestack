"""The set planner (console-local, private): which requests the host means to play, in what order, and which tracks of
one side of each. Never sent anywhere: no API operation reads or writes it, and the public page never sees it.

An entry lives while its request does: queued, or on deck after "I'll put these on". It drops off when the request
leaves both (recognised = played, declined, or dropped) or its record leaves the catalog."""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from pathlib import Path

EST_S = 180.0                                               # an untimed track counts 3:00 until a play measures it


def side_of(n):
    """The side a track number is on, as side_times labels it: "A1"/"A" -> A, "AA 1" -> AA, "1-3" -> disc 1, else total."""
    n = str(n or "")
    m = re.match(r"^([A-Z]{1,3})\s*\d*$", n)
    d = re.match(r"^(\d+)-\d+$", n)
    return m.group(1) if m else f"disc {d.group(1)}" if d else "total"


def sides(tracks):
    """{side: [tracks in record order]}, sides in record order."""
    out = {}
    for t in tracks or []:
        out.setdefault(side_of(t.get("n")), []).append(t)
    return out


def span(tracks, side, frm, to):
    """The tracks From..To on one side (by track number), or None if the range isn't on that side or runs backwards."""
    ts = sides(tracks).get(side) or []
    ns = [str(t.get("n") or "") for t in ts]
    if frm not in ns or to not in ns or ns.index(frm) > ns.index(to):
        return None
    return ts[ns.index(frm):ns.index(to) + 1]


def plan_items(items, tracks_by_record, start, changeover_s=60):
    """Pure timing: each planned item's tracks with presumptive clock times, item totals, and the whole plan.
    items = [{request_id, record_id, side, from, to, artist, title}] in play order; tracks_by_record = {record_id:
    tracks}. Untimed tracks count EST_S and are flagged est. A changeover separates items (none before the first)."""
    out, t, total, n_tr, n_est = [], float(start), 0.0, 0, 0
    for i, it in enumerate(items):
        ts = span(tracks_by_record.get(it["record_id"]), it["side"], it["from"], it["to"])
        if ts is None:
            continue
        if out:
            t += changeover_s
            total += changeover_s
        rows, sec, est = [], 0.0, 0
        for x in ts:
            ln = float(x["len"]) if x.get("len") else None
            rows.append({"n": x.get("n"), "title": x.get("title") or "", "at": t, "len": ln or EST_S, "est": ln is None})
            t += ln or EST_S
            sec += ln or EST_S
            est += ln is None
        out.append({**it, "rows": rows, "total": sec, "est": est, "start": rows[0]["at"], "end": t})
        total += sec
        n_tr += len(rows)
        n_est += est
    return {"items": out, "total": total, "start": float(start), "end": t, "tracks": n_tr, "est": n_est}


class PlanStore:
    """The plan as an ordered list in a small JSON file, written atomically. Thread-safe (the console is threaded)."""

    def __init__(self, path):
        self.path = Path(path) if path else None
        self.lock = threading.Lock()
        self._items = []
        if self.path and self.path.exists():
            try:
                self._items = list(json.loads(self.path.read_text()).get("items") or [])
            except (OSError, ValueError):
                self._items = []

    def items(self):
        with self.lock:
            return [dict(x) for x in self._items]

    def _save(self):
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".plan-")
        with os.fdopen(fd, "w") as f:
            json.dump({"v": 1, "items": self._items}, f, indent=1)
        os.replace(tmp, self.path)

    def put(self, item):
        """Add an item at the end, or change an existing one's range in place (Edit keeps its position)."""
        with self.lock:
            for i, x in enumerate(self._items):
                if x["request_id"] == item["request_id"]:
                    self._items[i] = dict(item)
                    break
            else:
                self._items.append(dict(item))
            self._save()

    def move(self, rid, delta):
        with self.lock:
            ids = [x["request_id"] for x in self._items]
            if rid not in ids:
                return False
            i = ids.index(rid)
            j = max(0, min(len(ids) - 1, i + delta))
            self._items.insert(j, self._items.pop(i))
            self._save()
            return True

    def reorder(self, ids):
        """Put the plan in this order (a drag). Ids not in the plan are ignored; entries not named keep their order
        after the named ones (one added meanwhile isn't lost)."""
        with self.lock:
            by = {x["request_id"]: x for x in self._items}
            named = [by[i] for i in dict.fromkeys(ids) if i in by]
            rest = [x for x in self._items if x not in named]
            new = named + rest
            if new != self._items:
                self._items = new
                self._save()
            return bool(named)

    def remove(self, rid):
        with self.lock:
            n = len(self._items)
            self._items = [x for x in self._items if x["request_id"] != rid]
            if len(self._items) != n:
                self._save()
            return len(self._items) != n

    def clear(self):
        with self.lock:
            self._items = []
            self._save()

    def prune(self, keep):
        """Drop every entry whose request id isn't in keep (the open requests + on deck). Returns the dropped ids."""
        with self.lock:
            gone = [x["request_id"] for x in self._items if x["request_id"] not in keep]
            if gone:
                self._items = [x for x in self._items if x["request_id"] in keep]
                self._save()
            return gone
