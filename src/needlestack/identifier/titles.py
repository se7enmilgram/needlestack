"""Matching a heard title to a catalog track (docs/identifier.md, "Matching a title")."""
from __future__ import annotations

import re

from needlestack.catalog.text import main_artist, norm


def key(title):
    """The spec's title key: folded, no (…)/[…] parts, no trailing " - … remaster/live/…", & = and."""
    return norm(title)


def keys(catalog_title):
    """Keys a catalog title answers to: the whole title and each " / " part."""
    parts = [catalog_title or ""] + re.split(r"\s+/\s+", catalog_title or "")
    return {k for k in (key(p) for p in parts) if k}


def artist_key(artist):
    """The heard artist's first credited name ("X feat. Y", "X & Y", "X, Y" -> X), keyed like a title."""
    return key(main_artist(artist))


def _edits(a, b, cap):
    """Levenshtein distance, giving up past cap."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > cap:
            return cap + 1
        prev = cur
    return prev[-1]


def hit(heard, catalog_title=None, *, against=None):
    """2 = exact key, 1 = near spelling (both keys 8+ characters, the same digits, at most one edit per 8
    characters), 0 = no match. `against` = precomputed keys(catalog_title)."""
    ks = against if against is not None else keys(catalog_title)
    t = key(heard)
    if not t:
        return 0
    if t in ks:
        return 2
    digits = re.sub(r"\D", "", t)
    for k in ks:
        if len(t) < 8 or len(k) < 8 or re.sub(r"\D", "", k) != digits:
            continue
        cap = max(1, min(len(t), len(k)) // 8)
        if _edits(t, k, cap) <= cap:
            return 1
    return 0
