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
                     preferences(given["announced"], given["previous_side"]))
    return {"record_id": str(rec["id"]) if rec else None, "side": side_of(rec, pos)}


def side_sequence(given):
    m = SideMatcher.from_config(given["catalog"], given.get("config"), announced=given["announced"],
                                previous_side=given["previous_side"])
    steps = []
    for ev in given["songs"]:
        s = m.heard(ev["source"], ev["title"], ev.get("artist", ""), ev.get("album"), ev.get("record_id"))
        steps.append({k: s[k] for k in ("record_id", "side", "settled")})
    return {"steps": steps}
