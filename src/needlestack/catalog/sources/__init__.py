"""Metadata sources for the catalog. Each turns a source's own data into **drafts** (catalog.schema.json#/$defs/draft):
a record as that source sees it - identity, track list, year, genres, cover candidates. The resolver merges drafts
from the configured sources in order of preference; the store checks the result against the catalog contract.

A source is any object with `name` and some of: search(artist, title) -> [hit], draft(ref, heard=()) -> draft,
cover(draft) -> bytes | None, collection(ref) -> iterator of refs. See docs/catalog-sources.md."""
from __future__ import annotations

import re

from needlestack.catalog.http import SourceError

UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"

_REFS = [
    (re.compile(rf"^https://(?:www\.)?musicbrainz\.org/release-group/({UUID})"), "mb-rg"),
    (re.compile(rf"^https://(?:www\.)?musicbrainz\.org/release/({UUID})"), "mb-release"),
    (re.compile(r"^https://(?:www\.)?discogs\.com/(?:[a-z]{2}/)?release/([0-9]+)"), "discogs-release"),
    (re.compile(r"^https://(?:www\.)?discogs\.com/(?:[a-z]{2}/)?master/([0-9]+)"), "discogs-master"),
    (re.compile(rf"^(?:rg:|mb-rg:)({UUID})$"), "mb-rg"),
    (re.compile(rf"^(?:mb:|mb-release:)({UUID})$"), "mb-release"),
    (re.compile(r"^(?:discogs:|discogs-release:)([0-9]+)$"), "discogs-release"),
    (re.compile(r"^discogs-master:([0-9]+)$"), "discogs-master"),
]


def parse_ref(s):
    """A link or id -> (kind, id): kind is mb-rg | mb-release | discogs-release | discogs-master.
    A bare MusicBrainz id is taken as a release group (what the catalog keys on). ValueError if unrecognised."""
    s = (s or "").strip()
    if re.fullmatch(UUID, s):
        return "mb-rg", s
    for rx, kind in _REFS:
        m = rx.match(s)
        if m:
            return kind, m.group(1)
    raise ValueError(f"not a MusicBrainz or Discogs link/id: {s!r}")


def source_of(kind):
    return "musicbrainz" if kind.startswith("mb-") else "discogs"


__all__ = ["SourceError", "parse_ref", "source_of", "UUID"]
