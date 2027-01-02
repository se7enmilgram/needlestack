# Archive

Optional. The archive keeps a lossless recording of each side you play and the best take of each side.
Nothing in it is ever streamed or played back on its own: replay is only something you choose in the
console, as an alternative to filling a request at the turntable.

## Pieces

| Piece | Runs on | Does |
|---|---|---|
| `needlestack.archive.recorder` | the capture host, inside the recorder component | Reads the same input as the stream encoder (through an ALSA `dsnoop` device, so both can read it), follows the identifier's side state, and writes one FLAC (16-bit, stereo, at `[capture] sample_rate`) and one manifest per take into a spool directory. |
| upload | the capture host | Any one-way copy of the spool into `<archive>/incoming`. With the archive on a share the capture host can mount, `needlestack.archive.mover` does it, inside the recorder component when `[recorder] incoming` is set (below); otherwise rsync with a write-only key. Manifests are written last, so a take whose manifest has arrived is complete. |
| `needlestack.archive.keeper` | the archive host, inside the archive component | Files attributed takes under `masters/<record>/<side>/`, picks the best take of each side, marks the rest spare (or fill, when one holds songs the best take lacks) and deletes spares after a grace period. |
| `needlestack.archive.export` | the archive host, inside the archive component | After each keeper run, writes the music library: one tagged FLAC per song from each side's best take ([below](#music-library-export-decisions-51-52)). |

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
are deleted `grace_days` (30) after they were recorded. The best take is never deleted. Deleted, here and everywhere
in the archive, means moved to the trash first (decision 98, below).

A take whose needle was lifted early, after song k, is split into songs 1..k when those songs alone fit the take
within 8 s or 3 %, whichever is more (a full side may be 10 % off). The tighter limit means a song cut short isn't taken for a whole one.

A best take can start late on the side, because the needle went down on song 2. A Shazam mark at the take start
shows this, with no audio analysis. A spare that starts earlier holds songs the best take lacks. It is kept as
`fill` and is never deleted while that is so. A spare whose start can't be told counts as starting earlier,
since keeping one costs disk and deleting it could lose music. Only the highest-ranked such spare is kept. Once a
complete play becomes the best take, the fill goes back to being an ordinary spare. The library export takes from
a fill only the songs the best take lacks. Takes still
`pending` (record not yet known) wait in `incoming` until the identifier attributes them, however long
that takes.

Records already in another library are kept as well, with `overlap: true`, so they can be told apart.

