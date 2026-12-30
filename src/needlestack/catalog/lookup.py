"""Looking a record up from what is known about it (decision 73): the songs a play heard (and the other side's, when the
record was turned over), how long the side ran, and what is printed on a label or sleeve (artist, title, label,
catalog number, kind). Pure apart from the sources' HTTP, which the catalog's Http caches for 30 days.

The searches are the ones the automatic path makes (decisions 50, 63), plus a catalog-number search, and every record
they find is kept, not only the first:
  - by catalog number: Discogs releases, then MusicBrainz releases (the pressing itself);
  - by title: the title printed, and the album the recognizer named (with and without a bracketed suffix);
  - by songs: the Discogs release carrying all of them, then the artist's MusicBrainz albums (only those that carry
    two or more of the songs survive the scoring).
Each record is fetched once (its track list is what gets scored) and scored with Review's own rank.score, so the
reasons read the same as a Review candidate's, plus what's printed: catalog number, title, artist, the songs on the
labels, and kind (a 7" isn't an LP). `best` is set when one option is clearly ahead: one click is then the obvious one.
"""
from __future__ import annotations

import re
from collections import Counter

from . import rank
from .http import SourceError
from .sources import parse_ref, source_of
from .text import main_artist, norm, same, title_tier

VARIOUS = "Various Artists"
MOST = 10                    # records fetched per lookup: MusicBrainz allows one request a second, ~2 per record
ALBUMS = 12                  # the artist's MusicBrainz albums tried for a run of songs
W_CATNO, W_TITLE, W_ARTIST, W_LABEL_SONGS, W_FLIP, W_KIND, W_NOT_VINYL = 0.25, 0.15, 0.1, 0.3, 0.15, 0.1, 0.25
W_BOTH_SIDES = 0.15
SAME_NUMBER = 2              # pressings fetched per title a catalog number finds (one number is often a dozen reissues)
BEST_MIN, BEST_GAP = 0.45, 0.12
SINGLES = ('7"', '10"')
# where a ref came from, most telling first: the order records are fetched in when there are more than MOST
PRIORITY = ("songs", "catno", "title", "album", "artist")   # songs: checked to carry every printed song


def _bare(t):
    return re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", t or "").strip() or (t or "")


def catno_core(c):
    """"BUY 50 A" / "DJLPD-1001-B" -> "BUY 50" / "DJLPD-1001": a label's side letter isn't part of the record's number."""
    return re.sub(r"(?<=\d)\s*-?\s*[ABab]$", "", (c or "").strip()).strip()


def artist_of(ev):
    """The artist to search for: as printed, else whoever most of the heard songs are by (Various Artists when nobody
    has most of them: a compilation)."""
    a = ev.get("artist") or (ev.get("printed") or {}).get("artist")     # a photo's lookup: printed on its label
    if a:
        return a
    names = [main_artist(h[1]) for h in ev.get("heard", []) + ev.get("flip", []) if h[1]]
    if not names:
        return ""
    top, n = Counter(names).most_common(1)[0]
    return VARIOUS if len({norm(a) for a in names}) >= 2 and n * 2 <= len(names) else top


def songs_of(ev):
    """Every song known to be on it, in record order (the other side's first when it was played first)."""
    out = []
    for h in (ev.get("flip", []) if ev.get("flip_first") else []) + ev.get("heard", []) + \
             ([] if ev.get("flip_first") else ev.get("flip", [])):
        if h[0] and not any(same(_bare(h[0]), _bare(x)) for x in out):
            out.append(h[0])
    for s in ev.get("songs", []):
        if not any(same(_bare(s), _bare(x)) for x in out):
            out.append(s)
    return out


