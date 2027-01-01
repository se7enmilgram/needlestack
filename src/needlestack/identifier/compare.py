"""Staging identifier: how a staging identifier's plays compare with the real feed's (decision 68).

    python -m needlestack.identifier.compare --staging <data>/staging-events.jsonl --feed http://web-api:8080 [--since 2026-12-24]
    python -m needlestack.identifier.compare --staging staging.jsonl --feed real-events.jsonl --json

Plays are paired when their times overlap by at least half of the shorter one. For each pair: do the named tracks
agree (in order, a name repeated back to back counted once), the record (only where both name one), the status; and
how long after its track started each name came (the staging identifier's latency against the real one's). Unpaired plays are
listed: a play only one identifier heard is a segmentation difference. Rejected plays (too short to keep: needle
drops, run-out blips) are left out on both sides.

A play.labelled from any source names the play with that id (a feed mirrored from another system may label its
plays from a separate source). A play.ended without a status (such a mirror's) gets one: labelled once a label arrives,
rejected under RETAIN_MIN_S, else pending.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime

from .titles import key as title_key

PLAY_TYPES = ("play.started", "track.started", "track.identified", "play.ended", "play.labelled")
RETAIN_MIN_S = 30          # the identifier's retain_min_s: shorter plays are rejected


def _t(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def plays(events, since=None):
    """events -> {(source, play_id): play} with start/end times, tracks {index: {...}}, record, status."""
    out, by_id = {}, {}
    for e in events:
        if e.get("type") not in PLAY_TYPES or "play_id" not in (e.get("data") or {}):
            continue
        t = _t(e["ts"])
        if since is not None and e["type"] == "play.started" and t < since:
            continue
        d = e["data"]
        k = (e.get("source"), d["play_id"])
        if e["type"] == "play.labelled":
            k = by_id.get(d["play_id"], k)
        if e["type"] != "play.started" and k not in out:
            continue
        p = out.setdefault(k, {"source": k[0], "play_id": k[1], "start": t, "end": None, "tracks": {},
                               "record_id": None, "status": None, "quality": None, "duration": None,
                               "labelled": False})
        by_id[d["play_id"]] = k
        if e["type"] == "track.started":
            p["tracks"].setdefault(d["index"], {})["started"] = t
        elif e["type"] == "track.identified" and d.get("method") != "guess":
            tr = p["tracks"].setdefault(d["index"], {})
            tr.setdefault("title", d["track"]["title"])
            tr.setdefault("named", t)
            tr.setdefault("method", d.get("method"))
            if d["track"].get("record_id"):
                p["record_id"] = d["track"]["record_id"]
        elif e["type"] == "play.ended":
            p["end"], p["status"], p["quality"] = t, d.get("status"), d.get("quality")
            p["duration"] = d.get("duration_s")
        elif e["type"] == "play.labelled" and d.get("record_id"):
            p["record_id"], p["labelled"] = d["record_id"], True
    for p in out.values():
        if p["labelled"] and p["status"] in (None, "pending"):
            p["status"] = "labelled"
        elif p["status"] is None and p["duration"] is not None:
            p["status"] = "rejected" if p["duration"] < RETAIN_MIN_S else "pending"
        if p["end"] is None:
            p["end"] = max([p["start"]] + [x.get("named", x.get("started", p["start"])) for x in p["tracks"].values()])
    return out


def titles(p):
    out = []
    for _, x in sorted(p["tracks"].items()):
        k = title_key(x["title"]) if x.get("title") else None
        if k and (not out or out[-1] != k):
            out.append(k)
    return out


def latency(p):
    return [round(x["named"] - x["started"], 1) for _, x in sorted(p["tracks"].items())
            if x.get("named") and x.get("started")]


def pair(staging, real):
    pairs, used = [], set()
    for s in sorted(staging.values(), key=lambda p: p["start"]):
        best, best_ov = None, 0.0
        for k, r in real.items():
            if k in used:
                continue
            ov = min(s["end"], r["end"]) - max(s["start"], r["start"])
            short = max(1.0, min(s["end"] - s["start"], r["end"] - r["start"]))
            if ov / short >= 0.5 and ov > best_ov:
                best, best_ov = k, ov
        if best is not None:
            used.add(best)
        pairs.append((s, real[best] if best is not None else None))
    lone_real = [r for k, r in real.items() if k not in used]
    return pairs, lone_real


def compare(staging_events, real_events, since=None):
    sh = plays(staging_events, since)
    re_ = plays(real_events, since)
    rejected = {"staging": sum(p["status"] == "rejected" for p in sh.values()),
                "real": sum(p["status"] == "rejected" for p in re_.values())}
    sh = {k: p for k, p in sh.items() if p["status"] != "rejected"}
    re_ = {k: p for k, p in re_.items() if p["status"] != "rejected"}
    if sh:
        lo = min(p["start"] for p in sh.values()) - 600
        re_ = {k: p for k, p in re_.items() if p["end"] >= lo}
    pairs, lone_real = pair(sh, re_)
    rows = []
    for s, r in pairs:
        row = {"staging_play": s["play_id"], "start": datetime.fromtimestamp(s["start"]).isoformat(timespec="seconds"),
               "staging_titles": titles(s), "staging_record": s["record_id"], "staging_status": s["status"],
               "staging_latency": latency(s)}
        if r is not None:
            row.update(real_play=r["play_id"], real_titles=titles(r), real_record=r["record_id"], real_status=r["status"],
                       real_latency=latency(r), titles_agree=titles(s) == titles(r),
                       record_agrees=(s["record_id"] == r["record_id"] if s["record_id"] and r["record_id"] else None),
                       status_agrees=s["status"] == r["status"])
        rows.append(row)
    paired = [x for x in rows if "real_play" in x]
    summary = {"staging_plays": len(sh), "paired": len(paired),
               "titles_agree": sum(x["titles_agree"] for x in paired),
               "record_agrees": sum(x["record_agrees"] is True for x in paired),
               "records_compared": sum(x["record_agrees"] is not None for x in paired),
               "status_agrees": sum(x["status_agrees"] for x in paired),
               "staging_only": len(rows) - len(paired), "real_only": len(lone_real), "rejected": rejected}
    return {"summary": summary, "plays": rows,
            "real_only": [{"real_play": r["play_id"], "start": datetime.fromtimestamp(r["start"]).isoformat(timespec="seconds"),
                           "titles": titles(r)} for r in lone_real]}


def read_events(src):
    if src.startswith(("http://", "https://")):
        out, since = [], 0
        while True:
            with urllib.request.urlopen(f"{src.rstrip('/')}/events?since={since}&limit=1000", timeout=30) as r:
                page = json.load(r)
            evs = page.get("events") or []
            out += evs
            if len(evs) < 1000:
                return out
            since = evs[-1]["seq"]
    if not os.path.exists(src):
        return []  # a staging identifier that has not heard anything yet
    with open(src) as f:
        text = f.read()
    if text.lstrip().startswith("{") and "\n{" not in text.strip():
        return json.loads(text).get("events") or []
    return [json.loads(x) for x in text.splitlines() if x.strip()]


def main(argv=None, out=sys.stdout):
    ap = argparse.ArgumentParser(description="Compare a staging identifier's plays with the real feed's")
    ap.add_argument("--staging", required=True, help="staging-events.jsonl")
    ap.add_argument("--feed", required=True, help="web-api URL, or a file of events (JSONL or an events page)")
    ap.add_argument("--since", help="only plays starting after this date/time (ISO)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    since = datetime.fromisoformat(a.since).timestamp() if a.since else None
    res = compare(read_events(a.staging), read_events(a.feed), since)
    if a.json:
        json.dump(res, out, indent=1)
        out.write("\n")
        return 0
    s = res["summary"]
    out.write(f"{s['staging_plays']} staging plays, {s['paired']} paired: titles agree {s['titles_agree']}, "
              f"record {s['record_agrees']}/{s['records_compared']}, status {s['status_agrees']}; "
              f"staging only {s['staging_only']}, real only {s['real_only']} "
              f"(rejected left out: staging {s['rejected']['staging']}, real {s['rejected']['real']})\n")
    for x in res["plays"]:
        mark = "  " if x.get("titles_agree") and x.get("record_agrees") is not False else "!!"
        out.write(f"{mark} {x['start']} staging {x['staging_play']} {x['staging_status'] or '?'} "
                  f"[{', '.join(x['staging_titles'])}] lat {x['staging_latency']}\n")
        if "real_play" in x:
            out.write(f"   {'':19} real   {x['real_play']} {x['real_status'] or '?'} "
                      f"[{', '.join(x['real_titles'])}] lat {x['real_latency']}\n")
    for x in res["real_only"]:
        out.write(f"!! {x['start']} real only {x['real_play']} [{', '.join(x['titles'])}]\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