**Too long for its side** (decision 80): a take holding more music than its side can is not filed under it, however
the identifier labelled it - a continuous DJ set credited to the record it ended on, a skip that ran on for half an
hour, two sides played without a gap. The limit is 1.25 x the side's catalog length + 90 s; without a full set of
track lengths, 10 min for a 7", 15 min for a 10" and 32 min for anything else. Such a take stays in (or goes back to)
`incoming` with an `overlong` note (`music_s`, `limit_s`, `why`), is never pruned and never exported, and the
archive component is yellow while one waits. A pinned take is filed however long it is. To keep the audio, copy
it to `sessions/` (it isn't a side); then set the play aside, or let a longer catalog length file it.

## Joined takes (decision 82)

When the fingerprint store joins plays (one side the identifier took for several), the take index reports each later take as `joined` with `into`. The keeper splices it onto that take before anything else in a run: all of the earlier take, silence for any audio the recorder missed between them, then the later take after its pre-roll (which overlaps the earlier take's tail: sample for sample the same audio, checked on real takes). Decoded and re-encoded, lossless and sample-exact, into a new `take-N.jK.flac`; the manifest switches to it in one write and lists the takes in `joined`, then the later take's files go. A run cut short never splices twice. The songs heard move onto the joined take's clock; levels, envelope and trim cover both. A take joined into one that isn't in the archive stays in `incoming/`, listed as incomplete (decision 83).

**A split side is filed only whole (decision 83).** Once nothing is left to splice onto it, a joined take holding more than 30 s less music than its side's catalog length isn't filed: part of the side never reached the archive. It goes to (or stays in) `incoming/` with a `short` note, as does a piece whose first part isn't in the archive, and Review lists it as **Part of a side**. Nothing deletes it by itself: Review's "Move these N to the trash" (CLI `needlestack unfiled --incomplete`) or its own Move to the trash does, or "File under … now anyway" keeps it. No catalog length for the side, no rule; a take that was one play all along isn't touched.

## Unfiled recordings in Review (decisions 81, 88)

Takes the keeper leaves in `incoming/` - too long for their side, set aside by hand (`set_aside`), waiting for their
record, or never named (`unknown`) - are listed by the archive component (`listIncoming`, with `why`) and shown on
the console's **Review** page: one queue with the questions about plays (decision 88). Each recording's card has a player (`getTakeAudio`, the FLAC with
byte ranges, through the console), the question about its play if one is waiting, and the choices:

- **Keep as a session** (`saveTakeSession`): copied to `[sessions] dir` as a listening session - `session.flac`
  (the take, lossless), `session.mp3` (320k, ID3 chapters from the songs heard), `session.cue`, and `session.json`
  with `source_take` - then removed from the archive. Done in the background; a failed copy keeps the take.
- **File under … now** (`fileTake`): moved into the side's folder at once, with a pin there, so the keeper keeps it however long or incomplete it is (and ranks it first).
- **Bring the play back** (a set-aside one): the store's `restorePlay`; the index says what it is again.
- **Move to the trash** (`deleteTake`): says whether a session holds a copy.

A question and the recording of the same play share one card, so an unnamed play can be named by ear.

**Every choice says what it does and when (decision 83).** Beside each button: what happens and on what timescale -
*now* (file, delete, the label or join itself) or *at the archive keeper's next run (within 5 minutes)* (moving the
recording after a play is named, brought back or joined; splicing). With `[archive] index` set to the fingerprint
store's take index, a take whose fate is already decided shows "Decided: …" (filed under X side B / spliced onto the
recording of … / deleted) instead of its buttons until the keeper makes it so, and the bulk actions leave it out.

Two things at the top of Review do many at once (CLI `needlestack unfiled --accept` / `--flush`), each only on the recordings the page listed that still qualify, one operation each:

- **Accept all** labelled recordings: a set-aside play with a record and side is brought back (`restorePlay`), unless it holds more music than that side can (the keeper's limit: a set that ended on that record isn't that side); too-long ones are left out (decision 88: decide each on its own card). Each such card also has its own Accept. The console and the CLI share one rule (`joins.accept_all`); when the catalog can't be read, neither accepts anything (the side lengths can't be checked) and each says so.
- **Move to the trash** the recordings nothing identified: no song heard, no record named, not set aside by hand, not back to back with another recording (a silent piece between parts of one side is joined, not deleted), and no question about its play waiting in Review (decision 98: music no recognizer knows, a record that isn't on Discogs, is a person's to name). The confirmation says how many exist nowhere else and lists the takes with when and how long.
The archive component needs `[sessions] dir` and `[site] timezone` (session ids are local time) besides `[archive]`.

The take index is the fingerprint store's `getArchiveIndex` (`--index http://<prints>/archive-index`); the gate
hashes its answer. A file of the same shape still works.

## When the catalog changes later

Recording happens before the catalog is right: a record gets added after its first play, a side is
relabelled, a record id is merged, track lengths arrive. The archive never stores record details,
only take ids, so nothing in it goes stale:

- The identifier publishes a **take index** (`contracts/schemas/archive_index.schema.json`): what it
  knows *now* about every take (status, record id, side, quality). Every keeper run applies it.
  The prints store versions it (`version` changes only when the takes do; ETag, 304 on `If-None-Match`), so the
  keeper's 5-minute gate costs a 304 when nothing changed.
  - A take attributed later moves from `incoming/` into `masters/<record>/<side>/`.
  - A take relabelled to another record or side moves there, and both sides are ranked again.
  - A take whose attribution is withdrawn (record removed, answer undone) goes back to
    `incoming/`. Unattributed takes are never deleted.
- Expected side lengths come from `catalog.json` on every run, so ranking improves as track lengths
  are filled in.
- Names, track titles and track splits are derived from the catalog when a library is built from the
  masters (step 2), so they're rebuilt rather than edited in place.

### <a id="the-archive-must-be-there"></a>The archive must really be there

