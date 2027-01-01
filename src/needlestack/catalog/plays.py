"""plays.json: per-record play statistics, a pure function of the event log and the catalog."""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo


def _norm(s):
    return " ".join((s or "").casefold().split())


def _track_index(a, n, title):
    for i, at in enumerate(a["tracks"]):
        if (n and at["n"] == n) or _norm(at["title"]) == _norm(title):
            return i
    return None


def plays_from_events(events, catalog, tz="UTC", generated=None):
    """A track is heard on a record when the identifier named the record with it, or when it was identified (by
    title) in a play later labelled as that record."""
    zone = ZoneInfo(tz)
    albums = {a["id"]: a for a in catalog["albums"]}
    started, label, rejected = {}, {}, set()
    heard, titles = {}, {}
    for ev in events:
        t, d = ev["type"], ev["data"]
        if t == "play.started":
            started[d["play_id"]] = ev["ts"]
        elif t == "play.labelled":
            label[d["play_id"]] = d["record_id"]
        elif t == "play.rejected":
            rejected.add(d["play_id"])
        elif t == "play.restored":
            rejected.discard(d["play_id"])
        elif t == "record.detached":
            for pid in [p for p, r in label.items() if r == d["record_id"]]:
                del label[pid]
        elif t == "track.identified":
            tr = d["track"]
            a = albums.get(tr.get("record_id"))
            if not a:
                titles.setdefault(d.get("play_id"), []).append((tr.get("n"), tr.get("title")))
                continue
            i = _track_index(a, tr.get("n"), tr["title"])
            if i is not None:
                heard.setdefault(a["id"], set()).add(i)
    out = {}
    for pid, rid in label.items():
        if rid not in albums or pid in rejected:
            continue
        for n, title in titles.get(pid, []):
            i = _track_index(albums[rid], n, title)
            if i is not None:
                heard.setdefault(rid, set()).add(i)
        r = out.setdefault(rid, {"last_played": None, "heard": set(), "ntracks": len(albums[rid]["tracks"]), "plays": 0})
        r["plays"] += 1
        if pid in started:
            day = datetime.fromisoformat(started[pid].replace("Z", "+00:00")).astimezone(zone).date().isoformat()
            r["last_played"] = max(filter(None, [r["last_played"], day]))
    for rid, idx in heard.items():
        out.setdefault(rid, {"last_played": None, "heard": set(), "ntracks": len(albums[rid]["tracks"]), "plays": 0})["heard"] |= idx
    gen = generated or datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    return {"version": 1, "generated": gen,
            "records": {k: {**v, "heard": sorted(v["heard"])} for k, v in sorted(out.items())}}
