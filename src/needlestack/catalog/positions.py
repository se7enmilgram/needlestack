"""Track positions as printed, unique within an album.

Sources number tracks per medium. Vinyl usually prints side letters (A1, B2 ... or A, B for a single), which are
unique across discs. When discs are numbered separately (1..9 on disc 1, 1..9 again on disc 2) the plain numbers
repeat, so they become disc-qualified: 2-3 = disc 2, track 3. A position the catalog can't express (sub-tracks
like A1a, blanks) falls back to the track's number on its disc."""
from __future__ import annotations

import re

_LOWER_SIDE = re.compile(r"[a-z]{1,2}[0-9]{0,2}")
VALID = re.compile(r"[A-Z]{1,2}[0-9]{0,2}|[0-9]{1,2}|[0-9]{1,2}-[0-9]{1,2}|[A-Z]+ [0-9]{1,2}")   # catalog track n


def norm(n):
    """'b5' -> 'B5' (some sources lower-case side letters); everything else unchanged."""
    return n.upper() if isinstance(n, str) and _LOWER_SIDE.fullmatch(n) else n


def requalify(tracks):
    """A track list whose plain numbers restart (1..8, 1..9: discs numbered separately, as older catalogs stored them)
    -> disc-qualified (1-1..1-8, 2-1..2-9). Lists that are already unique, or that restart in any other way, come back
    unchanged (the catalog contract then says what's wrong)."""
    ns = [t["n"] for t in tracks]
    if len(set(ns)) == len(ns) or not all(n.isdigit() for n in ns):
        return tracks
    disc, prev, out = 1, 0, []
    for t in tracks:
        k = int(t["n"])
        if k <= prev:
            disc += 1
        prev = k
        out.append({**t, "n": f"{disc}-{k}"})
    return out if len({t["n"] for t in out}) == len(out) else tracks


def positions(media):
    """media: [{"tracks": [{"number": "A1" | "3" | None, "position": 3, "title": ..., "length_s": ...}]}, ...]
    (in disc order) -> [{"n", "title", "len"}] with unique positions."""
    flat = []
    for disc, m in enumerate(media, 1):
        for i, t in enumerate(m.get("tracks", []), 1):
            raw = norm((t.get("number") or "").strip())
            if not VALID.fullmatch(raw or ""):
                raw = str(t.get("position") or i)
            flat.append((disc, raw, t))
    raws = [r for _, r, _ in flat]
    if len(set(raws)) != len(raws) and len(media) > 1:
        flat = [(d, f"{d}-{r}" if r.isdigit() else r, t) for d, r, t in flat]
    return [{"n": r, "title": t["title"], "len": t.get("length_s")} for _, r, t in flat]