An archive on a share the machine mounts looks, while the share is away, like an empty folder (the bare mountpoint).
Nothing treats that as an empty archive:

- The keeper and the library export refuse a root that is missing or holds no `masters/`; they never create
  `masters/` (or anything else) there. The archive component's status turns yellow ("the last keeper run failed:
  ArchiveMissing ...") and it writes nothing to the root, not even its gate file, until the share is back.
- A new archive is made once, on purpose: `needlestack setup` does it when `[archive] root` is an existing folder with
  no `masters/` (it says so), or by hand `python -m needlestack.archive.keeper --root <archive> --init`. The folder
  itself must exist (mount the share, or `mkdir` it, first).
- The library export never empties the library on a run that sees nothing: a run with no takes, or with a catalog with
  no records, removes no files. A run that would remove more than `[archive] library_max_removals_pct` (20) % of the
  files it exported (10 files may always go: a renamed record, a side split into songs) removes none of them. Either
  way the log says "removals held" with the reason, the component's status is yellow with it, and the files stay
  listed as the export's, so a later run that really sees them gone removes them. When many really should go (a big
  catalog clean-up), raise the setting for one run (or `export --max-removals-pct 100` by hand), then put it back.
- The recorder's mover ships only to an `incoming` it can trust (below): a mount point, a folder with `masters/`
  beside it (an archive's own `incoming/`), or one holding a `.needlestack-incoming` marker (a plain local folder).
  Anything else is treated as unreachable: takes wait in the spool and its status is yellow.

The archive component runs the keeper ([below](#keeping-decision-104)); by hand it is
`python -m needlestack.archive.keeper --root <archive> --index <take index> --catalog <catalog.json>`,
and the recorder runs as the recorder component ([below](#the-recorder-component-decision-105)).

## Music library export (decisions 51, 52)

`python -m needlestack.archive.export --root <archive> --catalog <catalog.json path or URL> --out <library>` writes
each side's **best** take as tagged FLAC, **one file per song**, laid out the way music players (Plex, Jellyfin,
Navidrome) expect:

    <library>/<Artist>/<Album> (<Year>)/<NN> - <song>.flac       NN = the song's number on its disc
    <library>/<Artist>/<Album> (<Year>)/<D>-<NN> - <song>.flac   records with more than two sides (two per disc)
    <library>/<Artist>/<Album> (<Year>)/cover.jpg                the catalog's cover, when it has one

- Songs are numbered in catalog order on their disc, so a record whose sides arrive one at a time fills in around
  the songs already there.
- **Splitting** (`needlestack.archive.split`, decision 52): every boundary is predicted from the catalog's
  published track lengths, stretched to the side's measured music span; Shazam marks the identifier saw during the
  play pin the boundaries they agree with. Each prediction is then snapped to the quietest stretch of the FLAC
  within 10 s (6 s of a pin): 15 dB+ below the side's music for 0.3 s+ is a gap, cut in the middle of its deepest
  part. Songs that run into each other have no gap and are cut at the prediction (`estimated`). Cuts sit on a
  10 ms grid (whole samples), songs are contiguous and unfaded, so gapless playback sounds like the record.
- The music span is refined from the 1 s trim: anything before a silence in the recorder's pre-roll is the tail of
  the previous play; the end runs on to the first silence (a quiet outro is never cut short).
- **Needle drop and run-out** (decision 80, `split.needle`): the trim's threshold sits over the needle-up floor, so
  the drop thump and the lead-in groove counted as music. The first second within 15 dB of the side's music level
  (or, after the first 1.5 s, any frame within 12 dB: the peaks of a quiet intro) is where the music starts; the
  span starts 0.25 s before the end of the last 0.5 s+ of groove (20 dB under) before it. After the last second of
  music the first second of silence (30 dB under) ends the side, unless something comes back above groove level
  after it (a coda after a pause). Applies to every exported file, one-song 45s and unsplit sides too; the take's
  outer edges get a 20 ms fade (the cut is in groove noise), song boundaries none.
- **Needle down mid-side:** a Shazam mark at the take's start naming a later song, and the songs from there to the
  side's end fitting the take, exports just those songs.
- A side that can't be placed stays **one file** ("Side A: song / song", numbered as its first song, the reason in
  `COMMENT`): no published lengths and nothing heard, lengths that don't fit the side (outside 0.9-1.1x - usually a
  wrong tracklist or a partial play), a song under 15 s. So nothing heard is ever missing from the library. A side
  with one song is that song's file.
- `python -m needlestack.archive.split --root <archive> --catalog <catalog.json>` is a dry run: every best take's
  songs, where each cut came from (`length` / `pin`), how it was found (`gap` / `estimated`) and the gap depth.
- Tags come from the catalog: artist, album artist, album, title, track/disc numbers and totals, date, genre, plus
  `NEEDLESTACK_RECORD`, `NEEDLESTACK_SIDE`, `NEEDLESTACK_TAKE` and (songs) `NEEDLESTACK_POSITION`; `COMMENT` says
  how the song's start was cut.
- Re-runs only rewrite what changed: a better take, a new trim, renamed records, new lengths or marks. Cuts are
  cached in `<library>/.needlestack-export.json` with a key over everything they depend on (and `split.VERSION`).
  Sides that left the catalog are removed. Only files the exporter wrote are touched, so the folder can be shared
  with a player that writes its own files there.
- A file that fails to encode is skipped (logged; its `.part` removed, the file it replaces kept) and the rest of the
  run goes on; the next run tries it again. The run's `failed` count shows in status, which turns yellow.
- Best takes whose record isn't in the catalog yet are skipped until it is. So are unlettered sides (`?1`).
- The archive component runs it after every keeper run when `[archive] library` is set (by hand: the command above,
  after the keeper). Point the player at `<library>` read-only.

## Listening sessions (decision 55)

Separate from takes: a session is everything you play between **start** and **stop**, as one MP3 (320k CBR) with a
chapter per track (ID3 `CHAP`, shown by VLC, podcast apps and most players) and a `.cue` sheet with the same marks.
It is private. Every operation needs the admin token. Nothing about a session goes on the event feed, `/now`, the page or the RSS.
The audio comes from the capture host's session tap, not from the stream, so a session never counts as a listener.

| Piece | Runs on | Does |
|---|---|---|
| `needlestack.archive.capture` | the capture host | `GET /capture.pcm` (admin): raw PCM from the shared input (`dsnoop`) while one client is connected. Stores nothing. It also encodes the input to MP3 for the stream component (`GET /encoded.mp3`, decision 107, [stream.md](stream.md)). |
| `needlestack.archive.sessions` | any host with ffmpeg (numpy) | The sessions API. It encodes the tap's PCM to `[sessions] dir/<id>/` while recording, then builds chapters from the feed and writes `session.mp3` + `session.cue`. |

    needlestack session start "Saturday night"      # or the console's Sessions page
    needlestack session stop
    needlestack session list | show ID | download ID [--cue] [-o FILE] | delete ID

- **Chapters:** each track event between start and stop (`track.started`, named by `track.identified`) is moved
  back by the identifier's lag (15 s), then to the music onset after the deepest gap within 25 s. A segue has no
  gap, so it keeps the estimate and the console marks it `~`. Unnamed tracks are numbered. If the first track starts
  more than 30 s in, the time before it gets its own chapter.
- **Robust:** a dropped tap is retried every 2 s (`dropouts` counts them), and audio while it was down is simply
  absent. A restart of the sessions service resumes the session in a new part, and the parts are joined without
  re-encoding. A session left running stops itself after `max_hours` (12). The encoder dying (the sessions share
  full or unmounted) is not a dropout: a new part is started after a backoff (2, 4, 8, 16 s); five deaths running (a
  part that took a minute of audio resets the count) stop the session with the reason in `stopped_by`, what was
  recorded is finished as usual, and the component is red until the next session starts.
- **Separate:** takes, the keeper and the library export never read `sessions/`, and a session doesn't change
  what they record.

Run the tap with `python -m needlestack.archive.capture --device turntable` (port 8084) and the service with
`python -m needlestack.archive.sessions --config needlestack.toml` (port 8083). Set `[urls] capture` and
`[urls] sessions`, and give both `NEEDLESTACK_ADMIN_TOKEN`. The tap is on by default; `[capture] tap = false` turns
it off (`/capture.pcm` answers 404), and with the encoder off too setup runs no capture service at all.

## <a id="the-recorder-component-decision-105"></a>The recorder component (decision 105)

`python -m needlestack.archive.recording` (port 8091, setup roles turntable and single) is the recorder and the mover in
one process, on the machine with the identifier: it reads `[capture] device` at `[capture] sample_rate`, follows
`[identifier] side_state` (a file the identifier writes; setup offers `<data>/side.json`), writes takes into
`[recorder] spool`, and, when `[recorder] incoming` is set, ships them there in a thread at a lower CPU priority.
Status: what it is recording, the last take (its status, length, peak), the spool (files, MB, how full) and the last
shipment. Yellow while incoming can't be reached (takes wait in the spool) or the spool is over half full; red when
side_state isn't set. When the input fails the process exits and its unit starts it again. Restarting it loses a side
being recorded from the archive (not its play or prints).

The CLIs `python -m needlestack.archive.recorder` and `python -m needlestack.archive.mover` do the same by hand.

## Chunks and the mover (decision 56)

For a capture host with little disk or a card you'd rather not wear: put the spool on a RAM disk (`[recorder] spool`)
and mount the archive's share (`[recorder] incoming` = its `incoming/` folder). `[recorder] chunk_s` (300) sets the
chunk length. The mover trusts `incoming` only when it is a mount point itself, has `masters/` beside it (the whole
archive is mounted), or holds a `.needlestack-incoming` marker: an unmounted share's empty mountpoint is never taken
for it, so takes are never written to the capture host's card and then removed from the spool.
`python -m needlestack.archive.mover --dest <incoming> --check` says whether it would ship there.

- A take is written as 5-minute FLAC chunks (`take-T.c001.flac`, ...). A chunk appears in the spool only when it
  closes, and the mover ships it within seconds. The RAM disk holds the chunk being written plus whatever couldn't
  be shipped yet. 512 MB is about 50 minutes of takes with the share away.
- The manifest goes last, only once all its chunks are across. The keeper joins them into `take-T.flac` before
  anything else, so masters, ranking, splitting and the export never see chunks.
- If the share is away, the mover retries every pass and says so once. The recorder never waits on it. A power cut
  loses only audio not yet shipped: at most the chunk being written and anything queued behind it.
- Chunks with no manifest, from a discarded take or a crash mid-take, are swept from `incoming` after 6 hours.
- **A recorder restart mid-take** leaves the file it was writing as a `.part`. At start the recorder finishes each
  one it finds in the spool under a chunk name instead of writing over it: the chunk number it had (chunk mode; the
  take's new chunks number on after it and after any of its chunks still in the spool), or a numbered partial
  `take-T.c9NN.flac` (one FLAC per take; any free one, never a taken one; with c900..c999 all taken it's kept as
  `take-T.kept-….flac`, which nothing deletes). The take carries on in new files; its manifest names only those. Nothing
  claims the earlier audio, so the mover ships it (a manifest never waits for it) and the keeper moves it to the
  archive's trash as an orphan chunk after 6 hours, where it can still be fetched back. The log says which file.

### <a id="keeping-decision-104"></a>Keeping (decision 104)

The **archive component** runs the keeper and then the library export in a thread of its own; there is no timer to
install. Every `[archive] keep_every_min` (5) it asks the keeper's gate whether a run is due: something new in
`incoming/`, the take index changed (a 304 when not), a pin changed, or `keep_at_least_min` (60) passed (pruning,
catalog changes). An idle archive costs a directory listing. A change made through the component (Make master, Let the
keeper choose, Move to the trash, File under, Not this record) wakes it at once, a few seconds later so a burst of
clicks is one run, and the export follows: the music library has the change within a minute or two. What a run moves
itself isn't news for the next tick.

- `[archive] library`: the folder the export writes (empty = no export). `on_change`: a shell command run after an
  export that wrote, removed or re-covered files (for a music server whose file watcher misses network-share writes,
  a rescan request). It runs as the component's user.
- The catalog comes from `[urls] catalog` + `/catalog.json`; the take index from `[archive] index`.
- Status shows the schedule and the last keep and export (when, why, what changed); a failed one (the share or the
  catalog down, the archive root not there), an export that couldn't write some files, or one that held back its
  removals ([above](#the-archive-must-be-there)), turns it yellow, and the next tick tries again. **Keep now** (and export) runs both at once.
- The work runs at a lower CPU priority (nice 10) than the requests the component answers.
- `keep_every_min = 0`: this component doesn't keep. Then run the CLIs yourself:
  `python -m needlestack.archive.keeper --root R --index I --gate STATE` exits 0 when a run is due and 1 otherwise
  (a systemd `ExecCondition=` on a frequent timer), and `export --on-change CMD` takes the same command.

## Recordings on the Library page (decision 74)

The **archive component** (`python -m needlestack.archive.server`, `[archive] root`, port 8089) reads the keeper's
files and answers `listTakes` for one record; the console's Library record page shows it beside what the
fingerprint store keeps (`listPlays?record_id=`), side by side:

- **Recordings:** each take with its role (master, fill, spare), when it was recorded, how much music it holds against
  the side's published length, clipping, peak level, the keeper's score, the songs heard, and (spares) when the keeper
  will prune it.
- **Plays:** each stored play with its prints and verdict; one set aside for a reason other than being superseded, whose
  prints are still kept, can be brought back (`restorePlay`; a superseded one would only be superseded again).

Choosing by hand:

- **Make master** (`pinTake`) writes `masters/<record>/<side>/pin.json`. The keeper ranks a pinned take first for as long
  as the pin stays, so it is the side's best take: never pruned, and the one the library export uses. The keeper's gate
  includes the pins, and the component wakes its keeper at once (decision 104), so the change lands within a minute or
  two, the export right after it.
- **Let the keeper choose** (`unpinTake`) removes the pin.
- **Move to the trash** (`deleteTake`) removes a spare now (to the trash). The master, a fill and a pinned take are refused (409).

The keeper holds `.keeper.lock` (flock) in the archive root for a whole run (the component's own runs and any started
by hand); the component's changes take it without waiting and answer 409 while a run is under way, so a delete never races a re-rank. A pin naming a take that is gone
(rejected later, or moved back to `incoming/`) is ignored.

## Not this record (decision 88)

A filed take that isn't its record - a run of 45s filed as one LP side, say - is told so from the Library record page (**Not this record…**, on every take, the master too) or `needlestack take unfile TAKE [--then session|delete]` (`unfileTake`):

1. Its play is set aside in the fingerprint store, so its prints stop counting for that record and the keeper won't file it there again. If the store refuses or is away, nothing changes.
2. The take moves back to `incoming/` now, its pin removed, marked `unfiled` with the record side it isn't. Review never offers to accept it as that side (Accept all leaves it out).
3. `then`: `review` leaves it on Review to name, keep or delete; `session` copies it to Sessions; `delete` deletes it now.

Accept all on Review brings back set-aside plays labelled with a side; it no longer files too-long ones (a too-long recording is decided one at a time, and one longer than any vinyl side says so).

## The trash (decision 98)

Nothing the archive deletes is gone at once. Every take file that goes - by hand (`deleteTake`, the bulk deletes,
"Not this record… → delete") or by the keeper (a rejected play, a spare past `grace_days`, the pieces of a spliced
side, an orphan chunk, a take copied to Sessions) - is renamed to `.deleted.<name>` in the same folder and stamped
with the time it went. Every listing matches `take-*`, so nothing sees it; the keeper's gate ignores dotfiles.

The archive component empties it:

| `[archive]` | default | |
|---|---|---|
| `trash_days` | 7 | deleted for good after this long in the trash |
| `trash_max_gb` | 200 | above this, the oldest files there go first |
| `trash_every_min` | 60 | how often it checks (also once at start) |

Its status shows the trash (files, GB) and the limits; its action **Empty the trash** deletes everything there now
(after a confirmation). To get a take back before then, rename its two files without the `.deleted.` prefix: the
keeper files it again on its next run. The trash lives on the archive's own storage, so it counts against it.

Every change the component makes is logged (journald, `change: <operation> take=<id> … from <address> -> <code>`),
and so is every take the keeper moves to the trash (`keeper: take N -> trash (why)`).

