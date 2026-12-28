"""MusicBrainz (+ Cover Art Archive): the default source. Records are keyed by release group (rg:<id>) - the album
whatever the pressing; `release` (mb:<id>) is the pressing whose track list we use."""
from __future__ import annotations

import re
import urllib.parse

from needlestack.catalog.positions import positions
from needlestack.catalog.text import lucene, main_artist, norm, same, title_tier

from . import SourceError

WS = "https://musicbrainz.org/ws/2"
CAA = "https://coverartarchive.org"
RANK = {"Album": 3, "EP": 1, "Single": 0}


def credit(ac):
    return re.sub(r"\s+", " ", "".join(a.get("name", "") + a.get("joinphrase", "") for a in ac or [])).strip()


def is_vinyl(fmt):
    f = (fmt or "").lower()
    return "vinyl" in f or '"' in f


def year_of(date):
    y = (date or "")[:4]
    return y if re.fullmatch(r"[0-9]{4}", y) else None


class MusicBrainz:
    name = "musicbrainz"

    def __init__(self, http):
        self.http = http

    def _ws(self, path, **params):
        return self.http.json(f"{WS}/{path}?" + urllib.parse.urlencode({**params, "fmt": "json"}),
                              headers={"Accept": "application/json"})

    # ---------- search ----------
    def search(self, artist, title, loose=False):
        """Release groups for artist + title, best first (same title, same artist, albums over singles, originals
        over reissues). Empty when nothing plausibly matches. loose (you choose from the list): also titles that
        contain every word asked for ("The Crow" finds "The Crow: Original Motion Picture Soundtrack")."""
        a = main_artist(artist)
        want = set(norm(title).split())

        def score(g):
            yr = int(year_of(g.get("first-release-date")) or 9999)
            return (title_tier(g.get("title"), title), same(main_artist(credit(g.get("artist-credit"))), a),
                    RANK.get(g.get("primary-type"), 1), -yr, g.get("score", 0))

        for query in (f"releasegroup:{lucene(title)} AND artist:{lucene(a)}",
                      f"releasegroup:({norm(title)}) AND artist:{lucene(a)}"):
            res = self._ws("release-group", query=query, limit=25) or {}
            fits = (lambda g: score(g)[1] and (score(g)[0] or want <= set(norm(g.get("title"), keep_paren=True).split()))) if loose \
                else (lambda g: score(g)[0] and score(g)[1])
            ok = sorted((g for g in res.get("release-groups", []) if fits(g)), key=score, reverse=True)
            if ok:
                return [self._hit(g) for g in ok]
        return []

    def artist_albums(self, artist, most=25):
        """The artist's own albums (no compilations, live albums, soundtracks: those reuse recordings), oldest first."""
        a = main_artist(artist)
        res = self._ws("release-group", query=f"artist:{lucene(a)} AND primarytype:album", limit=50) or {}
        groups = [g for g in res.get("release-groups", []) if not g.get("secondary-types")
                  and same(main_artist(credit(g.get("artist-credit"))), a)]
        groups.sort(key=lambda g: year_of(g.get("first-release-date")) or "9999")
        return [self._hit(g) for g in groups[:most]]

    def by_catno(self, catno, artist=""):
        """Releases (pressings) with this catalog number, by the artist when one is given; else the number alone."""
        if not (catno or "").strip():
            return []
        a = main_artist(artist) if artist else ""
        rels = []
        for q in ([f"catno:{lucene(catno)} AND artist:{lucene(a)}"] if a else []) + [f"catno:{lucene(catno)}"]:
            rels = (self._ws("release", query=q, limit=10) or {}).get("releases", [])
            if rels:
                break
        out = []
        for r in rels:
            rg = (r.get("release-group") or {}).get("id")
            out.append({"source": self.name, "ref": f"mb:{r['id']}", "artist": credit(r.get("artist-credit")), "title": r.get("title", ""),
                        "year": year_of(r.get("date")), "type": None, "secondary": [], "exact": None,
                        "thumb": f"{CAA}/release-group/{rg}/front-250" if rg else f"{CAA}/release/{r['id']}/front-250"})
        return out

    def _hit(self, g):
        return {"source": self.name, "ref": f"rg:{g['id']}", "artist": credit(g.get("artist-credit")),
                "title": g["title"], "year": year_of(g.get("first-release-date")), "type": g.get("primary-type"),
                "secondary": g.get("secondary-types") or [], "exact": None}

    # ---------- drafts ----------
    def release_group(self, rgid):
        g = self._ws(f"release-group/{rgid}", inc="artist-credits+genres")
        if g is None:
            raise SourceError(f"musicbrainz: no release group {rgid}")
        return g

    def releases(self, rgid):
        return (self._ws("release", **{"release-group": rgid, "inc": "media recordings", "limit": 100}) or {}).get("releases", [])

    def best_release(self, rels, heard=()):
        """The pressing that best represents the album on vinyl: covers what was heard, vinyl, the most common
        vinyl track count (not a bonus-track reissue, not one disc of two), side-lettered, earliest."""
        cands = []
        for r in rels:
            media = [m for m in r.get("media", []) if m.get("tracks")]
            vin = [m for m in media if is_vinyl(m.get("format"))]
            if vin:
                media = vin                       # a box with CDs + LPs: the LPs are the record
            if media:
                cands.append((r, media, bool(vin)))
        if not cands:
            return None
        count = {}
        for _, media, vin in cands:
            if vin:
                n = sum(len(m["tracks"]) for m in media)
                count[n] = count.get(n, 0) + 1

        def score(x):
            r, media, vin = x
            titles = [t["title"] for m in media for t in m["tracks"]]
            at = [next((i for i, t in enumerate(titles) if same(h, t)), None) for h in heard]
            covers = sum(i is not None for i in at)
            found = [i for i in at if i is not None]
            in_order = sum(b > a for a, b in zip(found, found[1:]))        # heard in this pressing's running order
            lettered = all(re.match(r"[A-Za-z]", t.get("number") or "") for m in media for t in m["tracks"])
            return (covers, in_order, vin, count.get(len(titles), 0), lettered, -int(year_of(r.get("date")) or 9999))

        return max(cands, key=score)

    def draft(self, ref, heard=()):
        """ref: rg:<id> or mb:<release id> (the pressing you own)."""
        kind, mbid = ref.split(":", 1)
        if kind == "mb":
            rel = self._ws(f"release/{mbid}", inc="media recordings release-groups artist-credits")
            if rel is None:
                raise SourceError(f"musicbrainz: no release {mbid}")
            rgid = rel["release-group"]["id"]
            g = self.release_group(rgid)
            chosen = self.best_release([rel]) or (rel, [], False)
        else:
            rgid = mbid
            g = self.release_group(rgid)
            chosen = self.best_release(self.releases(rgid), heard)
        if not chosen or not chosen[1]:
            raise SourceError(f"musicbrainz: no track list for {g.get('title')!r}")
        rel, media, vinyl = chosen
        tracks = positions([{"tracks": [{"number": t.get("number"), "position": t.get("position"), "title": t["title"],
                                         "length_s": round((t.get("length") or (t.get("recording") or {}).get("length")) / 1000, 1)
                                         if (t.get("length") or (t.get("recording") or {}).get("length")) else None}
                                        for t in m["tracks"]]} for m in media])
        single = g.get("primary-type") == "Single"
        genres = [x["name"].title() for x in sorted(g.get("genres") or [], key=lambda x: -x.get("count", 0))][:5]
        return {"source": self.name, "id": f"rg:{rgid}", "release": f"mb:{rel['id']}",
                "artist": credit(g.get("artist-credit")) or credit(rel.get("artist-credit")), "title": g["title"],
                "year": year_of(g.get("first-release-date")), "kind": '7"' if single else "LP", "rpm": 45 if single else 33,
                "tracks": tracks, "vinyl": vinyl, **({"genres": genres} if genres else {}),
                "musicbrainz": f"https://musicbrainz.org/release-group/{rgid}",
                "covers": [f"{CAA}/release/{rel['id']}/front-500", f"{CAA}/release-group/{rgid}/front-500"]}

    def cover(self, draft):
        for url in draft.get("covers", []) if draft.get("source") == self.name else []:
            body = self.http.get(url)
            if body:
                return body
        return None

    # ---------- collections ----------
    def collection(self, cid):
        """Release ids (mb:<id>) in a public MusicBrainz release collection."""
        off = 0
        while True:
            page = self._ws("release", collection=cid, limit=100, offset=off) or {}
            rels = page.get("releases", [])
            yield from (f"mb:{r['id']}" for r in rels)
            off += len(rels)
            if not rels or off >= page.get("release-count", 0):
                return
