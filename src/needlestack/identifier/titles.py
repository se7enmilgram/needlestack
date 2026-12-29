"""Matching a heard title to a catalog track (docs/identifier.md, "Matching a title")."""
from __future__ import annotations

import re

from needlestack.catalog.text import main_artist, norm


def key(title):
    """The spec's title key: folded, no (…)/[…] parts, no trailing " - … remaster/live/…", & = and."""
    return norm(title)


# words that make a bracketed part a version note, not another name for the song
VERSION_WORDS = re.compile(r"\b(remix|mix|live|version|edit|remaster\w*|demo|instrumental|mono|stereo|feat|ft|featuring|"
                           r"with|acoustic|reprise|take|session|dub|extended|single|radio|bonus|interlude|intro|outro)\b")
# a catalogue number after a classical title: "Panis Angelicus, Op. 12/v", "Ave Maria, D. 839"
CATNO = re.compile(r"\s+(op|opus|d|bwv|k|kv|hob|rv|s|wwv|woo|l|hwv|sz)\s+\d.*$")


def aliases(catalog_title):
    """Other names a catalog title gives its song in brackets: "Cantique Noël (O Holy Night)" -> "o holy night".
    Two words or more, and not a version note ("(Live)", "(Remix)", "(feat. ...)")."""
    out = set()
    for inner in re.findall(r"[\(\[]([^\)\]]+)[\)\]]", catalog_title or ""):
        k = key(inner)
        if len(k.split()) >= 2 and not VERSION_WORDS.search(k):
            out.add(k)
    return out


def keys(catalog_title):
    """Keys a catalog title answers to: the whole title, each " / " part, and the names it gives in brackets."""
    parts = [catalog_title or ""] + re.split(r"\s+/\s+", catalog_title or "")
    return {k for k in (key(p) for p in parts) if k} | aliases(catalog_title)


def heard_keys(heard):
    """Keys a heard title is tried as: its key, then without a trailing catalogue number, then (a classical
    "Work: Movement" title) the movement alone."""
    t = key(heard)
    out = [t]
    bare = CATNO.sub("", t)
    if bare != t and len(bare) >= 4:
        out.append(bare)
    if ": " in (heard or ""):
        mv = key(heard.rsplit(": ", 1)[1])
        if len(mv) >= 8 and mv not in out:
            out.append(mv)
    return out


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
    characters), 0 = no match. The heard title is also tried without a trailing catalogue number (heard_keys).
    `against` = precomputed keys(catalog_title)."""
    ks = against if against is not None else keys(catalog_title)
    tried = heard_keys(heard)
    if not tried[0]:
        return 0
    if any(t in ks for t in tried):
        return 2
    for t in tried:
        digits = re.sub(r"\D", "", t)
        for k in ks:
            if len(t) < 8 or len(k) < 8 or re.sub(r"\D", "", k) != digits:
                continue
            cap = max(1, min(len(t), len(k)) // 8)
            if _edits(t, k, cap) <= cap:
                return 1
    return 0
