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
