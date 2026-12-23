"""Ranked record candidates for a review item (decision 57): which record a play (or a heard record) most likely was,
with the reasons a person can check. Pure: records and evidence in, scored candidates out.

Evidence: the songs a recognizer heard in play order (title, artist, album the recognizer named, record a local
fingerprint named), and the play's length. A record scores on:
  - songs heard that are on its tracklist, on ONE side (best side wins), and whether they came in tracklist order;
  - local fingerprints naming it;
  - the recognizer's album name agreeing with its title;
  - the side's length against the play's (untimed tracks count 3:00);
  - priors: already yours, and the identifier's own suggestion.
Weights are hand-set on real cases; contracts/examples/review fixtures lock the behaviour."""
from __future__ import annotations

import re

from . import commit as rules
from .text import main_artist, same

EST_S = 180.0
W_SONGS, W_ORDER, W_PRINT, W_ALBUM, W_LEN, W_OWNED, W_SUGGESTED = 0.5, 0.1, 0.2, 0.1, 0.1, 0.05, 0.1


def _bare(t):
    return re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", t or "").strip() or (t or "")


def _mmss(s):
    s = int(round(s))
    return f"{s // 60}:{s % 60:02d}"


def sides(tracks):
    """{side or None: [(index, track)]} in record order (None = no side letters printed)."""
    out = {}
    for i, t in enumerate(tracks or []):
        out.setdefault(rules.side_of(t.get("n") or ""), []).append((i, t))
    return out


def score(rec, heard, secs=None, owned=True, suggested=False):
    """-> {"score", "side", "reasons"} for one record. heard = [(title, artist, album, record_id)]."""
    titles = []
    for h in heard:
        if h[0] and not any(same(_bare(h[0]), _bare(x)) for x in titles):
            titles.append(h[0])
    best = (0, False, None, [])
    for s, ts in sides(rec.get("tracks")).items():
        pos = []
        for t in titles:
            hit = next((i for i, tr in ts if same(_bare(tr.get("title")), _bare(t))), None)
            if hit is not None:
                pos.append(hit)
        m = len(pos)
        ordered = m >= 2 and pos == sorted(pos)
        if (m, ordered) > best[:2]:
            best = (m, ordered, s, ts)
    m, ordered, side, side_tracks = best
    reasons, sc = [], 0.0
    artist_ok = any(h[1] and same(main_artist(h[1]), main_artist(rec.get("artist") or "")) for h in heard)
    if titles:
        sc += W_SONGS * m / len(titles) * (1.0 if artist_ok or m == 0 else 0.6)
        if m:
            where = f" on side {side}" if side else ""
            reasons.append(f"{m} of {len(titles)} heard song{'s' if len(titles) != 1 else ''}{where}"
                           + (", in order" if ordered else ""))
        if ordered:
            sc += W_ORDER
    prints = sum(1 for h in heard if h[3] and h[3] == rec.get("id"))
    if prints:
        sc += W_PRINT * min(prints, 2) / 2
        reasons.append(f"local fingerprint ×{prints}")
    albums = [h[2] for h in heard if h[2]]
    if albums and any(same(_bare(a), _bare(rec.get("title"))) for a in albums):
        sc += W_ALBUM
        reasons.append(f"recognizer's album: {_bare(albums[0])}")
    if secs and (m or not titles) and side_tracks:
        side_s = sum(float(t.get("len") or EST_S) for _, t in side_tracks)
        fit = min(secs, side_s) / max(secs, side_s) if side_s else 0
        sc += W_LEN * fit
        if fit >= 0.6:
            reasons.append(f"side {side + ' ' if side else ''}{_mmss(side_s)} vs play {_mmss(secs)}")
    if owned:
        sc += W_OWNED
        reasons.append("already yours")
    else:
        reasons.append("not in your catalog yet")
    if suggested:
        sc += W_SUGGESTED
        reasons.append("the identifier's pick")
    found = bool(m or prints or (albums and any(same(_bare(a), _bare(rec.get("title"))) for a in albums)) or suggested)
    return {"score": round(min(sc, 1.0), 2), "side": side, "reasons": reasons, "evidence": found}


def rank(pool, heard, secs=None, suggested=(), limit=5, floor=0.15):
    """pool = [(record, owned?)] -> scored candidates, best first. A suggested record is always kept."""
    out = []
    for rec, owned in pool:
        s = score(rec, heard, secs, owned, rec["id"] in suggested)
        if (s["evidence"] and s["score"] >= floor) or rec["id"] in suggested:
            out.append({"record_id": rec["id"], "artist": rec["artist"], "title": rec["title"], "owned": owned,
                        **({"cover": rec["cover"]} if rec.get("cover") else {}),
                        **({"side": s["side"]} if s["side"] else {}), "score": s["score"], "reasons": s["reasons"]})
    out.sort(key=lambda c: (-c["score"], not c["owned"], c["artist"].lower(), c["title"].lower()))
    return out[:limit]
