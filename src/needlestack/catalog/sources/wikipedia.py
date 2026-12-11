"""Wikipedia (MediaWiki API, no key): album articles' {{Infobox album}} and {{Track listing}} templates.
Side headlines ("Side one", "Side B") give side letters; other blocks (discs) are numbered per block. Records from
Wikipedia are keyed wikipedia:<lang>:<page id>. Covers are the article's lead image."""
from __future__ import annotations

import re
import urllib.parse

from needlestack.catalog.positions import positions
from needlestack.catalog.text import main_artist, same, title_tier

from . import SourceError

SIDES = {"one": "A", "a": "A", "1": "A", "two": "B", "b": "B", "2": "B", "three": "C", "c": "C", "3": "C",
         "four": "D", "d": "D", "4": "D", "five": "E", "e": "E", "5": "E", "six": "F", "f": "F", "6": "F"}
LINK = re.compile(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]")


def plain(s):
    """Wikitext -> text: links, bold/italics, refs, comments and templates removed."""
    s = re.sub(r"<!--.*?-->|<ref[^>]*/>|<ref[^>]*>.*?</ref>", "", s or "", flags=re.S)
    s = LINK.sub(r"\1", s)
    s = re.sub(r"\{\{[^{}]*\}\}", "", s)
    return re.sub(r"'{2,}", "", s).strip().strip('"').strip()


def template(text, name):
    """The body of the first {{name ...}} template (nested templates included)."""
    m = re.search(r"\{\{\s*" + name + r"\b", text, re.I)
    if not m:
        return None
    depth, i = 0, m.start()
    while i < len(text):
        if text.startswith("{{", i):
            depth, i = depth + 1, i + 2
        elif text.startswith("}}", i):
            depth, i = depth - 1, i + 2
            if depth == 0:
                return text[m.end():i - 2]
        else:
            i += 1
    return None


def field(body, key):
    m = re.search(r"\n\s*\|\s*" + key + r"\s*=(.*?)(?=\n\s*\||\Z)", body or "", re.S | re.I)
    return m.group(1).strip() if m else None


def tracklists(text):
    """[{"side": "A" | None, "tracks": [(n, title, seconds | None)]}] from every {{Track listing}}."""
    out, rest = [], text
    while True:
        m = re.search(r"\{\{\s*track ?listing\b", rest, re.I)
        if not m:
            return out
        body = template(rest[m.start():], r"track ?listing")
        rest = rest[m.start() + 2:]
        if body is None:
            continue
        head = plain(field(body, "headline") or "")
        sm = re.search(r"\bside\s+(one|two|three|four|five|six|[a-f]|[1-6])\b", head, re.I)
        side = SIDES.get(sm.group(1).lower()) if sm else None
        tracks = []
        for n, t in re.findall(r"\n\s*\|\s*title(\d+)\s*=\s*([^\n]+)", "\n" + body):
            ln = field(body, f"length{n}") or ""
            lm = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{2})", ln.strip())
            secs = float(int(lm.group(1) or 0) * 3600 + int(lm.group(2)) * 60 + int(lm.group(3))) if lm else None
            tracks.append((int(n), plain(t), secs))
        if tracks:
            out.append({"side": side, "tracks": sorted(tracks)})


class Wikipedia:
    name = "wikipedia"

    def __init__(self, http, lang="en"):
        self.http, self.lang = http, lang

    def _api(self, lang, **params):
        return self.http.json(f"https://{lang}.wikipedia.org/w/api.php?" +
                              urllib.parse.urlencode({**params, "format": "json", "formatversion": 2}))

    def search(self, artist, title):
        res = self._api(self.lang, action="query", list="search", srsearch=f'"{title}" "{main_artist(artist)}" album',
                        srlimit=5) or {}
        hits = []
        for h in (res.get("query") or {}).get("search", []):
            name = re.sub(r"\s*\([^)]*\balbum\)$", "", h["title"])
            if title_tier(name, title):
                hits.append({"source": self.name, "ref": f"wikipedia:{self.lang}:{h['pageid']}", "artist": artist,
                             "title": name, "year": None, "type": "Album", "secondary": [], "exact": None})
        return hits

    def _page(self, ref):
        _, lang, key = ref.split(":", 2)
        args = {"pageid": key} if key.isdigit() else {"page": urllib.parse.unquote(key).replace("_", " ")}
        p = (self._api(lang, action="parse", prop="wikitext", redirects=1, **args) or {}).get("parse")
        if not p:
            raise SourceError(f"wikipedia: no article {key}")
        return lang, p

    def draft(self, ref, heard=()):
        """ref: wikipedia:<lang>:<page id> or wikipedia:<lang>:<Title_of_article>."""
        lang, p = self._page(ref)
        text = p.get("wikitext") or ""
        box = template(text, r"infobox album")
        if box is None:
            raise SourceError(f"wikipedia: {p.get('title')!r} is not an album article")
        artist = plain(field(box, "artist") or "")
        name = plain(field(box, "name") or "") or re.sub(r"\s*\([^)]*\)$", "", p.get("title", ""))
        blocks = tracklists(text)
        if not blocks:
            raise SourceError(f"wikipedia: no track listing in {p.get('title')!r}")
        # a side restarts at 1 even when the article numbers straight through the album (title4 on side two = B1)
        media = [{"tracks": [{"number": f"{b['side']}{i}" if b["side"] else str(n), "position": i, "title": t,
                              "length_s": s} for i, (n, t, s) in enumerate(b["tracks"], 1)]} for b in blocks]
        if all(b["side"] for b in blocks):
            media = [{"tracks": [t for m in media for t in m["tracks"]]}]     # side letters are unique already
        yr = re.search(r"\b(1[89]\d\d|20\d\d)\b", field(box, "released") or "")
        genres = [g for g in (LINK.findall(field(box, "genre") or "") or
                              [x for x in re.split(r"[,\n*]+", plain(field(box, "genre") or "")) if x.strip()]) if g.strip()]
        kind = field(box, "type") or ""
        single = "single" in kind.lower()
        return {"source": self.name, "id": f"wikipedia:{lang}:{p['pageid']}", "artist": artist or "Unknown",
                "title": name, "year": yr.group(1) if yr else None, "kind": '7"' if single else "LP",
                "rpm": 45 if single else 33, "tracks": positions(media), "vinyl": True,
                **({"genres": [g.strip()[:1].upper() + g.strip()[1:] for g in genres][:5]} if genres else {}),
                "musicbrainz": None, "url": f"https://{lang}.wikipedia.org/?curid={p['pageid']}",
                "covers": []}

    def matches(self, draft, artist):
        return same(main_artist(draft["artist"]), main_artist(artist))

    def cover(self, draft):
        if draft.get("source") != self.name:
            return None
        lang, pid = draft["id"].split(":")[1], draft["id"].split(":")[2]
        res = self._api(lang, action="query", prop="pageimages", pageids=pid, piprop="thumbnail", pithumbsize=500) or {}
        pages = (res.get("query") or {}).get("pages") or []
        src = ((pages[0] if pages else {}).get("thumbnail") or {}).get("source")
        return self.http.get(src) if src else None