def gather(resolver, ev, notes):
    """Every source record the searches find -> {ref: {"by": set of how, "hit": the search hit or None}}."""
    found = {}

    def add(ref, how, hit=None):
        if ref:
            f = found.setdefault(ref, {"by": set(), "hit": hit})
            f["by"].add(how)

    def safely(what, fn):
        try:
            return fn()
        except SourceError as e:
            notes.append(f"{what}: {e}")
            return None

    artist, printed = artist_of(ev), ev.get("printed", {})
    srcs = {n: resolver.sources[n] for n in resolver.lookups}
    cat = catno_core(printed.get("catno"))
    if cat:
        for n in ("discogs", "musicbrainz"):
            if n in srcs and hasattr(srcs[n], "by_catno"):
                per = Counter()
                for h in safely(f"{n} by catalog number", lambda: srcs[n].by_catno(cat, artist if artist != VARIOUS else "")) or []:
                    k = (norm(h.get("artist")), norm(h.get("title")))
                    per[k] += 1
                    if per[k] <= SAME_NUMBER:              # the rest are the same record: not worth a request each
                        add(h["ref"], "catno", h)
    if not artist:
        if not found:
            notes.append("no artist to search for: say who it is (or take a photo of the label)")
        return found
    titles = []
    if printed.get("title"):
        titles.append(("title", printed["title"]))
    for h in ev.get("heard", []):
        if h[2]:
            for t in dict.fromkeys([h[2], _bare(h[2])]):
                titles.append(("album", t))
    seen = set()
    for how, t in titles:
        if norm(t) in seen:
            continue
        seen.add(norm(t))
        for n, src in srcs.items():
            hits = safely(n, lambda: src.search(artist, t, loose=True) if n == "musicbrainz" else src.search(artist, t)) or []
            for h in hits[:3]:
                add(h["ref"], how, h)
    songs = songs_of(ev)
    if songs and artist != VARIOUS:
        if "discogs" in srcs:                            # always: a misread number finds someone else's record, or a
            #                                               different one of theirs (Discogs matches numbers loosely)
            single = printed.get("kind") in SINGLES or (len(songs) <= 2 and not ev.get("secs", 0) > 600 and not printed.get("title"))
            got = safely("discogs by song", lambda: srcs["discogs"].release_with(artist, songs[:4], single=single and len(songs) <= 2))
            if got and got[0]:
                add(got[0], "songs")
        if len(songs) >= 2 and "musicbrainz" in srcs:
            for h in safely("musicbrainz albums", lambda: srcs["musicbrainz"].artist_albums(artist, ALBUMS)) or []:
                add(h["ref"], "artist", h)
    return found


def _key(n):
    return re.sub(r"[^0-9a-z]", "", (n or "").lower())


def _company(s):
    return re.sub(r"(records?|recordings?|international|music|inc|ltd|co)+$", "", _key(s)) or _key(s)


def _marks(d, ev, by, sc):
    """A number or record company read from the labels that this pressing carries (decision 95): the pressing in the
    photo is ahead of other pressings of the same songs."""
    pr, printed, reasons = d.get("pressing") or {}, ev.get("printed", {}), []
    nums = [n for n in dict.fromkeys([printed.get("catno")] + list(ev.get("numbers") or [])) if n and len(_key(n)) >= 3]
    cats = {_key(catno_core(c)) for c in pr.get("catnos") or []} | {_key(c) for c in pr.get("catnos") or []}
    if "catno" not in by:
        hit = next((n for n in nums if _key(catno_core(n)) in cats or _key(n) in cats), None)
        if hit:
            sc += W_CATNO
            reasons.append(f"catalog number {hit} on this pressing")
    mx = [_key(m) for m in pr.get("matrix") or []]
    hit = next((n for n in nums if len(_key(n)) >= 5 and any(_key(n) in m for m in mx)), None)
    if hit:
        sc += W_CATNO
        reasons.append(f"matrix {hit} as on this pressing")
    if printed.get("label") and any(_company(l) and _company(l) == _company(printed["label"]) for l in pr.get("labels") or []):
        sc += W_ARTIST
        reasons.append(f"label {printed['label']} as on this pressing")
    return sc, reasons


def _score(d, ev, by, known):
    heard = ev.get("heard", [])
    s = rank.score({"id": d["id"], "artist": d["artist"], "title": d["title"], "tracks": d["tracks"]}, heard, ev.get("secs"),
                   owned=known.get(d["id"]) == "confirmed")
    sc, reasons = s["score"], [r for r in s["reasons"] if r != "not in your catalog yet"]
    printed = ev.get("printed", {})
    flip = [h[0] for h in ev.get("flip", []) if h[0]]
    if flip:
        k = sum(any(same(_bare(t["title"]), _bare(x)) for t in d["tracks"]) for x in flip)
        if k:
            sc += W_FLIP * k / len(flip)
            reasons.append(f"{k} of {len(flip)} song{'s' if len(flip) != 1 else ''} from the other side too")
    labels = ev.get("songs", [])
    if labels:
        k = sum(any(same(_bare(t["title"]), _bare(x)) for t in d["tracks"]) for x in labels)
        if k:
            sc += W_LABEL_SONGS * k / len(labels)
            reasons.append(f"{k} of {len(labels)} song{'s' if len(labels) != 1 else ''} on the label{'s' if len(labels) != 1 else ''}")
            if k == len(labels) >= 2 and d.get("kind") in SINGLES and printed.get("kind") in SINGLES:
                sc += W_BOTH_SIDES                             # a single's two sides, both as printed: few records have both
                reasons.append("both sides as on the labels")
    if "catno" in by:
        cats = (d.get("pressing") or {}).get("catnos")
        if not cats or _key(catno_core(printed.get("catno"))) in {_key(catno_core(c)) for c in cats}:
            sc += W_CATNO
            reasons.insert(0, f"catalog number {catno_core(printed.get('catno'))}")
        else:                                                  # the search matches numbers loosely: this one isn't it
            sc += W_CATNO / 2
            reasons.insert(0, f"catalog number like {catno_core(printed.get('catno'))} ({cats[0]})")
    sc, marks = _marks(d, ev, by, sc)
    reasons += marks
    if printed.get("title"):
        tier = title_tier(d["title"], printed["title"])
        if tier:
            sc += W_TITLE if tier == 2 else W_TITLE / 2
            reasons.append("title as printed" if tier == 2 else f'title close to what\'s printed ("{printed["title"]}")')
    if printed.get("artist") and same(main_artist(d["artist"]), main_artist(printed["artist"])):
        sc += W_ARTIST
        reasons.append("artist as printed")
    if printed.get("kind") and d.get("kind") and printed["kind"] != d["kind"]:
        a = lambda k: "an LP" if k == "LP" else f"a {k}"
        sc -= W_KIND
        reasons.append(f"{a(d['kind'])}; what you photographed is {a(printed['kind'])}")
    if d.get("vinyl") is False:
        sc -= W_NOT_VINYL
        reasons.append("no vinyl pressing listed")
    return max(0.0, min(1.0, round(sc, 2))), s["side"], reasons, bool(s["evidence"] or by & {"catno", "title", "songs"})


