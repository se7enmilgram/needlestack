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

Any other name in `lookups` or `artwork` is skipped, with a note. `lookups = []` asks no source at all (below);
`artwork = []` fetches no covers.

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
  Apple and 1 s for Wikipedia; image hosts have no gap. Responses 429 and 5xx, timeouts and dropped connections are
  retried (up to 4 tries), honouring a `Retry-After` of up to 60 s; a longer one is an error at once (that source is
  skipped this time, not waited for). Other errors are not retried.
- **Cache:** responses are cached in the catalog's database for 30 days, 404s included. A Discogs token is sent as
  a header and is never part of a cache key.
- **Offline by accident:** a source that can't answer gives a `SourceError`. The catalog notes it and carries on with
  the next source; a lookup with no answer returns `error` rather than crashing. A host that can't be reached at all
  (no DNS, connection refused, no route) fails at once, without retries, and isn't asked again for a minute;
  connecting gives up after 5 s (reading a response may take 30 s).

## Offline: no lookups

`[catalog] lookups = []` (and `artwork = []`) is a catalog that never calls out: nothing is sent to MusicBrainz,
Discogs, Apple, Wikipedia or the Cover Art Archive, not even by a pasted link (the HTTP client itself refuses). The
catalog's status says `lookups: off` (green: it's a choice). What changes:

- **Adding a record** is by hand: `addRecord` with the artist, title, kind and each side's tracks (`sides`, below),
  or `needlestack add "ARTIST" "TITLE" --side A "Song 3:45" "Song" --side B "Song"`, or `needlestack add --from
  FILE`. It becomes `local:N` (N never handed out twice, even to two records typed at once; the same record typed twice at once is added once, the other a 409). By name or by link is refused (409) with that hint; so are collection imports.
- **Intake** doesn't ask the catalog to look anything up (the card offers File it). A single is made from its labels;
  an LP from its sleeve's title and the tracks you typed for each side (`updateIntake` `tracks`), never "add it by
  link" ([intake.md](intake.md#an-lp-typed-by-hand)).
- **Review**: "Look it up" is refused (409: lookups are off); Find (`searchSources`) and "It was something else"
  search only your records. Naming a play with a record you don't have yet makes a `local:N` record whose side comes
  from the play's gaps ("Track 1", "Track 2" with their lengths); naming a later play of the **other** side with
  that record adds that side the same way. Rename the tracks with `updateRecord` `tracks` (or `needlestack edit ID
  --side B "Title 3:23" ...`).
- **Covers and lengths:** only what's here: your intake photo, and lengths measured from your plays.

A record typed by hand (`api#/$defs/manual_record`):

```json
{"artist": "Mountain", "title": "Climbing!", "kind": "LP", "year": "1970",
 "sides": [{"side": "A", "tracks": [{"title": "Mississippi Queen", "length_s": 152}, {"title": "Never in My Life"}]},
           {"side": "B", "text": "For Yasgur's Farm 3:23\nSittin' on a Rainbow 2:23"}]}
```

`kind` defaults to LP, `rpm` to 45 for a 7" and 33 otherwise. A side is a list of tracks or `text`, one track per
line: an optional position in front (`A1.`, `B2)`, `A.`, `3)`), an optional length at the end (`3:45`, `(3:45)`,
`- 1:02:10`). Without `side`, sides are A, B, C, ... in order. A track's position is as given (`n`, or typed in
front with the side's letter: `A3)` stays A3; one naming another side is refused, 422; a bare `3)` is only
stripped), else the side letter and its number (`A1`), or just the letter for a 7" or 10" side with one track. The same sides, each with its `side`, replace
a record's sides in `updateRecord` `tracks` (other sides stay, as do lengths measured from plays on them). A file for
`needlestack add --from` is that JSON, or TOML with the sides as a table:

```toml
artist = "The Delfonics"
title = "La-La Means I Love You"
kind = '7"'
[sides]
A = "La-La Means I Love You 3:20"
B = """
Can't Get Over Losing You
"""
```

This works with lookups on too: a record typed by hand is never looked up.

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
