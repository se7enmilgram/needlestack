"""Plays that look like one side the identifier took for several (decision 82): back-to-back plays whose songs, in
order, fit one side of one record. The fingerprint store joins pending ones by itself (`PrintsService.join_runs`);
the console offers runs that hold a play set aside by hand (a person's choice is never overridden).

Pure: `suggest(takes, catalog)` with items shaped like the archive's listIncoming takes (`take`, `why`, `recorded`,
`ended`, `marks`) and the catalog's records."""
from __future__ import annotations

from collections import Counter
from datetime import datetime

from needlestack.identifier.records import side_of, which
from needlestack.identifier.titles import key

GAP_S = 120          # = the prints store's JOIN_GAP_S: a take starting this soon after the one before ended follows it
JOINABLE = {"waiting", "unidentified", "set_aside"}


def _ts(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def chains(takes):
    """Runs of back-to-back joinable takes, oldest first (each run 2 takes or more)."""
    ok = sorted((t for t in takes if t.get("why") in JOINABLE and not t.get("saving") and t.get("ended")),
                key=lambda t: _ts(t["recorded"]))
    out, cur = [], []
    for t in ok:
        if cur and _ts(t["recorded"]) - _ts(cur[-1]["ended"]) <= GAP_S:
            cur.append(t)
        else:
            if len(cur) > 1:
                out.append(cur)
            cur = [t]
    if len(cur) > 1:
        out.append(cur)
    return out


def _songs(window):
    titles, artists = [], Counter()
    for t in window:
        for m in sorted(t.get("marks") or [], key=lambda m: m["t"]):
            if not m.get("title"):
                continue
            if not titles or key(titles[-1]) != key(m["title"]):
                titles.append(m["title"])
            if m.get("artist"):
                artists[m["artist"]] += 1
    return titles, (artists.most_common(1)[0][0] if artists else "")


def _fit(window, catalog):
    titles, artist = _songs(window)
    if len(titles) < 2:
        return None
    rec, pos = which(catalog, artist, titles)
    side = side_of(rec, pos)
    if not rec or not side or side.startswith("?"):
        return None
    return {"takes": [t["take"] for t in window], "record_id": str(rec["id"]), "side": side,
            "record": f'{rec.get("artist")} – {rec.get("title")}', "songs": titles}


def suggest(takes, catalog):
    """[{takes (in order), record_id, side, record (name), songs}]: the longest windows of each run of back-to-back
    takes whose songs fit one side, in order. Takes no song was heard on join only between ones that fit."""
    out = []
    for run in chains(takes):
        i = 0
        while i < len(run) - 1:
            best = None
            for j in range(i + 1, len(run)):
                if not run[j].get("marks"):
                    continue                              # a silent piece can't end a join; it can sit inside one
                got = _fit(run[i:j + 1], catalog)
                if got:
                    best = (j, got)
            if best and run[i].get("marks"):
                out.append(best[1])
                i = best[0] + 1
            else:
                i += 1
    return out


def acceptable(t, limit=None):
    """An unfiled take that already carries a record and side, and what accepting it does: "restore" (its play was
    set aside by hand: bring it back) or "file" (too long for its side: file it there anyway). None otherwise.
    limit(record_id, side) = the most music a take of that side may hold (the keeper's rule): a set-aside take holding
    more (a set that ended on that record) isn't that side, so accepting it isn't offered."""
    if not (t.get("record_id") and t.get("side")) or t.get("saving") or t.get("coming"):
        return None
    u = t.get("unfiled") or {}
    if u.get("record_id") == t.get("record_id") and u.get("side") == t.get("side"):
        return None                     # you said it isn't that record (decision 88): accepting would undo that
    if t.get("why") == "set_aside":
        cap = limit(t["record_id"], t["side"]) if limit else None
        if cap and (t.get("music_s") or t.get("seconds") or 0) > cap:
            return None
        return "restore"
    if t.get("why") == "overlong":
        return "file"
    return None


class CatalogUnknown(Exception):
    """The catalog couldn't be read: the side lengths a bulk accept checks against are unknown."""


def accept_all(takes, albums, listed=None):
    """"Accept all" (Review's bulk card and `needlestack unfiled --accept`, one rule): the set-aside takes labelled
    with a record and side whose music fits that side, to be brought back (restorePlay). Too-long takes are never in
    it (decide each on its own card, decision 88). albums = the catalog's records; None (the catalog didn't answer)
    raises CatalogUnknown: without the side lengths a set that ended on a record would be accepted as that side.
    listed = only these take ids (what the page showed)."""
    if albums is None:
        raise CatalogUnknown("the catalog didn't answer: each take's length can't be checked against its side, "
                             "so nothing was accepted")
    from needlestack.archive.keeper import side_limits
    limit = side_limits({"albums": albums})
    return [t for t in takes if (listed is None or t["take"] in listed) and acceptable(t, limit) == "restore"]


def flushable(takes, asked=()):
    """Takes nothing identified (no song heard, no record named, not set aside by hand) that aren't back to back with
    other takes (a silent piece between parts of one side is joined, not deleted). asked = plays Review has a question
    about (what was playing?): music nobody's recognizer knows, left for a person to name, never bulk-deleted."""
    chained = {t["take"] for run in chains(takes) for t in run}
    asked = {str(x) for x in asked}
    return [t for t in takes if t.get("why") in ("waiting", "unidentified") and not t.get("songs") and not t.get("marks")
            and not t.get("record_id") and not t.get("saving") and not t.get("coming") and t["take"] not in chained
            and str(t["take"]) not in asked]


def incomplete(takes):
    """Decision 83: split sides that didn't come out whole, nothing decided for them yet."""
    return [t for t in takes if t.get("why") == "incomplete" and not t.get("saving") and not t.get("coming")]
