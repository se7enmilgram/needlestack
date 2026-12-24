"""Which owned record the songs heard on a side fit (docs/identifier.md, "Matching a record")."""
from __future__ import annotations

import re

from .titles import artist_key, hit, key, keys

FLIP_SECS = 600


def side_letter(n):
    """"B3" -> "B"; "" for a letterless number ("3")."""
    return re.match(r"[A-Za-z]*", str(n or "")).group(0).upper()


def by_artist(rec, artist):
    a = artist_key(artist)
    return not a or a in key(rec.get("artist"))


def positions(rec, titles):
    """Track indexes of `titles` on rec, in order on ONE side, or None. Each title takes its exact-key track first,
    else a near spelling. On a lettered record every song must share a side: two songs on different sides of
    the same disc can't follow each other in one play (2026-12-23: "Blister in the Sun" A3 then "Kiss Off" fitted
    Add It Up through its D1 "Kiss Off (live)", so the compilation looked settled on the Violent Femmes debut)."""
    ks = [keys(t.get("title")) for t in rec.get("tracks") or []]
    pos = []
    for title in titles:
        p = next((i for i, k in enumerate(ks) if hit(title, against=k) == 2),
                 next((i for i, k in enumerate(ks) if hit(title, against=k) == 1), None))
        if p is None:
            return None
        pos.append(p)
    if any(b <= a for a, b in zip(pos, pos[1:])):
        return None
    sides = {side_letter(rec["tracks"][p].get("n")) for p in pos}
    if len(sides) > 1:
        return None
    return pos


def side_of(rec, pos):
    """The side letter of the matched tracks; "?1" for a letterless record (the play's own side count decides
    later sides)."""
    if not rec or not pos:
        return None
    return side_letter(rec["tracks"][pos[-1]].get("n")) or "?1"


def fits(catalog, artist, titles, exclude=()):
    """{record id: (record, positions)} for every owned record the songs fit."""
    out = {}
    for rec in catalog:
        if str(rec.get("id")) in exclude or not by_artist(rec, artist):
            continue
        pos = positions(rec, titles)
        if pos is not None:
            out[str(rec["id"])] = (rec, pos)
    return out


def which(catalog, artist, titles, prefer=(), exclude=()):
    """(record, positions) the songs fit, or (None, []): one fit wins; a tie goes to the first of `prefer` that
    fits (announced, then the flip), else stays undecided. A preference never overrides the songs."""
    found = fits(catalog, artist, titles, exclude)
    if len(found) == 1:
        return next(iter(found.values()))
    for rid in prefer:
        if rid and str(rid) in found:
            return found[str(rid)]
    return None, []


def owns(catalog, artist, title):
    """Is this song on any owned record by this artist?"""
    a = artist_key(artist)
    return any((not a or a in key(r.get("artist"))) and any(hit(title, t.get("title")) for t in r.get("tracks") or [])
               for r in catalog)


def preferences(announced=None, previous_side=None, flip_secs=FLIP_SECS):
    """Record ids that win a tie, in order: the announced record, then a side that ended under flip_secs ago."""
    flip = previous_side["record_id"] if previous_side and previous_side["ended_s_ago"] < flip_secs else None
    return tuple(x for x in (announced, flip) if x)
