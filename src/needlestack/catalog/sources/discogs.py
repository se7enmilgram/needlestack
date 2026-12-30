"""Discogs: releases, masters, search and public collections. Discogs refuses anonymous API requests (checked
2026-12-11: HTTP 401 "You must authenticate"), so every call needs a personal access token in NEEDLESTACK_DISCOGS_TOKEN
(free: discogs.com -> Settings -> Developers -> Generate new token). Without one this source answers with that
instruction and makes no request. Records from Discogs are keyed discogs:<release id>."""
from __future__ import annotations

import re
import urllib.parse

from needlestack.catalog.positions import positions
from needlestack.catalog.text import main_artist, same

from . import SourceError

API = "https://api.discogs.com"
NEEDS_TOKEN = ("discogs: needs a personal access token in NEEDLESTACK_DISCOGS_TOKEN "
               "(discogs.com -> Settings -> Developers -> Generate new token)")


def artist_name(artists):
    """Discogs artist credits -> one name: drops the "(2)" disambiguation suffix and the "=" translation
    duplicate ("Joy Division = ジョイ・ディヴィジョン")."""
    out, skip = "", False
    for a in artists or []:
        name = re.sub(r"\s+\(\d+\)$", "", a.get("anv") or a.get("name", ""))
        if not skip:
            out += name
        join = (a.get("join") or "").strip()
        skip = skip or join == "="
        if not skip and join:
            out += f" {join} " if join not in (",",) else ", "
    return re.sub(r"\s+", " ", out).strip()


def title_of(t):
    return (t or "").split(" = ")[0].strip()


def seconds(d):
    d = (d or "").strip()
    if not re.fullmatch(r"\d+(:\d{1,2}){1,2}", d):
        return None
    s = 0
    for part in d.split(":"):
        s = s * 60 + int(part)
    return float(s) or None


def kind_of(formats):
    desc = " ".join(" ".join(f.get("descriptions") or []) + " " + (f.get("text") or "") for f in formats or [])
    for k in ('7"', '10"', '12"'):
        if k in desc and "LP" not in desc:
            return k
    return "LP"


def pressing_of(d):
    """What tells one pressing from another: its labels' names and catalog numbers, and its matrix / runout text."""
    labels = d.get("labels") or []
    return {"labels": [l["name"] for l in labels if l.get("name")][:6],
            "catnos": [l["catno"] for l in labels if l.get("catno") and l["catno"].lower() != "none"][:6],
            "matrix": [i["value"] for i in d.get("identifiers") or []
                       if i.get("value") and "matrix" in (i.get("type") or "").lower()][:12]}


