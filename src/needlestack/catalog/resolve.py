"""From "this record" (a link, an id, or artist + title) to a catalog record, using the configured sources in order of
preference ([catalog] lookups for details, [catalog] artwork for covers). Pure apart from the sources' HTTP.

- The record's identity (id, pressing, artist, title, track list) comes from the source that named it: the link's own
  source, or for a name the first source in `lookups` that finds it.
- Every other field (year, genres, styles, missing track lengths) comes from the first source in `lookups` that has it.
- The cover comes from the first source in `artwork` that has one, saved under the catalog's covers directory and
  served by the catalog (covers/<file>). `artwork = []`: no covers are fetched.
- `lookups = []` is offline: no source is asked anything (names, links, details, covers); every call answers at once
  with OFF, and the catalog only knows records you add by hand."""
from __future__ import annotations

import hashlib
from pathlib import Path

import needlestack.contracts as vc
from needlestack import durable

from .http import Http, SourceError
from .sources import parse_ref, ref_of, source_of
from .sources.apple import Apple
from .sources.discogs import Discogs
from .sources.musicbrainz import MusicBrainz
from .sources.wikipedia import Wikipedia
from .text import main_artist, same, title_tier

DETAIL_FIELDS = ("year", "genres", "styles", "genre")
OFF = "lookups are off ([catalog] lookups = []): nothing is looked up"


def offline(cfg):
    """[catalog] lookups = []: no outbound calls at all."""
    return cfg.get("lookups", ["musicbrainz"]) == []


def make_sources(cfg, http, discogs_token=None):
    """Instances of every source the config names (lookups + artwork). Names without an implementation yet are
    reported, not fatal."""
    wanted = list(dict.fromkeys([*cfg.get("lookups", ["musicbrainz"]), *cfg.get("artwork", ["musicbrainz"])]))
    impl = {"musicbrainz": lambda: MusicBrainz(http), "discogs": lambda: Discogs(http, discogs_token),
            "apple": lambda: Apple(http), "wikipedia": lambda: Wikipedia(http, cfg.get("wikipedia_lang", "en"))}
    # every implemented source is available for links (a Discogs link works with the default config); only the
    # configured ones are consulted for names, details and covers
    return {n: f() for n, f in impl.items()}, [n for n in wanted if n not in impl]


def merge(drafts, lookups):
    """drafts: {source name: draft}; the first in `drafts` order is the identity. -> one draft."""
    if not drafts:
        raise ValueError("nothing to merge")
    names = list(drafts)
    primary = drafts[names[0]]
    order = [n for n in lookups if n in drafts] + [n for n in names if n not in lookups]
    out = {k: v for k, v in primary.items() if k not in DETAIL_FIELDS}
    out["tracks"] = [dict(t) for t in primary["tracks"]]
    for f in DETAIL_FIELDS:
        v = next((drafts[n][f] for n in order if drafts[n].get(f)), None)
        if v:
            out[f] = v
    for n in order:                                        # fill missing lengths by title
        for t in out["tracks"]:
            if not t.get("len"):
                o = next((x for x in drafts[n]["tracks"] if same(x["title"], t["title"]) and x.get("len")), None)
                if o:
                    t["len"] = o["len"]
    out["musicbrainz"] = next((d["musicbrainz"] for d in drafts.values() if d.get("musicbrainz")), None)
    out["sources"] = names
    return out


def review_reason(hit, draft, title):
    """Why a match by NAME shouldn't be added unattended (None = looks safe). Links are always trusted."""
    if not draft.get("vinyl"):
        return "no vinyl release listed (likely a CD/digital-era edition)"
    yr = int(hit.get("year") or 0)
    if "Compilation" in (hit.get("secondary") or []) and yr >= 1990:
        return f"compilation dated {yr}"
    if title_tier(hit["title"], title) < 2:
        return f'title only loosely matches ("{hit["title"]}")'
    return None


def cover_file(record_id, body):
    ext = ".png" if body[:8] == b"\x89PNG\r\n\x1a\n" else ".webp" if body[8:12] == b"WEBP" else ".jpg"
    return hashlib.sha1(record_id.encode()).hexdigest()[:12] + ext


