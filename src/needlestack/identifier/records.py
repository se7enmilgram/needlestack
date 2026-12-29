"""Which owned record the songs heard on a side fit (docs/identifier.md, "Matching a record")."""
from __future__ import annotations

import re

from .titles import artist_key, hit, key, keys

FLIP_SECS = 600
START_TOL_S = 30          # where the first song started vs the side's lengths before it: lead-in, gaps, speed
START_TOL_FRAC = 0.05


def side_letter(n):
    """"B3" -> "B"; "" for a letterless number ("3")."""
    return re.match(r"[A-Za-z]*", str(n or "")).group(0).upper()


VARIOUS = {"various artists", "various", "va"}


def various(rec):
    """A compilation credited to "Various Artists": its songs' own artists aren't the record's."""
    return key(rec.get("artist")) in VARIOUS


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
    """{record id: (record, positions)} for every owned record the songs fit. Records by the heard artist first;
    only when none fits, compilations ("Various Artists": a soundtrack's songs each name their own artist), so a
    compilation never takes a song from the artist's own record."""
    out = {}
    for rec in catalog:
        if str(rec.get("id")) in exclude or not by_artist(rec, artist):
            continue
        pos = positions(rec, titles)
        if pos is not None:
            out[str(rec["id"])] = (rec, pos)
    if not out:
        for rec in catalog:
            if str(rec.get("id")) in exclude or not various(rec):
                continue
            pos = positions(rec, titles)
            if pos is not None:
                out[str(rec["id"])] = (rec, pos)
    return out


def starts_at(rec, p, at):
    """Could track p of rec start `at` seconds into a play? Lettered: the side's tracks before it add up to `at`.
    Letterless (sides unknown): any earlier track might open the side. None when a length that matters is unknown."""
    tracks = rec.get("tracks") or []
    lens = [t.get("len") for t in tracks]
    letter = side_letter(tracks[p].get("n"))
    starts = [next(i for i, t in enumerate(tracks) if side_letter(t.get("n")) == letter)] if letter else range(p + 1)
    unknown = False
    for s in starts:
        seg = lens[s:p]
        if any(x is None for x in seg):
            unknown = True
            continue
        exp = sum(seg)
        if abs(at - exp) <= START_TOL_S + START_TOL_FRAC * exp:
            return True
    return None if unknown else False


def which(catalog, artist, titles, prefer=(), exclude=(), at=None, announced=None):
    """(record, positions) the songs fit, or (None, []): one fit wins. A tie (records sharing recordings) goes to
    the announced record; else the only one where the songs are adjacent tracks; else the only one where the first
    song starts `at` seconds into the play (every other one known not to); else the first of `prefer` that fits
    (the flip, the labelled play the prints matched); else stays undecided. Nothing overrides the songs."""
    found = fits(catalog, artist, titles, exclude)
    if len(found) == 1:
        return next(iter(found.values()))
    if announced and str(announced) in found:
        return found[str(announced)]
    if len(found) > 1 and len(titles) > 1:
        adj = [rid for rid, (_, pos) in found.items() if all(b == a + 1 for a, b in zip(pos, pos[1:]))]
        if len(adj) == 1:
            return found[adj[0]]
    if len(found) > 1 and at is not None:
        fit = {rid: starts_at(rec, pos[0], at) for rid, (rec, pos) in found.items()}
        yes = [rid for rid, v in fit.items() if v]
        if len(yes) == 1 and all(v is False for rid, v in fit.items() if rid != yes[0]):
            return found[yes[0]]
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