class Discogs:
    name = "discogs"

    def __init__(self, http, token=None):
        self.http, self.token = http, token or None

    def _get(self, path, **params):
        if not self.token:
            raise SourceError(NEEDS_TOKEN)
        url = f"{API}/{path}" + ("?" + urllib.parse.urlencode(params) if params else "")
        hdrs = {"Accept": "application/vnd.discogs.v2.discogs+json", "Authorization": f"Discogs token={self.token}"}
        return self.http.json(url, headers=hdrs, cache_key=url)           # the token is never part of the key

    def search(self, artist, title):
        if not self.token:
            return []                                     # by name: quietly skip, the next source in lookups answers
        if artist.strip().lower() in ("various artists", "various"):
            artist = "Various"                                # Discogs credits compilations to "Various"
        res = self._get("database/search", type="master", artist=artist, release_title=title, per_page=10) or {}
        return [{"source": self.name, "ref": f"discogs-master:{r['id']}", "artist": r.get("title", "").split(" - ")[0],
                 "title": r.get("title", "").split(" - ", 1)[-1], "year": str(r["year"]) if r.get("year") else None,
                 "type": "Album", "secondary": [], "exact": None, "thumb": r.get("thumb") or None} for r in res.get("results", [])]

    def by_catno(self, catno, artist=""):
        """Releases with this catalog number (the pressing itself), by the artist when one is given; when nothing is,
        the number alone (the artist may have been misread)."""
        if not self.token or not (catno or "").strip():
            return []
        if artist.strip().lower() in ("various artists", "various"):
            artist = "Various"
        res = {}
        for who in ([artist] if artist else []) + [""]:
            res = self._get("database/search", type="release", catno=catno, **({"artist": who} if who else {}), per_page=10) or {}
            if res.get("results"):
                break
        return [{"source": self.name, "ref": f"discogs:{r['id']}", "artist": r.get("title", "").split(" - ")[0],
                 "title": r.get("title", "").split(" - ", 1)[-1], "year": str(r["year"]) if r.get("year") else None,
                 "type": None, "secondary": [], "exact": None, "thumb": r.get("thumb") or None, "catno": r.get("catno")}
                for r in res.get("results", []) if r.get("type", "release") == "release"]

    def release_with(self, artist, titles, single=False, per_page=50, fetch=6):
        """The vinyl release carrying every one of `titles` (both sides of a single, or one song) -> (ref | None, apart).

        Each title is searched by track; releases that every search found are tried first: the first page for an A
        side is mostly pressings with other B sides. `single`: only 7"/10"/12" releases of at most 4 tracks (a
        compilation LP with both songs is not the single). `apart`: every title was found, the result lists were
        complete, and no release has them all: they are different records (decision 50)."""
        if not self.token or not titles:
            return None, False
        lists, complete = [], True
        for t in titles:
            bare = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", t).strip() or t
            d = self._get("database/search", type="release", format="Vinyl", artist=artist, track=bare,
                          per_page=per_page) or {}
            if not d.get("results"):                    # the artist field is strict ("With the DeLons", "*"): the
                d = self._get("database/search", type="release", format="Vinyl", q=f"{artist} {bare}",  # free text isn't
                              per_page=per_page) or {}
            lists.append([r["id"] for r in d.get("results", [])])
            complete = complete and (d.get("pagination") or {}).get("items", 0) <= per_page
        common = [i for i in lists[0] if all(i in rest for rest in lists[1:])]
        both = []
        if len(titles) >= 2 and len(common) < fetch:           # free text with every song ranks the single above the
            bare = [re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", t).strip() or t for t in titles]   # compilations
            d = self._get("database/search", type="release", format="Vinyl", q=" ".join([artist] + bare),
                          per_page=10) or {}
            both = [r["id"] for r in d.get("results", [])]
        for rid in list(dict.fromkeys(common + both + [i for ids in lists for i in ids]))[:fetch]:
            try:
                d = self.draft(f"discogs:{rid}")
            except SourceError:
                continue
            if single and (d["kind"] == "LP" or len(d["tracks"]) > 4):
                continue
            if same(main_artist(d["artist"]), main_artist(artist)) and \
                    all(any(same(t["title"], x) for t in d["tracks"]) for x in titles):
                return f"discogs:{rid}", False
        return None, len(titles) > 1 and complete and all(lists) and not common

    def release(self, rid):
        d = self._get(f"releases/{rid}")
        if d is None:
            raise SourceError(f"discogs: no release {rid}")
        return d

    def draft(self, ref, heard=()):
        kind, did = ref.split(":", 1)
        if kind == "discogs-master":
            m = self._get(f"masters/{did}")
            if not m or not m.get("main_release"):
                raise SourceError(f"discogs: no master {did}")
            did = str(m["main_release"])
        d = self.release(did)
        tracks = []
        for t in d.get("tracklist", []):
            if t.get("type_") == "track":
                tracks.append(t)
            elif t.get("type_") == "index":                                # a medley / suite: one groove, one track
                subs = t.get("sub_tracks") or []
                tracks.append({**t, "position": t.get("position") or (subs[0].get("position") if subs else "")})
        if not tracks:
            raise SourceError(f"discogs: release {did} has no tracks")
        if not any(seconds(t.get("duration")) for t in tracks) and d.get("master_id"):
            main = (self._get(f"masters/{d['master_id']}") or {}).get("main_release")     # pressings often omit lengths
            if main and str(main) != did:
                lens = {t.get("title"): seconds(t.get("duration")) for t in self.release(main).get("tracklist", [])}
                tracks = [{**t, "duration": None, "_len": lens.get(t.get("title"))} for t in tracks]
        rows = positions([{"tracks": [{"number": t.get("position"), "position": i, "title": t["title"],
                                       "length_s": t.get("_len") or seconds(t.get("duration"))}
                                      for i, t in enumerate(tracks, 1)]}])
        k = kind_of(d.get("formats"))
        imgs = sorted(d.get("images") or [], key=lambda i: i.get("type") != "primary")
        return {"source": self.name, "id": f"discogs:{did}", "release": f"discogs:{did}",
                "artist": artist_name(d.get("artists")), "title": title_of(d.get("title")),
                "year": str(d["year"]) if d.get("year") else None, "kind": k, "rpm": 45 if k == '7"' else 33,
                "tracks": rows, "vinyl": any(f.get("name") == "Vinyl" for f in d.get("formats") or []),
                **({"genres": d["genres"]} if d.get("genres") else {}), **({"styles": d["styles"]} if d.get("styles") else {}),
                "musicbrainz": None, "url": f"https://www.discogs.com/release/{did}",
                "pressing": pressing_of(d),
                "covers": [i["uri"] for i in imgs if i.get("uri")]}

    def cover(self, draft):
        for url in draft.get("covers", []) if draft.get("source") == self.name else []:
            body = self.http.get(url)
            if body:
                return body
        return None

    def collection(self, username):
        """Release refs (discogs:<id>) in a user's public collection (folder 0 = all)."""
        page = 1
        while True:
            d = self._get(f"users/{username}/collection/folders/0/releases", per_page=100, page=page)
            if d is None:
                raise SourceError(f"discogs: no public collection for {username}")
            yield from (f"discogs:{r['id']}" for r in d.get("releases", []))
            if page >= (d.get("pagination") or {}).get("pages", 1):
                return
            page += 1
