"""Automatic commits (opt-in: [catalog] commit_rule, needs a recognizer). Pure rules over what a recognizer heard.

- **handful**: `handful` (default 3) or more distinct songs of one release in tracklist order, at most one skipped
  track between them, no song from elsewhere (one stray allowed from 4 songs up), and the recognizer's album name
  agreeing with the release on at least 2 of 3 songs.
- **whole_side**: every track of one side heard, in order (at least 2 tracks).

commit_rule = handful commits on either; whole_side only on a whole side; never (the default) only ever makes
candidates. A record you already own that fits the songs always wins over a new lookup."""
from __future__ import annotations

import re

from .text import main_artist, norm, same


def positions(tracks, heard):
    """Tracklist index of each heard song in play order (None = not on this release)."""
    return [next((i for i, t in enumerate(tracks) if same(h, t["title"])), None) for h in heard]


def side_of(n):
    """'A1' -> 'A', 'B' -> 'B', 'ONE 2' -> 'ONE'; letterless positions ('7', '2-3') have no side."""
    m = re.match(r"([A-Z]{1,8})(?: ?\d{1,2})?$", n or "")
    return m.group(1) if m else None


def in_order(pos, max_skip=1):
    return all(b > a for a, b in zip(pos, pos[1:])) and sum(b - a - 1 for a, b in zip(pos, pos[1:])) <= max_skip


def handful(tracks, heard, albums, title, n=3):
    """-> evidence list, or None."""
    idx = positions(tracks, heard)
    pos = []
    for i in idx:
        if i is not None and i not in pos:
            pos.append(i)
    stray = sum(i is None for i in idx)
    if len(pos) < n or stray > (1 if len(pos) >= 4 else 0) or not in_order(pos):
        return None
    names = [a for a in albums if a]
    agree = sum(1 for a in names if same(a, title))
    if not names or 3 * agree < 2 * len(names):
        return None
    return [f"{len(pos)} songs in tracklist order ({tracks[pos[0]]['n']}-{tracks[pos[-1]]['n']})",
            f"album name agrees on {agree}/{len(names)}"]


def whole_side(tracks, heard):
    idx = [i for i in positions(tracks, heard) if i is not None]
    if not idx or not in_order(idx, max_skip=0):
        return None
    side = side_of(tracks[idx[0]]["n"])
    if side is None:
        return None
    on_side = [i for i, t in enumerate(tracks) if side_of(t["n"]) == side]
    if len(on_side) >= 2 and idx == on_side:
        return [f"all {len(on_side)} tracks of side {side} in order"]
    return None


def owned_fit(records, artist, heard):
    """An owned record the songs fit (2+ in order, at most one stray), best first; None if none. The same song named
    twice in a row (a remaster and the original, 2026-12-29: OK Computer added again) is that song going on."""
    a0 = norm(main_artist(artist))
    best = None
    for r in records:
        if not a0 or a0 not in norm(r["artist"]):
            continue
        idx = positions(r["tracks"], heard)
        pos = [i for i in idx if i is not None]
        if len(pos) < min(2, len(heard)) or sum(i is None for i in idx) > 1 or not all(b >= a for a, b in zip(pos, pos[1:])):
            continue
        if best is None or len(pos) > best[1]:
            best = (r, len(pos))
    return best[0] if best else None


def decide(rule, draft, heard, albums, n=3):
    """-> (rule name, evidence) to commit, or (None, evidence-so-far) to keep as a candidate."""
    ws = whole_side(draft["tracks"], heard)
    if ws and rule in ("handful", "whole_side"):
        return "whole_side", ws
    hf = handful(draft["tracks"], heard, albums, draft["title"], n)
    if hf and rule == "handful":
        return "handful", hf
    pos = [i for i in positions(draft["tracks"], heard) if i is not None]
    return None, (ws or hf or [f"{len(pos)} of {len(heard)} songs heard are on it"])
