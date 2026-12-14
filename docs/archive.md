# Archive

Optional. The archive keeps a lossless recording of each side you play and the best take of each side.
Nothing in it is ever streamed or played back on its own: replay is only something you choose in the
console, as an alternative to filling a request at the turntable.

## Pieces

| Piece | Runs on | Does |
|---|---|---|
| `needlestack.archive.recorder` | the capture host | Reads the same input as the stream encoder (through an ALSA `dsnoop` device, so both can read it), follows the identifier's side state, and writes one FLAC (16-bit, 44.1 kHz, stereo) and one manifest per take into a spool directory. |
| upload | the capture host | Any one-way copy of the spool into `<archive>/incoming` (rsync with a write-only key is the suggestion). Manifests are written last, so a take whose manifest has arrived is complete. |
| `needlestack.archive.keeper` | the archive host | Files attributed takes under `masters/<record>/<side>/`, picks the best take of each side, marks the rest spare and deletes spares after a grace period. |

## Takes

- A take starts when the identifier reports a side `building`. It begins `pre_s` (default 20 s) before
  that, from a rolling buffer, so the lead-in groove is kept. It ends `post_s` (10 s) after the side closes,
  when a different take starts (status `unknown`), or at `max_s` (1 h).
- Takes the identifier rejected, and takes marked `replay` (the archive playing back), are deleted at
  once. They are never archived or counted.
- The manifest (`contracts/schemas/archive.schema.json`) records the audio, levels (peak, RMS, noise
  floor, clipped samples), a per-second envelope, the music's start and end (`trim`), the identifier's
  quality score and song marks.
- The FLAC is the whole take. Trimming is metadata: `trim` says where the music is, and splitting into
  tracks reads it. Lead-in and run-out are never cut from the master.

## Best take

Takes of one side are ranked in this order:

1. no more than 4 clipped samples;
2. complete: the music lasts at least 97% of the catalog's side length (or of the longest take, without one);
3. the longer music;
4. the identifier's quality score;
5. the lower noise floor;
6. the later play.

A later play that ranks higher becomes the best take, and the previous best becomes a spare. Spares
are deleted `grace_days` (30) after they were recorded. The best take is never deleted. Takes still
`pending` (record not yet known) wait in `incoming` until the identifier attributes them, however long
that takes.

Records already in another library are kept as well, with `overlap: true`, so they can be told apart.

## When the catalog changes later

Recording happens before the catalog is right: a record gets added after its first play, a side is
relabelled, a record id is merged, track lengths arrive. The archive never stores record details,
only take ids, so nothing in it goes stale:

- The identifier publishes a **take index** (`contracts/schemas/archive_index.schema.json`): what it
  knows *now* about every take (status, record id, side, quality). Every keeper run applies it.
  - A take attributed later moves from `incoming/` into `masters/<record>/<side>/`.
  - A take relabelled to another record or side moves there, and both sides are ranked again.
  - A take whose attribution is withdrawn (record removed, answer undone) goes back to
    `incoming/`. Unattributed takes are never deleted.
- Expected side lengths come from `catalog.json` on every run, so ranking improves as track lengths
  are filled in.
- Names, track titles and track splits are derived from the catalog when a library is built from the
  masters (step 2), so they're rebuilt rather than edited in place.

Run the keeper with
`python -m needlestack.archive.keeper --root <archive> --index <take index> --catalog <catalog.json>`,
and the recorder with
`python -m needlestack.archive.recorder --device turntable --state side.json --spool <dir>`.

## Music library export (decision 51)

`python -m needlestack.archive.export --root <archive> --catalog <catalog.json path or URL> --out <library>` writes
each side's **best** take as a trimmed, tagged FLAC, laid out the way music players (Plex, Jellyfin, Navidrome)
expect:

    <library>/<Artist>/<Album> (<Year>)/<NN> - <title>.flac     NN = side number: A = 01, B = 02, ...
    <library>/<Artist>/<Album> (<Year>)/cover.jpg                the catalog's cover, when it has one

- One file per side. A side with one song is titled by that song, so a 45 reads as its two songs; a longer side
  is "Side A: song / song / ...". Track splitting comes later.
- Tags come from the catalog: artist, album artist, album, title, track and disc numbers, date, genre, plus
  `NEEDLESTACK_RECORD`, `NEEDLESTACK_SIDE` and `NEEDLESTACK_TAKE`.
- Re-runs only rewrite what changed: a better take, a new trim, renamed records. Sides that left the catalog are
  removed. Only files the exporter wrote are touched (its list is `<library>/.needlestack-export.json`), so the
  folder can be shared with a player that writes its own files there.
- Best takes whose record isn't in the catalog yet are skipped until it is. So are unlettered sides (`?1`).
- Run it after the keeper. Point the player at `<library>` read-only.
