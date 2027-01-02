"""Records typed by hand (no lookup): a manual body's sides -> catalog tracks.

A side is {"side": "A", "tracks": [{"title", "n"?, "length_s"?}]} or {"side": "A", "text": "one track per line"}
(api#/$defs/manual_side). In text, a line is a title with an optional position in front ("A1.", "B2)", "A.", "3)")
and an optional length at the end ("3:45", "(3:45)", "- 1:02:10"); blank lines are skipped. Without `side`, sides
are A, B, C, ... in order. Positions: given ones as written (upper-cased), in text too when they carry the side's
letter (one naming another side is refused; a bare number is only stripped); else a side's one track on a 7" or
10" is the side letter ("A"), and otherwise the letter and the track's number on that side ("A1")."""
from __future__ import annotations

import re

from .commit import side_of

SIDES = "ABCDEFGH"
SINGLES = ('7"', '10"')
POS = re.compile(r"^([A-Z]{1,2}[0-9]{0,2}|[0-9]{1,2}|[0-9]{1,2}-[0-9]{1,2}|[A-Z]+ [0-9]{1,2})$")   # catalog#/$defs/track n
LEAD = re.compile(r"^\s*(?:(?P<p>[A-H]\d{0,2}|\d{1,2})[.)]|(?P<q>[A-H]\d{1,2})(?=\s))\s*")
LENGTH = re.compile(r"\s*(?:[-–—]\s*)?\(?((?:\d{1,2}:)?\d{1,2}:\d{2})\)?\s*$")


def seconds(s):
    """'3:45' -> 225, '1:02:10' -> 3730."""
    n = 0
    for part in s.split(":"):
        n = n * 60 + int(part)
    return n


def parse_line(line):
    """'A1. Mississippi Queen 2:32' -> {"title": "Mississippi Queen", "length_s": 152, "n": "A1"}; None for a blank
    line. A lead position with a side letter ("B2)", "A.", "A1 ") is kept as n; a bare number ("3)") is only
    stripped: the track's place on its side says the same."""
    s = line.strip()
    t = {}
    m = LEAD.match(s)
    if m and s[m.end():].strip():                      # "1999" alone is a title, not a position
        pos = m.group("p") or m.group("q")
        if not pos.isdigit():
            t["n"] = pos
        s = s[m.end():]
    m = LENGTH.search(s)
    if m and s[:m.start()].strip():
        t["length_s"] = seconds(m.group(1))
        s = s[:m.start()]
    s = s.strip()
    return {"title": s, **t} if s else None


def side_tracks(side, letter=None):
    """A manual side -> [{"title", "n"?, "length_s"?}] (its text parsed). A position typed in a side's text names
    that side (letter): "B2" under side A is refused (ValueError) rather than filed as A1 or B2 without a word."""
    if side.get("tracks") is not None:
        return [dict(t) for t in side["tracks"]]
    out = [t for t in (parse_line(x) for x in (side.get("text") or "").splitlines()) if t]
    for i, t in enumerate(out, 1):
        if letter and t.get("n") and side_of(t["n"]) != letter:
            raise ValueError(f"side {letter}, track {i}: {t['n']} is a position on side {side_of(t['n'])}: type it "
                             f"under side {side_of(t['n'])}, or leave the position out")
    return out


def tracks(sides, kind="LP"):
    """Manual sides -> catalog tracks [{n, title, len}]. Raises ValueError (a message for the person typing)."""
    out, used = [], set()
    for s in sides:
        letter = s.get("side")
        if letter is None:
            letter = next((x for x in SIDES if x not in used and x not in {y.get("side") for y in sides}), None)
            if letter is None:
                raise ValueError("more than eight sides")
        if letter in used:
            raise ValueError(f"side {letter} is there twice")
        used.add(letter)
        ts = side_tracks(s, letter)
        if not ts:
            raise ValueError(f"side {letter} has no tracks: type one title per line")
        for i, t in enumerate(ts, 1):
            title = (t.get("title") or "").strip()
            if not title:
                raise ValueError(f"side {letter}, track {i}: no title")
            n = (t.get("n") or "").strip().upper()
            if not n:
                n = letter if len(ts) == 1 and kind in SINGLES else f"{letter}{i}"
            if not POS.match(n):
                raise ValueError(f"side {letter}, track {i}: {n!r} isn't a position (A1, B, 7, 2-3)")
            ln = t.get("length_s")
            if ln is not None and not 0 < float(ln) <= 3 * 3600:
                raise ValueError(f"side {letter}, track {i}: a length of {ln} s")
            out.append({"n": n, "title": title, "len": float(ln) if ln is not None else None})
    seen = set()
    for t in out:
        if t["n"] in seen:
            raise ValueError(f"track {t['n']} is there twice")
        seen.add(t["n"])
    return out


def replace_sides(current, new):
    """A record's tracks with some sides' track lists replaced (or added): each new side's tracks go where that side's
    were, else before the first later side, else at the end. Tracks without a side letter stay as they are."""
    out = list(current)
    for letter in dict.fromkeys(side_of(t["n"]) for t in new):
        mine = [t for t in new if side_of(t["n"]) == letter]
        at = next((i for i, t in enumerate(out) if side_of(t["n"]) == letter), None)
        out = [t for t in out if side_of(t["n"]) != letter]
        if at is None:
            at = next((i for i, t in enumerate(out) if (side_of(t["n"]) or "") > letter), len(out))
        out[at:at] = mine
    return out


def record(body, rid):
    """A manual addRecord body -> a store record. Raises ValueError."""
    kind = body.get("kind") or "LP"
    artist, title = body["artist"].strip(), body["title"].strip()
    if not artist or not title:
        raise ValueError("say the artist and the title")
    rec = {"id": rid, "artist": artist, "title": title, "kind": kind, "tracks": tracks(body["sides"], kind)}
    for k in ("year", "rpm", "shelf"):
        if body.get(k) is not None:
            rec[k] = body[k]
    return rec