def run(resolver, ev, known=None, most=MOST):
    """-> (options best first, best ref | None, notes). ev: {"heard": [(title, artist, album, record_id)], "secs",
    "flip": [...], "flip_first", "printed": {artist, title, label, catno, kind}, "songs": [songs printed on labels]}.
    known = {catalog record id: status}: options that are already in the catalog say so."""
    from .service import ref_thumb, ref_url
    known, notes = known or {}, []
    found = gather(resolver, ev, notes)
    order = sorted(found, key=lambda r: min(PRIORITY.index(b) for b in found[r]["by"]))
    songs = songs_of(ev)
    artist = artist_of(ev)
    out, by_id = [], {}
    for ref in order:
        if len(by_id) >= most:
            break
        kind, _ = parse_ref(ref)
        src = resolver.sources.get(source_of(kind))
        try:
            d = src.draft(ref, songs)
        except (SourceError, AttributeError) as e:
            notes.append(str(e))
            continue
        how = found[ref]["by"]
        if artist and artist != VARIOUS and "catno" not in how and not same(main_artist(d["artist"]), main_artist(artist)):
            continue                                           # someone else's record of that name
        if d["id"] in by_id:                                   # the same album by two routes: one option, both reasons
            prev = by_id[d["id"]]
            prev["by"] |= how
            if "catno" in how:
                prev["ref"] = ref                              # the pressing the number names
            continue
        by_id[d["id"]] = {"ref": ref if "catno" in how or kind == "mb-release" else d["id"], "draft": d, "by": set(how)}
    for o in by_id.values():
        d = o["draft"]
        score, side, reasons, evidence = _score(d, ev, o["by"], known)
        if not evidence and score < 0.15:
            continue
        hit = found.get(o["ref"], {}).get("hit") or {}
        thumb = hit.get("thumb") or ref_thumb(d["id"]) or next(iter(d.get("covers") or []), None)
        rid = d["id"] if d["id"] in known else None
        out.append({"ref": o["ref"], "source": d.get("source") or source_of(parse_ref(o["ref"])[0]), "artist": d["artist"],
                    "title": d["title"], **({"year": d["year"]} if d.get("year") else {}), **({"kind": d["kind"]} if d.get("kind") else {}),
                    **({"thumb": thumb} if thumb and thumb.startswith("https://") else {}),
                    **({"url": ref_url(o["ref"])} if ref_url(o["ref"]) else {}),
                    **({"record_id": rid} if rid else {}), **({"side": side} if side else {}),
                    "score": score, "reasons": reasons or ["found by name"], "_vinyl": d.get("vinyl") is not False,
                    "_same": (norm(main_artist(d["artist"])), frozenset(norm(_bare(t["title"])) for t in d["tracks"]))})
    out.sort(key=lambda o: (-o["score"], o["artist"].lower(), o["title"].lower()))
    seen, kept = {}, []
    for o in out:                                              # pressings of one record read alike: list the best one
        k = (norm(main_artist(o["artist"])), norm(o["title"]), o.get("kind"), o["source"])
        if k in seen and "record_id" not in o:
            seen[k]["_more"] = seen[k].get("_more", 0) + 1
            continue
        seen.setdefault(k, o)
        kept.append(o)
    for o in kept:
        n = o.pop("_more", 0)
        if n:
            o["reasons"].append(f"{n} other pressing{'s' if n > 1 else ''} like it")
    out = kept
    best = None
    rivals = [o for o in out[1:] if not out or o["_same"] != out[0]["_same"]]    # another pressing of it is no rival
    if out and out[0]["score"] >= BEST_MIN and out[0]["_vinyl"] and (not rivals or out[0]["score"] - rivals[0]["score"] >= BEST_GAP):
        best = out[0]["ref"]                                   # never a CD-only edition: this is a vinyl library
    for o in out:
        del o["_vinyl"], o["_same"]
    if not out and not notes:
        notes.append("nothing found on " + ", ".join(resolver.lookups) + ": search by name, or paste a link")
    return out, best, notes
