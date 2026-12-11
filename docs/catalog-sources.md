# Catalog sources

The catalog asks metadata sources about records. Each source has an adapter in `src/needlestack/catalog/sources/` that
turns the source's data into a **draft**: the record as that source sees it. Drafts are defined by
`catalog.schema.json#/$defs/draft`, and a new source has to produce valid drafts (checked by `check_draft`).

| Source | Name | Gives | Needs |
|---|---|---|---|
| MusicBrainz + Cover Art Archive | `musicbrainz` | release groups, pressings, track lists with lengths, genres, covers, public collections | nothing (the default) |
| Discogs | `discogs` | releases and masters, track lists, genres and styles, images, public collections | nothing for links and collections; `NEEDLESTACK_DISCOGS_TOKEN` for search by name |
| Apple Music, Wikipedia | `apple`, `wikipedia` | not implemented yet: listed in `lookups` they are skipped, with a note | |

## How a record is resolved

You give the catalog a link, an id, or an artist and a title (`addRecord`, or `needlestack add`).

- **Identity** (id, pressing, artist, title, track list) comes from the source that named the record. A link's own
  source always works, whatever the config says: a Discogs link works with the default config. A name goes to the
  sources in `[catalog] lookups`, in order, and the first source that finds it names it.
- **Details** (year, genres, styles, missing track lengths) come from the first source in `lookups` that has them.
- **The cover** comes from the first source in `[catalog] artwork` that has one. It is saved in the catalog's
  `covers/` directory and served by the catalog (`getCover`). The site never links to a source's images directly.
- **Ids:**
  - A MusicBrainz record is `rg:<release group>`: the album, whatever the pressing. Its `release` field is the
    pressing whose track list is used (`mb:<release>`).
  - A Discogs record is `discogs:<release>`. A Discogs master resolves to its main release.
- **Choosing the pressing:** when you link a release group rather than a pressing, the catalog picks one. It prefers
  a pressing that contains the songs you've heard, in the order you heard them. After that it prefers vinyl, then
  the most common vinyl track count (not a bonus-track reissue or one disc of a set), then side-lettered numbering,
  then the earliest date. In a box set that mixes CDs and LPs, only the LPs count.
- **Track positions** are as printed, upper-cased. Discs numbered separately become `disc-track` (`2-3`). A
  position the catalog can't express (sub-tracks such as `A1a`, or blanks) falls back to the track's number on its
  disc.
- **Names:** a match by name is `review` instead of `found` when the title only loosely matches, when no vinyl
  release is listed, or when the match is a compilation from 1990 or later. Links are always trusted.

## Being a good client

- **User-Agent:** every request carries `Needlestack/<version> ( <[catalog] contact> )`. MusicBrainz and Discogs
  require a contact. The default is the project URL; set your own so they can reach you.
- **Rate limits:** requests to one host are at least 1.1 s apart for MusicBrainz and 2.5 s for Discogs; the Cover
  Art Archive has no gap. Responses 429 and 5xx are retried, honouring `Retry-After`. Other errors are not retried.
- **Cache:** responses are cached in the catalog's database for 30 days, 404s included. A Discogs token is sent as
  a header and is never part of a cache key.
- **Offline:** a source that can't answer gives a `SourceError`. The catalog notes it and carries on with the next
  source; a lookup with no answer returns `error` rather than crashing.

## Testing a source

Tests never touch the network. `tests/fakes/http.py` serves `tests/fixtures/sources/` by URL pattern
(`routes.json`) and fails on any URL without a route.

The fixtures are responses in the sources' real shapes, trimmed: some are real responses, some synthetic, as
listed in that directory's README. They cover the cases that broke the prototype:

- discs numbered separately;
- side-long tracks;
- translated Discogs credits ("Joy Division = …");
- side headings;
- box sets that mix CDs and LPs.

A new source needs:

1. fixtures plus routes for it;
2. tests showing its drafts pass `check_draft`;
3. a test showing a resolved record goes into the store;
4. a row in the table above.
