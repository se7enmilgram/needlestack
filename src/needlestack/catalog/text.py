"""Loose text matching for titles and artists (sources spell things differently)."""
from __future__ import annotations

import difflib
import re
import unicodedata

ALIASES = {"vol": "volume", "pt": "part", "no": "number", "st": "saint"}


def norm(s, keep_paren=False):
    """Loose key: no accents, no (feat. ...)/[Remastered], no punctuation, & = and, dashes = spaces."""
    s = re.sub(r"[‐-―−]", " ", s or "")
    s = re.sub(r"['‘’`]", "", s)
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    if not keep_paren:
        s = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", s)
    s = re.sub(r"\s+-\s+.*\b(remaster\w*|version|edit|mono|stereo|live|mix)\b.*$", "", s)
    s = s.replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def same(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return False
    if re.findall(r"\d+", a) != re.findall(r"\d+", b):          # "Volume 1" is not "Volume 2"
        return False
    if a == b or (min(len(a), len(b)) >= 6 and (a in b or b in a)):
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.88


def main_artist(s):
    return re.split(r"\s+(?:&|and|feat\.?|ft\.?|featuring|x|with)\s+|,\s*", s or "", flags=re.I)[0].strip()


def title_tier(found, wanted):
    """2 = same title (word order and abbreviations aside), 1 = loose match, 0 = different.
    Parentheses are kept so "(Volume One)" and "(Volume Two)" stay apart."""
    words = lambda x: sorted(ALIASES.get(t, t) for t in norm(x, keep_paren=True).split())
    if words(found) == words(wanted):
        return 2
    f, w = norm(found, keep_paren=True), norm(wanted, keep_paren=True)
    return 1 if same(found, wanted) and difflib.SequenceMatcher(None, f, w).ratio() >= 0.75 else 0


def lucene(s):
    """A quoted phrase for a MusicBrainz (Lucene) query."""
    return '"' + re.sub(r'["\\]', " ", s) + '"'
