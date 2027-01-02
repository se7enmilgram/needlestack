"""When a catalog change is worth publishing (ported unchanged from the site's first publisher).

- ``generated`` and ``etag`` change on every build: they never count.
- A change that is only play data (``plays``, ``last_played``, a track's ``heard``) waits, at most ``refresh_s``: the
  page reads play statistics live (public's ``/api/plays.json``), so a publish per play would only churn the host.
- Anything else (a record added, edited, removed; a cover) publishes.
- ``[publisher] private_fields`` (``shelf``, ``shelf_pos`` by default: where a record sits in your home) are published
  as null (private): they stay in the document (the catalog contract requires them) but say nothing, and a change
  to them alone publishes nothing."""
from __future__ import annotations

VOLATILE = ("generated", "etag")
PLAY_FIELDS = ("last_played", "plays")
DAY_S = 24 * 3600


def private(cat, fields):
    """catalog.json with each album's `fields` nulled (what the internet shouldn't see)."""
    if not fields:
        return cat
    return {**cat, "albums": [{**a, **{f: None for f in fields if f in a}} for a in cat.get("albums", [])]}


def same_doc(a, b):
    return {k: v for k, v in a.items() if k not in VOLATILE} == {k: v for k, v in b.items() if k not in VOLATILE}


def structure(cat):
    """catalog.json minus everything that changes just because a record was played."""
    return {**{k: v for k, v in cat.items() if k not in VOLATILE}, "albums": [
        {**{k: v for k, v in a.items() if k not in PLAY_FIELDS},
         "tracks": [{k: v for k, v in t.items() if k != "heard"} for t in a.get("tracks") or []]}
        for a in cat.get("albums", [])]}


def decide(old, new, age_s, refresh_s=DAY_S):
    """-> "unchanged" | "plays-later" | "plays-refresh" | "publish". old = what was last published (None: nothing)."""
    if old and same_doc(old, new):
        return "unchanged"
    if old and structure(old) == structure(new):
        return "plays-later" if age_s < refresh_s else "plays-refresh"
    return "publish"
