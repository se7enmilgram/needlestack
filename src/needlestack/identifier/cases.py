"""Decision-case entry points (tests/contract/test_identifier_cases.py)."""
from __future__ import annotations

from .matcher import SideMatcher
from .records import preferences, side_of, which
from .titles import hit


def title_match(given):
    return {"hit": hit(given["heard"], given["catalog_title"])}


def record_resolution(given):
    h = given["heard"]
    rec, pos = which(given["catalog"], h["artist"], h["titles"],
                     preferences(given["announced"], given["previous_side"]), at=h.get("first_at"), announced=given["announced"])
    return {"record_id": str(rec["id"]) if rec else None, "side": side_of(rec, pos)}


def side_sequence(given):
    m = SideMatcher.from_config(given["catalog"], given.get("config"), announced=given["announced"],
                                previous_side=given["previous_side"])
    steps = []
    for ev in given["songs"]:
        s = m.heard(ev["source"], ev["title"], ev.get("artist", ""), ev.get("album"), ev.get("record_id"), ev.get("at"))
        step = {k: s[k] for k in ("record_id", "side", "settled")}
        if s.get("split"):
            step["split"] = {k: s["split"][k] for k in ("rule", "at")}
        steps.append(step)
    return {"steps": steps}


def segmentation(given):
    from .segment import Segmenter
    r = given["record"]
    seg = Segmenter(more_on_side=lambda: r["known"] and r["more_on_side"])
    plays = []
    for stretch in given["timeline"]:
        for _ in range(round(stretch["s"] / given["window_s"])):
            for ev in seg.feed(stretch["db"]):
                if ev["type"] == "play.started":
                    plays.append({"start": ev["t"], "end": None, "closed_at": None, "track_starts": [ev["t"]]})
                elif ev["type"] == "track.started":
                    plays[-1]["track_starts"].append(ev["t"])
                elif ev["type"] == "play.ended":
                    plays[-1].update(end=ev["end"], closed_at=ev["closed_at"])
    return {"plays": plays}


def take_quality(given):
    from .quality import judge
    return judge(given["side"], given["side_tracks"], given["play"]["tracks"], given["play"]["duration_s"])
