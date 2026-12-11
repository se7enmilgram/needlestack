"""Track positions as printed, unique within an album.

Sources number tracks per medium. Vinyl usually prints side letters (A1, B2 ... or A, B for a single), which are
unique across discs. When discs are numbered separately (1..9 on disc 1, 1..9 again on disc 2) the plain numbers
repeat, so they become disc-qualified: 2-3 = disc 2, track 3."""
from __future__ import annotations

import re

_LOWER_SIDE = re.compile(r"[a-z]{1,2}[0-9]{0,2}")


def norm(n):
    """'b5' -> 'B5' (some sources lower-case side letters); everything else unchanged."""
    return n.upper() if isinstance(n, str) and _LOWER_SIDE.fullmatch(n) else n


def positions(media):
    """media: [{"tracks": [{"number": "A1" | "3" | None, "position": 3, "title": ..., "length_s": ...}]}, ...]
    (in disc order) -> [{"n", "title", "len"}] with unique positions."""
    flat = []
    for disc, m in enumerate(media, 1):
        for t in m.get("tracks", []):
            raw = norm((t.get("number") or "").strip() or str(t.get("position")))
            flat.append((disc, raw, t))
    raws = [r for _, r, _ in flat]
    if len(set(raws)) != len(raws) and len(media) > 1:
        flat = [(d, f"{d}-{r}" if r.isdigit() else r, t) for d, r, t in flat]
    return [{"n": r, "title": t["title"], "len": t.get("length_s")} for _, r, t in flat]
