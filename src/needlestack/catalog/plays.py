"""plays.json: per-record play statistics, a pure function of the event log and the catalog (and, after a migration,
the play history brought over from the old catalog: a plays.json document as of a time, decision 54)."""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo


def _norm(s):
    return " ".join((s or "").casefold().split())


def _epoch(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def _track_index(a, n, title):
    for i, at in enumerate(a["tracks"]):
        if (n and at["n"] == n) or _norm(at["title"]) == _norm(title):
            return i
    return None


def plays_from_events(events, catalog, tz="UTC", generated=None, history=None):
    """history: {"as_of": date-time, "plays": plays.json document} - the old catalog's statistics up to as_of. Plays
    that started before as_of are in it already, so the events only add the plays after it.

    A track is heard on a record when the identifier named the record with it, or when it was identified (by
    title) in a play later labelled as that record."""
    zone = ZoneInfo(tz)
    albums = {a["id"]: a for a in catalog["albums"]}
    started, label, rejected = {}, {}, set()
    heard, titles = {}, {}
    as_of = _epoch(history["as_of"]) if history else None
    old = set()
    for ev in events:
        t, d = ev["type"], ev["data"]
        if t == "play.started":
            started[d["play_id"]] = ev["ts"]
            if as_of is not None and _epoch(ev["ts"]) < as_of:
                old.add(d["play_id"])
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
            if d.get("play_id") in old:
                continue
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
        if rid not in albums or pid in rejected or pid in old:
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
    for rid, h in ((history or {}).get("plays") or {}).get("records", {}).items():
        if rid not in albums:
            continue
        r = out.setdefault(rid, {"last_played": None, "heard": set(), "ntracks": len(albums[rid]["tracks"]), "plays": 0})
        r["plays"] += h.get("plays") or 0
        r["last_played"] = max(filter(None, [r["last_played"], h.get("last_played")]), default=None)
        if h.get("ntracks") == r["ntracks"]:          # same tracklist as then: its heard tracks still line up
            r["heard"] |= {i for i in h.get("heard", []) if 0 <= i < r["ntracks"]}
    gen = generated or datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    return {"version": 1, "generated": gen,
            "records": {k: {**v, "heard": sorted(v["heard"])} for k, v in sorted(out.items())}}
