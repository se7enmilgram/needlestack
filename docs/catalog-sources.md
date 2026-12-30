# Catalog sources

The catalog asks metadata sources about records. Each source has an adapter in `src/needlestack/catalog/sources/` that
turns the source's data into a **draft**: the record as that source sees it. Drafts are defined by
`catalog.schema.json#/$defs/draft`, and a new source has to produce valid drafts (checked by `check_draft`).

| Source | Name | Gives | Needs |
|---|---|---|---|
| MusicBrainz + Cover Art Archive | `musicbrainz` | release groups, pressings, track lists with lengths, genres, covers, public collections | nothing (the default) |
| Discogs | `discogs` | releases and masters, track lists, genres and styles, images, public collections | `NEEDLESTACK_DISCOGS_TOKEN`, a free personal access token (discogs.com → Settings → Developers). Discogs refuses anonymous requests. Without a token, Discogs links and imports fail with that instruction and searches by name skip Discogs. |
| Apple Music (iTunes Search API) | `apple` | albums, track lengths, a genre, artwork (600 px); digital editions only, so a match by name is always `review` | nothing |
| Wikipedia (MediaWiki API) | `wikipedia` | album articles: track listings by side with lengths, release year, genres, the lead image as cover | nothing; `[catalog] wikipedia_lang` (default `en`) for searches |

Any other name in `lookups` or `artwork` is skipped, with a note.

## How a record is resolved

You give the catalog a link, an id, or an artist and a title (`addRecord`, or `needlestack add`).

- **Identity** (id, pressing, artist, title, track list) comes from the source that named the record. A link's own
  source is used whatever the config says: a Discogs link works with the default config, given a token. A name goes to the
  sources in `[catalog] lookups`, in order, and the first source that finds it names it.
- **Details** (year, genres, styles, missing track lengths) come from the first source in `lookups` that has them.
- **The cover** comes from the first source in `[catalog] artwork` that has one. It is saved in the catalog's
  `covers/` directory and served by the catalog (`getCover`). The site never links to a source's images directly.
- **Ids:**
  - A MusicBrainz record is `rg:<release group>`: the album, whatever the pressing. Its `release` field is the
    pressing whose track list is used (`mb:<release>`).
  - A Discogs record is `discogs:<release>`. A Discogs master resolves to its main release.
  - An Apple record is `apple:<album id>`; a Wikipedia record is `wikipedia:<lang>:<page id>`.
- **Apple:** among editions of an album, the one with the fewest tracks wins: the plain album, not the collector's
  edition with a bonus disc. Edition tags ("[2020 Digital Master]", "(Deluxe)") and "(feat. ...)" credits are
  removed; "(Live)", "(Radio Edit)" and parts of the real title such as "(36 Chambers)" stay.
- **Wikipedia:** an article counts only if it has `{{Infobox album}}` and the infobox artist matches, which rules
  out tribute albums of the same name. "Side one" headlines become side letters and every side restarts at 1, even
  when the article numbers straight through the album. Other blocks (discs) are numbered per block.
- **Choosing the pressing:** when you link a release group rather than a pressing, the catalog picks one. It prefers
  a pressing that contains the songs you've heard, in the order you heard them. After that it prefers vinyl, then
  the most common vinyl track count (not a bonus-track reissue or one disc of a set), then side-lettered numbering,
  then the earliest date. In a box set that mixes CDs and LPs, only the LPs count.
- **Track positions** are as printed, upper-cased. Discs numbered separately become `disc-track` (`2-3`). A
  position the catalog can't express (sub-tracks such as `A1a`, or blanks) falls back to the track's number on its
  disc.
- **By song (Discogs):** with `discogs` in `lookups`, a song the name search can't place is looked up by track: a
  one-song side becomes a candidate for the release carrying it (never added unattended), and a single heard on both
  sides that MusicBrainz doesn't have is the 7" carrying **both** songs, which also gives each side's letter. When
  both songs are on Discogs but never on one release, they are two records and no single is filed (decision 50).
- **Names:** a match by name is `review` instead of `found` when the title only loosely matches, when no vinyl
  release is listed, or when the match is a compilation from 1990 or later. Links are always trusted.

## Being a good client

- **User-Agent:** every request carries `Needlestack/<version> ( <[catalog] contact> )`. MusicBrainz and Discogs
  require a contact. The default is the project URL; set your own so they can reach you.
- **Rate limits:** requests to one host are at least 1.1 s apart for MusicBrainz, 2.5 s for Discogs, 3 s for
  Apple and 1 s for Wikipedia; image hosts have no gap. Responses 429 and 5xx are retried, honouring `Retry-After`. Other errors are not retried.
- **Cache:** responses are cached in the catalog's database for 30 days, 404s included. A Discogs token is sent as
  a header and is never part of a cache key.
- **Offline:** a source that can't answer gives a `SourceError`. The catalog notes it and carries on with the next
  source; a lookup with no answer returns `error` rather than crashing.

## Testing a source

Tests never touch the network. `tests/fakes/http.py` serves `tests/fixtures/sources/` by URL pattern
(`routes.json`) and fails on any URL without a route.

The fixtures are responses in the sources' real shapes, trimmed: some are real responses, some synthetic, as
listed in that directory's README. They cover the cases that broke the system Needlestack replaced:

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
