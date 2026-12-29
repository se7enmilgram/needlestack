"""Replay the attribution rules over the archive's takes (decision 89): what would they change?

    python -m needlestack.identifier.replay --archive ROOT --catalog URL|FILE [--json]

Reads every take manifest (masters/*/*/take-*.json, incoming/take-*.json): its songs (marks: title, artist, start)
and its length. For each take it replays the songs through the matcher (every song as a recognizer's answer; the
live loop's local matches name the same titles) and lists the cuts rules 1-2 would make, and whether the record
prints would attribute the play to (rule 3) changes. Read-only: it changes nothing.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

from .matcher import SideMatcher
from .records import START_TOL_S, explains


def load_catalog(src):
    if str(src).startswith(("http://", "https://")):
        with urllib.request.urlopen(src, timeout=30) as r:
            return json.load(r)["albums"]
    return json.loads(Path(src).read_text())["albums"]


def manifests(root):
    root = Path(root)
    for p in sorted(root.glob("masters/*/*/take-*.json")) + sorted(root.glob("incoming/take-*.json")):
        try:
            yield ("unfiled" if p.parent.name == "incoming" else "filed"), json.loads(p.read_text())
        except (OSError, ValueError):
            continue


def cuts(albums, marks):
    """The cuts the live loop would make on a play with these marks: [{"t", "rule", "why", "record_id"}], and the
    record at its end. "record_changed" is the older rule (already live); late_start / left_record are new."""
    m = SideMatcher(albums, recognizers=["replay"])
    out, floor = [], 0.0
    for mk in sorted((x for x in marks if x.get("title")), key=lambda x: x["t"]):
        before = m.record
        st = m.heard("replay", mk["title"], mk.get("artist") or "", at=mk["t"])
        if before and st["record_id"] and st["record_id"] != str(before["id"]):
            out.append({"t": mk["t"], "rule": "record_changed", "why": st["why"], "record_id": str(before["id"])})
            floor = mk["t"]
        elif st.get("split"):
            sp = st["split"]
            t = sp["at"] if sp["at"] is not None else mk["t"]
            if sp["rule"] == "late_start" and t <= floor + START_TOL_S:
                continue
            out.append({"t": t, "rule": sp["rule"], "why": sp["why"], "record_id": sp.get("record_id")})
            floor = t
    return out, m.record


def replay(albums, root):
    names = {str(a["id"]): f"{a.get('artist')} - {a.get('title')}" for a in albums}
    rows = []
    for where, m in manifests(root):
        marks = [x for x in m.get("marks") or [] if x.get("title")]
        if not marks:
            continue
        secs = (m.get("audio") or {}).get("seconds")
        cs, _ = cuts(albums, marks)
        new = [c for c in cs if c["rule"] != "record_changed"]
        old_rec, _ = explains(albums, marks, secs, strict=False)
        new_rec, why = explains(albums, marks, secs, strict=True)
        r3 = (old_rec is not None) != (new_rec is not None) or (old_rec and new_rec and old_rec["id"] != new_rec["id"])
        if not new and not r3:
            continue
        rows.append({"take": str(m.get("take")), "where": where, "status": m.get("status"),
                     "record": names.get(str(m.get("record_id")), m.get("record_id")), "side": m.get("side"),
                     "seconds": secs, "songs": len({x["title"] for x in marks}),
                     "cuts": new, "attributed_before": names.get(str(old_rec["id"])) if old_rec else None,
                     "attributed_now": names.get(str(new_rec["id"])) if new_rec else None,
                     "attribution_why": why if r3 else None})
    return rows


def _mmss(s):
    return "?" if s is None else f"{int(s) // 60}:{int(s) % 60:02d}"


def report(rows, out=sys.stdout):
    for r in rows:
        print(f"take {r['take']} ({r['where']}, {r['status']}, {_mmss(r['seconds'])}, {r['songs']} songs) "
              f"filed as {r['record'] or 'nothing'}{' side ' + r['side'] if r['side'] else ''}", file=out)
        for c in r["cuts"]:
            print(f"  cut at {_mmss(c['t'])} [{c['rule']}]: {c['why']}", file=out)
        if r["attribution_why"]:
            print(f"  attribution: {r['attributed_before'] or 'none'} -> {r['attributed_now'] or 'none'} "
                  f"({r['attribution_why']})", file=out)
    n_cut = sum(1 for r in rows if r["cuts"])
    n_att = sum(1 for r in rows if r["attribution_why"])
    print(f"{len(rows)} take(s) change: {n_cut} would be cut, {n_att} attributed differently", file=out)


def main(argv=None, out=sys.stdout):
    ap = argparse.ArgumentParser(prog="python -m needlestack.identifier.replay", description=__doc__.split("\n")[0])
    ap.add_argument("--archive", required=True, help="the archive's root (masters/, incoming/)")
    ap.add_argument("--catalog", required=True, help="catalog.json: a URL or a file")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    rows = replay(load_catalog(a.catalog), a.archive)
    if a.json:
        json.dump(rows, out, indent=1)
        out.write("\n")
    else:
        report(rows, out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
