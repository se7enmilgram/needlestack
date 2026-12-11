# Source fixtures

Responses from MusicBrainz and Discogs in their real shapes, trimmed to the fields the catalog reads. The MusicBrainz
release lists and the two Discogs releases (Unknown Pleasures, Animal) are real responses, trimmed. The rest is
synthetic, written in the same shape: the release-group lookups, the Discogs side of Goodbye Yellow Brick Road, the
masters, the collections and the cover bytes. MusicBrainz data is CC0. Discogs release data is CC0 too; image URLs
are placeholders.

`routes.json` maps URL patterns to files (or to an HTTP status). The fixture transport in `tests/fakes/http.py`
serves them and fails loudly on any URL with no route, so a test can never reach the network.

The real-world cases they cover:

- **Goodbye Yellow Brick Road:** the 1973 original numbers each disc 1..n, while other pressings print side letters.
- **Twin Peaks:** sides C and D are a single track each, printed as `C` and `D`.
- **Unknown Pleasures (Discogs, Japanese pressing):** the credit is "Joy Division = ジョイ・ディヴィジョン", the title
  is "X = Y", there are side headings ("Outside" / "Inside"), and the master's main release is this one.
- **Animal (Discogs):** a 2×LP with sides A–D and durations.
