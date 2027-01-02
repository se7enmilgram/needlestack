# Fingerprint store (`prints`): specification

The fingerprint store keeps every play's prints and what each play was, and answers "which play I've heard
before does this clip come from, and where". It is what lets the second play of a side be named with no
recognizer: the first play, once labelled, is the reference (decision 65).

**Status.** Built (`needlestack.prints`, `python -m needlestack.prints.server`) and live: the identifier writes its
library only through it, and has on a real turntable install since 2026-12-23 ([the database](#schema)).

## <a id="boundary"></a>What it owns, and what it doesn't

| The store | The identifier ([identifier.md](identifier.md)) |
|---|---|
| plays (one per play of a side) and their prints | the audio: capture in, prints extracted (raw event points) |
| hashing, the index, lookups (`queryPrints`) | when to look up, and what a match means for the side |
| the play lifecycle: open, add prints, close; labelling, restoring, detaching | segmentation, the matcher, announcements |
| judging a closed play against the catalog's published lengths | (the judge is shared code: `needlestack.identifier.quality`) |
| superseding (best `keep_per_side` plays per side), retention, purging | |
| `play.labelled`, `play.rejected`, `play.restored`, `record.detached` | `play.started`, `track.*`, `play.ended`, `stream.changed` |

Other callers: the console and CLI list, label and restore plays; the catalog labels plays when questions are
answered and detaches a record's plays when it leaves the catalog; the archive follows stored track marks.

No audio ever reaches the store.

## <a id="prints"></a>Prints and engines

A **raw print** is three spectral peaks `[t1, f1, t2, f2, t3, f3]` (engine time steps on the play's clock,
frequency bins). The store hashes them itself rather than receiving hashes, because a lookup must tolerate a
turntable running a little off speed: it re-hashes the clip's prints over a speed grid (−1.5 % … +1.5 % in 0.25 %
steps) and votes on (play, time offset). The winning speed is reported and is stable for a whole play.

A store indexes **one engine** (`[prints] engine`, default `olaf`: 128-sample steps at 16 kHz = 8 ms). Prints from
another engine or engine version are refused (`409`): hashes from different engines never match, so mixing them
would quietly break recognition. A second engine means a second store.

## <a id="lifecycle"></a>A play's lifecycle

1. **Open** (`openPlay`): the identifier opens a play when music starts, with its own `key` for it. The same key
   again returns the same play, with how many prints and batches it already has (`next_seq`): an identifier that
   restarts mid-side carries on with the same play instead of starting a second one.
2. **Prints** (`addPrints`): batches numbered from 0. A batch already stored is acknowledged and not added again,
   so a retry is always safe. Only a `building` play takes prints (`409` otherwise).
3. **Close** (`closePlay`): duration, the track marks (where each track starts and how that is known), and the
   record and side if the identifier settled on one. The store:
   - with a record: fetches it from the catalog (`getCatalog`), files the play under that record's side, judges it
     ([identifier.md § judging](identifier.md#quality)), holds the prints of `short` / `long` / `cut` tracks out of
     matching, and labels it — `labelled`, or `provisional` when it is suspect but the side has no trusted play
     yet, or `pending` when it is suspect and the side has one;
   - without one: `pending`, keeping its marks so it can be labelled later;
   - with `reason`: `rejected` (kept `retain_days`, restorable).

   After a label, the side keeps its best `keep_per_side` plays (quality, then newest); the rest are retired
   (`superseded` in the answer) and kept for restoring like any rejected play.
4. **Later**: `labelPlay` (a person, or the catalog answering a question) files and judges a pending play the same
   way; `restorePlay` brings back a retained rejected one; `detachRecord` returns a record's plays to pending when
   the record left the catalog.

**Joining (decision 82).** `joinPlays` makes later plays part of an earlier one: the identifier took one side for several (a long quiet passage), or a person joins them from the console's Review page. Each later play must start after it, within 120 s of the one before ending. Its prints and songs move onto the earlier play's clock (shifted by how much later it started), it stays as a rejected row noted `joined into N` (the take index says `joined`, with `into`, so the archive keeper splices its audio on), and the joined play is filed: under the record given, else the one it had, else left pending for attribution. A joined play isn't listed as a play of its own.

**Record changes.** When another record starts on the same play (a second deck, a quick swap), the identifier calls `splitPlay` at the cut: everything before it becomes a play of its own, which the identifier closes with its record; the rest keeps building. A split is idempotent for the same play and cut (`at_s`): asked again (its answer was lost), the store returns the part it already made, and closing that part again returns the same answer. The identifier keeps the part in its close spool as soon as the store makes it, so a spooled close never splits twice.

**Filed by themselves.** A pending play whose named songs clearly belong to one record you own (at least two of them on it, or the only one named, and no other record as good) is labelled `attributed` once that record is in the catalog: usually within minutes of it being added. Pending plays back to back (each within 120 s of the one before) whose songs fit one side in order are first joined into one and filed under that side the same way (decision 82); plays set aside by hand are never joined by themselves. A record missing from two catalog fetches in a row has its plays detached (one missing fetch is a hiccup, not a removal).

Only `labelled` (and `provisional`, on its clean tracks) plays are matched. A play never matches itself
(`exclude_play`).

## <a id="query"></a>Lookups

`queryPrints` takes a clip's raw prints (on the clip's own clock), optionally the record playing (its sides are
tried first) and the play being built (excluded). Passes, stopping at the first confident one:

1. rare hashes only (the most common 2 % of distinct hashes, and single-tone prints, are left out: a hum or a held
   note matches everywhere and says nothing), scoped to the record's sides when given;
2. the same, unscoped, when pass 1 was scoped;
3. all hashes, unscoped, only when the best so far was close.

A clip with too few rare prints is `thin`: nothing distinctive yet, ask again with more audio. A match is
**confident** at 15 votes and 4× the best elsewhere. With the match comes the track at that point of the matched
play (record, side, position, title, where it starts and ends), so the identifier can name the song and predict
its end. The identifier still asks for two consistent answers in a row before it names a song.

**The speed prior** (decision 67). A turntable's speed against the play it matches hardly moves: on real clips every
correct match was within ±0.5 %, most at 0, and the outer speeds only produced noise candidates. So the store keeps the
speeds of the last 200 confident matches and, once it has `speed_prior_min` (20), tries the fewest grid speeds that
cover `speed_prior_share` (95 %) of them first, always including 0. Only when that gives no confident match is the
clip looked up again over the whole grid, so a turntable that drifts is still found and the prior follows it.

**Hit statistics** (decision 67, collected only). Every confident match is a *chance* for each labelled play of that
side, at the same place in the same track, and a *win* for the play that matched; counted per `segment_s` (10) seconds
of each play in `segment_stats`. A stretch that keeps getting chances and never wins is a redundant copy (another play
of the side always answers first); a stretch with no chances is simply not asked about (lookups stop once a track is
known), not unused. Nothing is held or deleted on these counts yet.

A lookup with `learn: false` is answered the same way but teaches the store nothing (neither the speed window nor the hit statistics): a staging identifier ([identifier.md](identifier.md#live)) sends it, so running one beside the real identifier doesn't count every lookup twice.

**What the library knows** (`listSides`): the sides of a record with labelled plays, and for a letterless record which catalog tracks each `?N` side covers. The identifier uses it to skip lookups that can't succeed (a first play of a side) and to tell a new physical side from a stored one.

**The identification log** (`logIdentifications`): every attempt, local or recognizer, with its timing and score, kept in the store for tuning (how often the prints answered before the recognizer was needed).

## <a id="backups"></a>Backups

The library can't be rebuilt from anything else: it is every play you labelled. It backs up like every component that keeps data ([backups.md](backups.md), decision 86): a daily snapshot `prints-YYYYMMDD/` (`prints.sqlite3`, integrity-checked, + `manifest.json`) in `backup_dir` (default `<data>/backup`), the newest `backup_keep` (3) kept, the `backup` action (Back up now), and status yellow when the last backup failed or is over two days old. On a Pi, `<data>/backup` is the same SD card: point `backup_dir` at a NAS mount or another disk.

## <a id="failure"></a>When the store is unreachable

The identifier carries on: it segments, uses an enabled recognizer, and keeps a play's prints and its close in an
outbox until the store answers (batches and keys make the replay safe). Lookups simply fail until then, so a side
played while the store is down is named by the recognizer or not at all.

## <a id="schema"></a>The database

The library is one SQLite file (`fingerprints.db` in `[prints] data`): `sides` and `side_tracks` (what each record side
holds), `plays` and `play_tracks` (every play and where its songs sit; a play id is a row of `plays`), `fingerprints`,
`held_fingerprints` and `hash_counts` (the prints), `play_keys` (openPlay keys and batches), `outbox` (events not yet
sent), `id_log`, `segment_stats` and `meta`. `meta` carries the schema version (2); the store refuses a database of
any other schema rather than change it in place.

**Play ids are never reused.** Every other component keys on a play id forever (catalog counts and questions, the
archive's take files), so `plays.id` is AUTOINCREMENT (purging the newest play doesn't free its id), and the highest id
ever handed out is also written beside the database, in `<db>.highwater` (one number, rewritten as each play is
opened). Backups copy only the database, so after a restore the file is still ahead; on start the store numbers new
plays above the larger of the two. Leave the file in place when restoring; if it is lost, the database's own counter
is used.

## <a id="tunables"></a>Tunables

| Name | Default | Meaning |
|---|---|---|
| `keep_per_side` | 3 | labelled plays kept per side |
| `retain_days` | 180 | rejected plays keep their prints this long (restorable) |
| `pending_days` | 365 | unlabelled plays are kept this long |
| `id_log_days` | 90 | the lookup log (`id_log`, every query and its answer) keeps this long; older rows go with the daily purge |
| `backup_dir` / `backup_keep` | `<data>/backup` / 3 | daily backups |
| `events` | true | announce plays on the feed; false for a second store holding a copy of a library, e.g. for a comparison identifier |
| `MIN_SCORE` / `MIN_RATIO` | 15 / 4 | a confident match |
| `RARE_TOP` | 2 % | most common share of distinct hashes left out of the rare passes |
| `MIN_RARE` | 40 | rare prints a clip needs before it is worth a lookup |
| speed grid | −1.5 % … +1.5 %, 13 steps | turntable speed tolerance |
| `speed_prior` / `speed_prior_min` / `speed_prior_share` | true / 20 / 0.95 | speeds tried first, learned from confident matches |
| `segment_s` | 10 | seconds per hit-statistics segment (0 = off) |
