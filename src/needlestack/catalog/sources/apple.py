"""Apple Music via the public iTunes Search API (no key). Digital editions only, so Apple is mostly useful for
details and artwork; a record named by Apple has letterless track numbers per disc. Records from Apple are keyed
apple:<collection id>."""
from __future__ import annotations

import re
import urllib.parse

from needlestack.catalog.positions import positions
from needlestack.catalog.text import main_artist, norm, same, title_tier

from . import SourceError

API = "https://itunes.apple.com"
EDITION = re.compile(r"\s*[\(\[][^\)\]]*\b(remaster\w*|digital master|deluxe|expanded|collector'?s|anniversary|edition|"
                     r"bonus|version|mono|stereo)\b[^\)\]]*[\)\]]", re.I)
FEAT = re.compile(r"\s*[\(\[](feat\.?|featuring|with) [^\)\]]*[\)\]]", re.I)
SINGLE = re.compile(r"\s+-\s+(single|ep)$", re.I)


def clean(title):
    """'Unknown Pleasures (2019 Digital Master)' -> 'Unknown Pleasures'; 'Triumph - Single' -> 'Triumph'; 'Tearz (feat. RZA)' ->
    'Tearz'. Keeps '(36 Chambers)', '(Live)', '(Radio Edit)' and other parts of the real title."""
    t = FEAT.sub("", SINGLE.sub("", title or ""))
    while True:
        t2 = EDITION.sub("", t)
        if t2 == t:
            return t.strip()
        t = t2


class Apple:
    name = "apple"

    def __init__(self, http, country=None):
        self.http, self.country = http, country

    def _get(self, path, **params):
        if self.country:
            params["country"] = self.country
        return self.http.json(f"{API}/{path}?" + urllib.parse.urlencode(params))

    def search(self, artist, title):
        """Albums for artist + title. Among editions of the same album the one with the fewest tracks wins:
        the plain album rather than the collector's edition with a bonus disc."""
        res = self._get("search", term=f"{main_artist(artist)} {title}", entity="album", limit=25) or {}
        a = main_artist(artist)
        hits = [r for r in res.get("results", []) if r.get("collectionId") and same(main_artist(r.get("artistName")), a)
                and title_tier(clean(r.get("collectionName")), title)]
        hits.sort(key=lambda r: (-title_tier(clean(r["collectionName"]), title), bool(SINGLE.search(r["collectionName"])),
                                 r.get("trackCount") or 0 if (r.get("trackCount") or 0) >= 3 else 999))
        return [{"source": self.name, "ref": f"apple:{r['collectionId']}", "artist": r.get("artistName"),
                 "title": clean(r["collectionName"]), "year": (r.get("releaseDate") or "")[:4] or None,
                 "type": "Single" if SINGLE.search(r["collectionName"]) else "Album", "secondary": [], "exact": None}
                for r in hits]

    def draft(self, ref, heard=()):
        cid = ref.split(":", 1)[1]
        res = self._get("lookup", id=cid, entity="song") or {}
        album = next((r for r in res.get("results", []) if r.get("wrapperType") == "collection"), None)
        if album is None:
            raise SourceError(f"apple: no album {cid}")
        songs = sorted((r for r in res["results"] if r.get("wrapperType") == "track"),
                       key=lambda s: (s.get("discNumber", 1), s.get("trackNumber", 0)))
        if not songs:
            raise SourceError(f"apple: album {cid} has no tracks")
        discs = {}
        for s in songs:
            discs.setdefault(s.get("discNumber", 1), []).append(
                {"number": str(s.get("trackNumber") or ""), "position": s.get("trackNumber"), "title": clean(s["trackName"]),
                 "length_s": round(s["trackTimeMillis"] / 1000, 1) if s.get("trackTimeMillis") else None})
        single = bool(SINGLE.search(album.get("collectionName", ""))) and " - EP" not in album["collectionName"]
        art = album.get("artworkUrl100") or ""
        return {"source": self.name, "id": f"apple:{cid}", "artist": album.get("artistName"),
                "title": clean(album["collectionName"]), "year": (album.get("releaseDate") or "")[:4] or None,
                "kind": '7"' if single else "LP", "rpm": 45 if single else 33,
                "tracks": positions([{"tracks": discs[d]} for d in sorted(discs)]), "vinyl": False,
                **({"genres": [album["primaryGenreName"]]} if album.get("primaryGenreName") else {}),
                "musicbrainz": None, **({"url": album["collectionViewUrl"]} if album.get("collectionViewUrl") else {}),
                "covers": [art.replace("100x100bb", "600x600bb")] if art else []}

    def cover(self, draft):
        for url in draft.get("covers", []) if draft.get("source") == self.name else []:
            body = self.http.get(url)
            if body:
                return body
        return None