class Resolver:
    def __init__(self, cfg, http=None, store=None, covers_dir=None, discogs_token=None, transport=None):
        self.cfg = cfg
        kw = {"transport": transport} if transport else {}
        self.http = http or Http(cfg.get("contact", "https://github.com/se7enmilgram/needlestack"), store, **kw)
        self.sources, self.unavailable = make_sources(cfg, self.http, discogs_token)
        self.covers_dir = Path(covers_dir) if covers_dir else None
        self.offline = offline(cfg)
        if self.offline:
            self.http.offline = OFF                    # belt and braces: the HTTP client refuses to send anything

    @property
    def lookups(self):
        """The sources asked about names and details, in order; [] when offline. A list naming no source this
        version has falls back to MusicBrainz."""
        if self.offline:
            return []
        return [n for n in self.cfg.get("lookups", ["musicbrainz"]) if n in self.sources] or ["musicbrainz"]

    @property
    def artwork(self):
        return [] if self.offline else [n for n in self.cfg.get("artwork", ["musicbrainz"]) if n in self.sources]

    def _off(self, choice):
        status = "notfound" if "artist" in choice else "error"
        return {"status": status, "draft": None, "cover": None, "reason": None if status == "notfound" else OFF, "notes": [OFF]}

    def find(self, artist, title):
        """Name search across `lookups` in order: (source, [hits]) from the first source with any, else (None, [])."""
        notes = []
        for n in self.lookups:
            src = self.sources[n]
            try:
                hits = src.search(artist, title)
            except SourceError as e:
                notes.append(str(e))
                continue
            if hits:
                return n, hits, notes
        return None, [], notes

    def resolve(self, choice, heard=()):
        """choice: {"url"} | {"musicbrainz"} | {"discogs"} | {"artist", "title"} (api#/$defs/add_record).
        -> {"status": found | review | notfound | error, "draft", "cover", "reason", "notes"}. Offline: a name is
        notfound and a link an error (OFF), at once."""
        if self.offline:
            return self._off(choice)
        notes = [f"{n}: not available yet" for n in self.unavailable]
        hit, review = None, None
        try:
            if "artist" in choice:
                name, hits, more = self.find(choice["artist"], choice["title"])
                notes += more
                if not hits:
                    return {"status": "notfound", "draft": None, "cover": None, "reason": None, "notes": notes}
                hit, primary_name, ref = hits[0], name, hits[0]["ref"]
            else:
                raw = choice.get("ref") or choice.get("url") or choice.get("musicbrainz") or f"discogs:{choice['discogs']}"
                kind, rid = parse_ref(raw)
                primary_name = source_of(kind)
                ref = ref_of(kind, rid)
            primary = self.sources[primary_name].draft(ref, heard)
            if hit and not same(main_artist(primary["artist"]), main_artist(choice["artist"])):
                alt = next((h for h in hits[1:] if h["source"] == primary_name), None)
                if alt is None:
                    return {"status": "notfound", "draft": None, "cover": None, "reason": None, "notes": notes}
                hit, primary = alt, self.sources[primary_name].draft(alt["ref"], heard)
        except SourceError as e:
            return {"status": "error", "draft": None, "cover": None, "reason": str(e), "notes": notes}
        drafts = {primary_name: primary}
        for n in [*self.lookups, *self.artwork]:                     # details + artwork from the other sources
            if n in drafts or n not in self.sources:
                continue
            try:
                d = self._match(self.sources[n], primary, heard)
            except SourceError as e:
                notes.append(str(e))
                continue
            if d:
                drafts[n] = d
        merged = merge(drafts, self.lookups)
        if hit:
            review = review_reason(hit, primary, choice["title"])
        cover = self._cover(merged["id"], drafts, notes)
        return {"status": "review" if review else "found", "draft": merged, "cover": cover, "reason": review, "notes": notes}

    def release_with(self, artist, titles, single=False):
        """The record carrying every one of `titles`, from a source that searches by track (Discogs), when it is in
        `lookups`. -> (resolve() result | None, apart); apart = those songs are on different records."""
        if "discogs" not in self.lookups:
            return None, False
        try:
            ref, apart = self.sources["discogs"].release_with(artist, titles, single=single)
        except SourceError:
            return None, False
        if not ref:
            return None, apart
        res = self.resolve({"ref": ref}, heard=titles)
        return (res if res["status"] == "found" else None), False

    def albums_with(self, artist, titles, most=12):
        """The artist's MusicBrainz album carrying the most of `titles` in order (all of them wins at once), as a
        resolve() result; None when none carries more than one. Recordings shared with a compilation are the case:
        the recognizer names the compilation, the run of songs names the album."""
        from .commit import positions as pos_of
        mb = self.sources.get("musicbrainz")
        if mb is None or "musicbrainz" not in self.lookups:
            return None
        try:
            groups = mb.artist_albums(artist, most)
        except SourceError:
            return None
        best = None
        for g in groups:
            try:
                d = mb.draft(g["ref"], titles)
            except SourceError:
                continue
            n = in_order(pos_of(d["tracks"], titles))
            if n > 1 and (best is None or n > best[0]):
                best = (n, g["ref"])
            if n == len(titles):
                break
        if best is None:
            return None
        res = self.resolve({"ref": best[1]}, heard=titles)
        return res if res["status"] == "found" else None

    def _match(self, src, primary, heard):
        artist = main_artist(primary["artist"])
        for h in src.search(primary["artist"], primary["title"]):
            if title_tier(h["title"], primary["title"]) == 2 and same(main_artist(h["artist"]), artist):
                d = src.draft(h["ref"], heard)
                if same(main_artist(d["artist"]), artist):         # e.g. a tribute album of the same name
                    return d
        return None

    def _cover(self, rid, drafts, notes):
        if self.covers_dir is None:
            return None
        for n in self.artwork:
            if n not in drafts:
                continue
            try:
                body = self.sources[n].cover(drafts[n])
            except SourceError as e:
                notes.append(str(e))
                continue
            if body:
                f = cover_file(rid, body)
                self.covers_dir.mkdir(parents=True, exist_ok=True)
                durable.write_bytes(self.covers_dir / f, body)
                return f"covers/{f}"
        return None


def in_order(idx):
    """How many heard songs a record carries in its running order: the longest increasing run of their positions."""
    best = []
    for i in (x for x in idx if x is not None):          # patience-sorting LIS: songs are few
        import bisect
        k = bisect.bisect_left(best, i)
        best[k:k + 1] = [i]
    return len(best)


def to_record(res, **overrides):
    """A resolve() result -> a store record (catalog-checked when added)."""
    d = res["draft"]
    rec = {k: d[k] for k in ("id", "release", "artist", "title", "year", "kind", "rpm", "tracks", "musicbrainz") if k in d}
    rec |= {k: d[k] for k in ("genres", "styles", "genre") if d.get(k)}
    rec["cover"] = res.get("cover")
    if rec.get("genres") and not rec.get("genre"):
        rec["genre"] = rec["genres"][0]
    return rec | overrides


def check_draft(d):
    """Source adapters' output contract (strict): drafts are what plugins must produce."""
    vc.validate("catalog#/$defs/draft", {k: v for k, v in d.items() if k != "sources"})
