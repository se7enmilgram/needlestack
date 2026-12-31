# Identifier: specification

The identifier listens to the turntable and says what is playing. It finds where tracks and sides begin and end,
names each track, works out which record and side the play is, judges how good the play was, and stores the play's
fingerprints so the next play of that side is recognised without help.

**Status.** The decision core is built (`needlestack.identifier`: titles, records, the side matcher, segmentation, judging a play) and passes every decision case; it needs no audio. The fingerprint store is its own component ([prints.md](prints.md)). The live loop and its operations are built ([section 8](#live), decision 68), tested on synthetic sides and on Olaf, and have identified every play on a real turntable install since the 2026-12-28 cutover. Most of the behaviour below was learned by the system Needlestack replaced and was written down so the rewrite kept it on purpose rather than by accident. Every rule
that came from a real incident says so, with the date, because those are the rules most likely to be "simplified"
away. Where Needlestack deliberately does things differently, [the history table](#differences) says so.

**Decision cases.** The rules that can be checked without audio are pinned by fixtures in
[`contracts/examples/identifier_case/`](../contracts/examples/identifier_case/) (schema:
[`identifier_case.schema.json`](../contracts/schemas/identifier_case.schema.json)). Each case names the section of
this document it tests. An implementation is conformant when it passes all of them; the [index](#cases) lists them.

Contents: [vocabulary](#vocabulary) · [interfaces](#interfaces) · [modes](#modes) ·
[1. levels and segmentation](#segmentation) · [2. naming a track](#identification) ·
[3. which record, which side](#resolution) · [4. announcements](#announce) · [5. judging a play](#quality) ·
[6. a play's lifecycle](#lifecycle) · [7. robustness](#robustness) · [8. the live loop](#live) · [tunables](#tunables) · [cases](#cases) ·
[history: what changed in the rewrite](#differences)

## <a id="vocabulary"></a>Vocabulary

| Term | Meaning |
|---|---|
| **record** | A catalog entry you own (`record_id`, e.g. `rg:<release group>`), with tracks numbered `A1`, `A2`, `B1`... |
| **side** | One physical side of a record: the letter(s) of its track numbers (`A`, `B`, `AA`), or `?N` for a record whose catalog numbering has no letters (`1`, `2`, ... : the Nth physical side heard). |
| **play** | One continuous play of (usually) one side, from music starting to the silence that ends it. The fingerprint store's tables and the archive call a play a **take** (schema history); `play_id` in events. A play has its own clock starting at 0. |
| **track** | A song within a play, between two gaps (or between a gap and a side edge). |
| **mark** | A point on a play's clock where a track starts, and how it is known: `gap` (silence), `local` (fingerprint match), `recognizer` (e.g. Shazam with a song offset), `length` (inferred from the published length). |
| **prints** | Fingerprint hashes with times, extracted from the play's audio as it streams in. No audio is kept by the identifier. |
| **published length** | A track's length in the catalog (`len`, seconds). A hint, never a fact: vinyl runs a few percent off. |

## <a id="interfaces"></a>Interfaces

**In:** audio, as 16 kHz mono (the local stream or an ALSA device: [section 8](#live)), the catalog (`catalog.json`: which records exist, their tracks
and lengths), `announce` ("I'm putting this on"), `labelPlay` / `restorePlay` (a person's decisions).

**Out:** events on the feed ([events.md](events.md)): `stream.changed`, `play.started`, `track.started`,
`track.identified`, `play.ended`, `play.labelled`, `play.rejected`, `play.restored`, `record.detached`. Operations
([api.md](api.md#identifier)): `getState`, `announce`. Plays are stored by the fingerprint store
([prints.md](prints.md)): the identifier opens each play there, streams its prints, queries it, and closes it. And the **side
state** the archive recorder follows (which play is building, when it closes, its record and side): see
[archive.md](archive.md).

The identifier never blocks the audio path: outputs (stream titles, notifications, the feed) are queued and sent from
other threads, and events wait in an outbox (`[identifier] outbox_max`) while web-api is unreachable.

## <a id="modes"></a>Modes

| Mode | Config | First play of a side | Later plays |
|---|---|---|---|
| **local only** (default) | `[identifier] recognizers = []` | Unnamed: tracks start, the play is stored `pending`, a person labels it (`labelPlay`, or answering the catalog's question), then it is attributed. | Named from its own prints, usually within ~15 s of a track starting. |
| **with a recognizer** | `recognizers = ["shazam"]` (opt-in; unofficial API, personal use) | Named by the recognizer; the record follows from the song titles. | Local prints first; the recognizer only when the prints don't know the record. |

Everything below applies to both; the recognizer-only parts say so. Separately, `[identifier] mode` is `live` (the
identifier) or `shadow` (beside another identifier on the same library, storing nothing: [section 8](#live)).

## 1. <a id="segmentation"></a>Levels and segmentation

The identifier measures the RMS level of every **0.5 s window** in dBFS and decides, window by window, whether it is
sound or quiet. Thresholds are **relative** to how loud this record is playing and to what silence sounds like here,
because both vary by record, cartridge, mixer and room.

| Quantity | Rule |
|---|---|
| **music level** (`music_db`) | 75th percentile of recent music windows (needs 20; until then −30 dBFS). |
| **sound level** (`ref`) | 75th percentile of the last 120 windows above the floor (needs 20). |
| **noise floor** (`floor_db`) | `max(FLOOR_DB, median(levels heard in recent long silences) + NOISE_MARGIN_DB)` once 6 such levels exist, else `FLOOR_DB` (−70). |
| **quiet threshold** | `max(floor, ref − DROP_DB)` (`DROP_DB` = 18). A window below it is quiet. |
| **between sides** | after a side ends, a window counts as sound only if it is within `SIDE_START_DROP_DB` (24) of the music level. |

Then:

- **Gap = track boundary**: `GAP_SECS` (1.5 s) of continuous quiet. The next sound starts a new track.
  A gap can also be a quiet passage inside a song, so the live loop holds the new track's `track.started` until the
  track is named. If the name is the song from before the gap, the gap folds back in: no event, no boundary mark.
  Any other name announces the start with the gap's time. A start still unnamed after `hold_start_s` (90 s), at the
  next gap, or at the play's end is announced anyway. (Found in the first play of the shadow-mode soak before the cutover: Risingson's two quiet
  breaks split it into three tracks.)
- **Side over**: continuous quiet of `SIDE_END_SECS` (10 s), or `SIDE_MORE_SECS` (20 s) when the record is known and
  has another track after the current one **on the same side**. The play closes at the moment the wait is reached,
  and its measured length excludes that trailing silence.
- **A new play** starts at the first music window after a side ended (or at start-up).

Why each rule exists:

- **Relative quiet threshold, not a fixed one.** A quiet intro at −36 dB on a record playing at −20 is 16 dB down:
  music, not a gap ([case](#cases) `segment-quiet-intro-does-not-split`).
- **The noise floor follows the measured silence (2026-12-06).** With a second deck's mixer channel open, idle hum
  sat at −64.6 dB, above the fixed −70: after a side ended the hum counted as sound, a phantom play started and
  silence never came.
- **Between sides only near-music level counts (2026-12-08).** Run-out-groove noise at −55 dB cleared the noise floor
  and opened a 5-minute phantom side with 5 recognizer calls. Silence, run-out and a resting needle never start a
  side (`segment-run-out-never-starts-a-side`).
- **10 s, not 20, by default (2026-12-06).** Deck switches and restarts with 13–17 s pauses ran two records into one
  play.
- **…but 20 s when the record has more on this side (2026-12-07).** A 14 s pause inside *Dead Serious* side B closed
  the side mid-way. **The longer wait needs the record to be known** (2026-12-19: *Baselines* side A has 12–13 s
  pauses between tracks; the record wasn't in the catalog yet, so the 10 s rule split one side into three plays:
  `segment-long-pause-splits-an-unknown-record`, `segment-long-pause-on-a-known-record`). An
  [announcement](#announce) makes the record known from the first second.
- **A side that goes on after its end joins the play before (decision 82).** Quiet passages in classical sides
  and long gaps between tracks still end a play now and then (2026-12-24: Pavarotti's *O Holy Night* side A became
  four plays; 2026-12-21: *The Crow* soundtrack three). A play starting within `rejoin_s` (90 s) of one ending, whose
  first named record is the same record and side, with its songs coming after that play's in order (or the play
  before named no record but its songs fit before these), is that side going on: its `track.identified` events
  carry `continues` (the play it goes on from, so a chat card or a listing stays one), and when it closes the
  identifier asks the store to join it into that play (`joinPlays`). A replay of the side, a skip back, another
  record or another side stays a play of its own. Not when the play was split for a record change.

## 2. <a id="identification"></a>Naming a track

### Local prints first

While a track is unnamed, the identifier queries its own library every `LOCAL_EVERY` (5 s), starting `LOCAL_MIN_AGE`
(6 s) into the track.

- **Two in a row.** A match counts only when two consecutive confident results agree (same play of the same side,
  consistent offset). One lucky hit is not a name.
- **Thin clips wait.** A clip with too few *rare* prints (nothing distinctive yet: a drum intro, a held note) is not
  looked up at all; the identifier tries again in `LOCAL_THIN_RETRY` (2.5 s) with more audio.
- **Speed tolerance.** Fingerprint hashes encode exact frequencies, so a turntable 0.5% off would miss. A query is
  re-hashed over a speed grid (−1.5%..+1.5%); the winning speed is reported and stays stable for the whole play.
- **Rare prints first (2026-12-06).** Common hashes (mains hum harmonics, a held tone) match everywhere and cost most
  of a lookup. Queries run in passes: rare prints scoped to the current record's sides, then rare prints everywhere,
  then all prints only if the best so far was close.
- **Then follow, don't poll.** Once matched, the published length (scaled by how this record measurably runs) says
  when the track should end; the next check is `LOCAL_AFTER_END` (4 s) after that, not every 5 s.
- **Back off** after `LOCAL_MISSES` (3) misses in a row (`LOCAL_BACKOFF`, 30 s): the record probably isn't in the
  library. With a recognizer: once it names a record that has **no** stored play of this side, local lookups stop for
  the rest of the side (they cannot succeed).

### Recognizer (with a recognizer only)

- **When.** At 8, 30 and 60 s into a track (20, 35, 60 s when the library has prints, so local checks at 6/11/16 s
  get their chance first). Re-check mid-track every `RECHECK_SECS` (150 s) to catch segues, unless the length
  schedule below applies. A call that hangs is abandoned after 30 s.
- **Length schedule.** When the recognizer says where in the song the clip started, the next ID is scheduled for just
  after the song should end (`LEN_ID_AFTER`, 12 s), so first plays of gapless sides still announce on time. The
  measured/published length ratio is learnt per play within 0.9–1.1.
- **A second opinion before announcing.** A name that *doesn't continue* the record already known for this side, or
  is on *none* of your records, is held and re-checked ~15 s later; only a repeat is announced.
- **Samples are not record changes (2026-12-06).** A song on none of your records while one of them is playing is a
  sample or interpolation the recognizer latched onto (Otis Redding's "The Happy Song" inside *Dead Serious*): keep
  the record and side; don't wipe them.
- **No match after all tries, record known:** announce the record's next track as *probably* that song.

### Announced and manual

An [announcement](#announce) or a person's `labelPlay` names the record; tracks are then named from the record's
track list as gaps arrive (`method: announced` / `manual` in `track.identified`).

## 3. <a id="resolution"></a>Which record, which side

### Matching a title

A heard title answers to a catalog track when their **keys** match. A key is the title lower-cased, accents folded,
apostrophes dropped, Unicode hyphens and dashes read as spaces, `&` read as "and", punctuation collapsed to spaces, with these removed:
parenthesised or bracketed parts (`(Remastered 2024)`, `[Live]`: 2026-12-20, the recognizer named *Add It Up*'s
"Country Death Song" from the remastered compilation, `title-edition-tag-ignored`) and a trailing ` - … remaster / version / edit /
mono / stereo / live / mix` part. A catalog title also answers to each of its ` / ` parts.

- **Exact key** = strong match (2). **Near spelling** = weak match (1): both keys at least 8 characters, the same
  digits, and at most one edit per 8 characters. Otherwise no match (0).
- Why the parts: "Can It Be All So Simple / Intermission" must match the recognizer's "Can It Be All so Simple"
  (2026-12-06: it didn't, the song was held as not owned, and the next guess, a sample, was announced:
  `title-slash-parts`).
- **Other names in brackets (decision 82).** A catalog title's bracketed part of two words or more that isn't a
  version note (live, remix, edit, remaster, feat., demo, instrumental, …) is another name for the song:
  "Cantique Noël (O Holy Night)" answers to "O Holy Night".
- **Catalogue numbers.** A heard title is also tried without a trailing catalogue number (Op., D., BWV, K., Hob.,
  RV, …): "Panis Angelicus, Op. 12/v" answers to "Panis Angelicus" (2026-12-24: neither matched, the record stayed
  unknown and the 10 s rule cut its side into four plays). A classical "Work: Movement" title is also tried as the
  movement alone, when that is 8 characters or more ("… sulla croce: Qual Ciglio Candido").
- Why near spellings: "Dums Dums" vs the catalog's "Dum Dums" (`title-near-spelling`). Why the digit rule:
  "Revolution 1" is never "Revolution 9" (`title-digits-must-agree`).

### Matching a record

Records credited to **Various Artists** are tried only when no record by the heard artist fits the songs (decision 82): a soundtrack's songs each name their own artist, so they never matched it, and trying it last means a compilation never takes a song from the artist's own record.

A play's record is the owned record on which **every** song heard so far on this side appears, **in track-list
order** (positions strictly increasing; the play may start anywhere: a needle dropped mid-side is fine,
`record-mid-side-needle-drop`), and on a lettered record all on **one side**: two songs on different sides can't follow each other in one play (2026-12-23: *Add It Up* fitted "Blister in the Sun" (A3) then "Kiss Off" through its D1 "Kiss Off (live)", and looked settled on the Violent Femmes debut, `sequence-songs-must-share-a-side`). The record's artist must contain the heard artist's first credited name: the heard
artist is cut at the first `&`, `and`, `feat.`, `ft.`, `featuring`, `x`, `with` or comma, and keyed like a title
(`record-featured-artist`).

- **One record fits:** that record.
- **None fits** with more than one song heard: the side restarts from the latest song (skipped ahead, or a new
  record on the same play: see record changes below).
- **Several fit** (the same song on an LP and on a compilation you also own): prefer, in order,
  1. the **announced** record ([announcements](#announce)), then
  2. the only record where the songs heard back to back are **adjacent tracks** (A3 then A4, not 1 then 9;
     `record-tie-broken-by-adjacent-tracks`);
  3. the only record where the first song **starts where it was heard** (decision 75): the side's published lengths
     before it add up to how far into the play it started, within 30 s + 5 %. A lettered record's side starts at its
     first track; a letterless one's sides are unknown, so any earlier track may open the side. It decides only when
     every other record is known not to fit (a missing length keeps the tie). 2026-12-25: *Pom Pom* side 1 opened
     with "Sugar Water" and was named *Viva! La Woman*, where it is A3, 6:24 into the side
     (`record-tie-broken-by-where-the-song-starts`, `record-tie-start-mid-side-fits-the-lp`,
     `record-tie-start-unknown-lengths-stays-undecided`);
  4. the record whose previous side ended less than `FLIP_SECS` (600 s) ago: a side starting soon after one ended is
     almost always the other side of the same record;
  5. the record of the labelled play whose prints matched (local only);
  6. otherwise **no record yet**: wait for a song that tells them apart.

  A preference is used only if it fits; it never overrides the songs (`record-announcement-that-does-not-fit-is-ignored`).
  2026-12-20: "Country Death Song" is on both *Add It Up (1981–1993)* and *Hallowed Ground*; side B of *Add It Up*
  went five minutes with the compilation's name from the recognizer and no record, until "Black Girls" decided it
  (`record-tie-is-undecided`, `record-tie-broken-by-the-flip`, `record-tie-broken-by-an-announcement`).
- **A single and the LP it came from** tie the same way: "Hindsight" alone fits both *Baselines* and the
  *Hindsight / Uprising* 7" (`record-single-and-lp-tie`); "Activate, Work Song, Hindsight" is only the LP.

**The side** is the letter of the matched tracks' numbers (`A3` → `A`). For a letterless record (`1`..`N`), a play
joins the `?N` side whose identified tracks overlap its own, or starts a new `?N`; tracks filled in from published
lengths don't count toward the overlap (2026-12-08: all plays of such a record competed for one side's slots).

### Keeping a record through a side

Songs arrive one at a time, from the **sources** the config enables: `local` (your own labelled plays' prints,
always on) and each of `[identifier] recognizers` (none by default). A song from a source that isn't enabled is
ignored (`sequence-local-only-ignores-recognizers`). A local match names the record of the labelled play its prints
matched; that record breaks a tie after the announced record and the flip. Prints that match a play with no record
name nothing (`sequence-unlabelled-play-names-nothing`).

**Local only** therefore attributes nothing that wasn't labelled first: a song is named only when its audio matched
a play you labelled, of a record you own, so a record you don't own is never named and a new record stays unknown
until you label its play. The limit is the audio itself: two owned records that share a recording (an album and
its compilation) can't be told apart by one song. Songs in order, the announced record or a quick flip decide.

A record is **provisional** until `SETTLED_FIT` (2) songs of the side fit it in order, and **settled** after.

- A song on none of your records while a **provisional** record plays drops it: one fingerprint match is one
  recording, and the same recording is on the album you haven't catalogued yet (2026-12-23: the Violent Femmes
  debut's first song matched a labelled play of *Add It Up*, and every later song was "not on any record you own -
  keeping Add It Up", `sequence-one-local-song-is-provisional`).
- A **settled** record is kept through `KEEP_MISFITS` − 1 (1) such songs: a sample or a misidentification, not a
  record change (2026-12-06: Otis Redding's "The Happy Song (Dum-Dum)" mid *Dead Serious* wiped the record,
  `sequence-settled-record-keeps-through-a-stray`). The next one drops it (`sequence-dropped-record-is-not-retaken`).
- It is dropped at the first such song when a recognizer has named the same **other album** `KEEP_ALBUM_VOTES` (2)
  times on the side: the recognizer's own album credit, never the record the identifier itself announced
  (2026-12-23: every song was credited to *Violent Femmes* while *Add It Up* was kept,
  `sequence-recognizer-album-votes-drop-a-record`).
- A dropped record isn't taken again on that side, even when a later song is on it: the side starts over from the
  song that dropped it.

### Record changes within a play

If a different owned record starts on the same play (a second deck, a quick swap, a crossfade), the identifier
notes where to cut: the gap before the new record's first track, else that track's estimated start. The play is
split there when it closes, and each part is labelled with its own record.

Two more cuts (decision 89), so one play can't hold a record plus whatever was played around it:

- **A side can't start before its first track.** When a record settles, the first of its songs heard must start no
  later than the side's tracks before it add up to (start tolerance as above). Later than that, something else
  played first: the play is cut where the side began, and the part before stays unnamed (2026-12-21: take 441,
  fifty minutes of 45s, had Def3's *Small World* heard from 28 minutes in and was filed as that record,
  `sequence-a-side-that-begins-late-splits`). Heard where the side puts it, or earlier (a needle dropped mid-side),
  is no reason to cut (`sequence-a-mid-side-start-is-not-late`). Unknown lengths before the song: no check.
- **Leaving a settled record ends it.** When a settled record is dropped (songs on none of your records, a
  recognizer naming another album) or the side starts over undecided, the play is cut at the first song since the
  last one that fit (`sequence-leaving-a-settled-record-splits`); the part after waits like any unnamed play. A
  provisional record is dropped without a cut: one song is too little to say where it ended.

The matcher reports these as a step's `split` (`rule`: `late_start` | `left_record`, `at`); `python -m
needlestack.identifier.replay` replays the rules over the archive's takes and lists what they would change.

## 4. <a id="announce"></a>Announcements ("I'm putting this on")

Someone says which record is going on: the console's **I'll put it on** for a request, or `announce`. The
announcement:

- applies to the **current** play if one is running and has no record yet, else to the **next** one;
- is a **preference, not a fact**: it breaks ties and makes the record known for side-end timing, but songs that
  don't fit it still win (needle on the wrong record, a change of mind);
- works **wherever the needle lands**: any side, any track;
- lapses when that record has been recognised (the request is then fulfilled), when it is withdrawn, or after
  `ON_DECK_SECS` (45 min) without it playing.

On the page, an announced request shows as **on deck**: out of the queue, above it. Withdrawn or lapsed, it goes back
into the queue with its votes. A request closes as `played` when its record was recognised or it went on deck;
`dropped` only when declined (2026-12-20: every close said `dropped`).

The console (or `needlestack fill REQUEST turntable`) calls web-api's `fillRequest` (`how = turntable`), and web-api
calls the identifier's `announce` with the request's `record_id`; `needlestack announce` calls it directly.
`play.started` carries `announced` when it applies.

## 5. <a id="quality"></a>Judging a play

When a play closes and its record and side are known, every track's **measured** length (from its mark to the next)
is compared with its **published** length:

| Verdict | When | Counts toward coverage |
|---|---|---|
| `ok` | within ±`TRACK_TOL` (10%) | yes, capped at the published length |
| `partial` | the play began mid-song (mark before 0: needle dropped into it) | yes |
| `shifted` | a too-short and a too-long neighbour that **together** measure right: one boundary in the wrong place | yes |
| `inferred` | a short catalog track nobody named, placed by timing (below) | yes |
| `split` | a too-long track that is exactly itself plus the unnamed short tracks after it | yes, as its published length |
| `assumed` | its boundaries came from published lengths | yes |
| `unknown` | no published length | yes (uncapped) |
| `short` / `long` | outside ±10% (a skid or skip / a repeat or locked groove: `quality-skid-is-partial`, `quality-locked-groove-is-long`) | **no** |
| `cut` | the **last** track stopped early (needle lifted or skidded off) | **no** |

**Inferring short unnamed tracks (2026-12-20).** An intro or a 28 s interlude is too short for the recognizer and
for prints. Catalog tracks of at most `INTERLUDE_S` (90 s), all with published lengths, that are **missing** between
two named tracks (or before the first) are inferred when the stretch of the play where they belong measures their
combined published length (±10%, never stricter than ±3 s). A named track measured `long` by exactly the missing
short tracks after it (no gap was heard between them) is `split` at its published length. Longer missing tracks are
never inferred: an unheard *song* is not papered over. *Add It Up* side A had been provisional on every play (69%)
because of its 15 s "Intro" and 28 s "Gordon's Message"; with the rule it measures 98%
(`quality-interludes-inferred`, `quality-long-missing-track-not-inferred`).

**Coverage** = counted seconds ÷ the side's published length. It is not used when the catalog has no side letters
(the "side" would be the whole album) or fewer than half the side's tracks have lengths. **Verdict:**

- `suspect` when coverage < `MIN_COVERAGE` (75%);
- else `partial` if any track is `short`, `long` or `cut`;
- else `clean`.

The play's quality score is its coverage (or the counted share of the play when coverage isn't used). `play.ended`
carries the verdict.

## 6. <a id="lifecycle"></a>A play's lifecycle

```
building ──side over──▶ labelled        record + side known, not suspect (its prints match from now on)
                      ▶ provisional     suspect, but this side has no trusted play yet: matches on its clean tracks only
                      ▶ pending         record unknown (not in the catalog yet), or suspect while a trusted play exists
                      ▶ rejected        too short to keep (< RETAIN_MIN_S), discarded, or superseded
```

- **Doubtful prints are held.** Prints of `short`, `long` and `cut` tracks (for provisional plays also `assumed`) are
  moved out of matching (2026-12-06: a dusty stylus skidded three plays of *Led Zeppelin III* into the library).
  A person can `promote` a play to trust all of it.
- **Keep the best few.** Each side keeps its best `MAX_TAKES_PER_SIDE` (3) labelled plays, by quality score then
  newest; the rest are superseded (rejected, retained). The first trusted play of a side supersedes its provisional
  ones.
- **Every play ends up attributed (2026-12-08).** A play that isn't labelled keeps the marks it was heard with. When
  its record arrives in the catalog (or after each side, at start-up, and on every catalog refresh), it is labelled
  from those marks: the record with the most distinct heard titles (at least 2, or the only one), a unique best only.
  That record must also **explain the play** (decision 89): it holds more than half of the distinct titles heard, and
  the play fits on one of its sides (the keeper's limit: 1.25 x the side's catalog length + 90 s, else 10 / 15 / 32
  minutes by format). A play that no record explains stays pending, on Review. `play.labelled` with `how: attributed`.
- **Records that leave the catalog.** Missing from two catalog fetches in a row (never acted on when the catalog
  looks truncated: under 90% of the last one, or tiny), its plays are detached (`record.detached`) and wait to be
  re-attributed (an undone auto-commit, a renamed record).
- **Retention.** Rejected plays keep prints and marks `[prints] retain_days` (180) and can be restored; pending
  plays are kept `pending_days` (365).
- **A person's label wins.** `labelPlay` re-files a play whatever it was filed as before; the archive follows.

## 7. <a id="robustness"></a>Robustness

- **Restarts.** On shutdown mid-side the identifier saves what a restart needs; a restart within `RESUME_MAX_GAP`
  (60 s) continues the **same** play, advancing its clock by the audio missed. Longer, and the play is closed.
- **Locked groove.** The same audio repeating once per revolution (1.8 s at 33⅓, 1.33 s at 45) for ~17 s is
  reported (an output can flash a light or notify); the play continues.
- **Catalog unavailable.** Don't second-guess blind: with no catalog, every song counts as owned and nothing is
  detached.
- **Outputs are isolated.** A slow notifier or a dead stream-title target never delays the audio path or other
  outputs.

## 8. <a id="live"></a>The live loop

`needlestack.identifier.live.Live`, run by `python -m needlestack.identifier.server` (decision 68). It runs the
decision core above on live audio; these are the parts the sections above don't cover.

- **Audio.** ffmpeg turns `[identifier] audio` into 16 kHz mono: `stream` reads `urls.stream` (the local Icecast
  mount), `device` reads `[capture] device` (an ALSA tap shared with the encoder and the
  recorder). Not capture's session tap: it serves one reader, and that is a session.
- **One clock.** Every schedule (lookups, recognizer tries, predicted track ends) runs on the audio's own clock,
  seconds fed, not wall time: a recording fed faster than real time behaves as it did live. Tests and replays rely
  on it.
- **Prints.** One engine per play (`[identifier] engine`: Olaf through cffi from `olaf_dir`, version
  `<commit>-eps2`; the store refuses prints from another engine). Its output is identical to the earlier system's Olaf
  build, so a library it made keeps matching.
- **Building Olaf** (decision 103). Olaf isn't shipped with Needlestack; it is built where the identifier runs, from a
  pinned commit (`OLAF_COMMIT` in `needlestack.identifier.olaf_build`). `needlestack setup` offers to build it into
  `<data>/olaf` when `[identifier] olaf_dir` holds no build; by hand it is
  `python -m needlestack.identifier.olaf_build --out DIR` (run with the identifier's Python: the binding is built for
  it and cffi installed into it). It needs git, make, gcc and python3-dev, fetches the commit from GitHub, adds
  `-D_DEFAULT_SOURCE` for GCC 14, links the binding to `libolaf.so` beside it (`$ORIGIN`), writes `COMMIT`, and loads
  the result to check it. The same commit gives the same prints on any CPU (checked: an x86 build and an ARM build
  agree print for print). Changing the pin is a new engine version: every play gets fingerprinted again. Prints go to the store in numbered batches from a sender thread; a batch the store
  already has is acknowledged, not added twice, so a store restart mid-side loses nothing.
- **Play keys.** A play is opened as `ns-<start ms>-<nonce>`, the nonce per process: two identifiers sharing a
  clock never get each other's play. A key the store already knows is only reused by a resume.
- **The store down when a side starts.** Prints and events wait (the store is asked every 5 s); when it answers, the
  events go out in order with the play's id. After a minute the play is identified but not stored.
- **Closing** runs off the audio thread, retried for 15 minutes while the store is unreachable; `play.ended` carries
  the status and quality the store decided. Plays under `retain_min_s` are rejected at once.
- **Workers.** Lookups and recognizer calls run one at a time on a worker; the audio never waits for them. Events
  wait in the outbox (`<data>/outbox.sqlite3`; beyond `outbox_max` the oldest go).
- **Guesses.** When every recognizer try failed and the record is known: `track.identified` with `method: guess`,
  the record's next track. Outputs show it as *probably*; it is never stored as a mark.
- **Locked groove**: `groove.locked` and `groove.cleared` events. What to do about it (a light, a notification) is an
  output's business.
- **Side state** (`[identifier] side_state`): the file the archive recorder follows (format from the earlier system:
  `take`, `state` building/closed, `status`, `record_id`, `side`, `quality`, `marks`).
- **Restarts.** SIGTERM saves `<data>/resume.json`; a restart within `resume_max_gap` reopens the same play by its
  key and moves its clock on by the audio missed.
- **Recognizer plugins** declare `name`, `clip_s` (how much audio) and `offsets` (whether they say where in the song
  the clip starts: that enables the length schedule), and implement `identify(pcm, rate)`. `shazam` needs the
  `shazam` extra.
- **Shadow mode** (`mode = "shadow"`): a second identifier beside the live one, to try a change (a new engine
  setting, a tunable, a new version) on the same turntable before it goes live. It looks plays up in the library the live identifier owns and stores nothing: no
  `openPlay`, no identification log, no side state, and its lookups don't teach the store (`learn: false`); events go to `<data>/shadow-events.jsonl`, never to web-api.
  `python -m needlestack.identifier.compare --shadow <file> --feed <web-api or file>` pairs its plays with the real
  feed's by time and reports where titles, record and status agree, and how soon each track was named. That is how a
  change is checked against live plays before it replaces the live identifier (the rewrite itself was soaked this way
  from 2026-12-23 until the cutover).

### Local lookups: retry fast, stop on a decision (decision 70)

Lookups are cheap when they answer (a thin clip is turned away before the library is touched; a name stops at the
first speed that matches) and costly when they miss (every speed, then the common hashes). So the loop retries
cheap answers fast and lets misses pay for themselves:

- **Thin** (too little distinctive audio, typically a quiet intro): retry after `local_thin_retry`, never a miss, for as long as
  the intro lasts: a thin answer is turned away before the library is touched (about 10 ms on a Pi).
- **A long thin intro narrows the cutoff** (decision 71): each thin answer in a track lowers the distinctive
  prints a clip needs by `local_rare_step` (40, 35, 30 ... never below `local_rare_floor`, 15: fewer can't name a
  clip confidently), and it stays lowered for the rest of the track. A clip let in only by the lowered cutoff counts
  only when it names something; otherwise it's thin again, so needle-drop noise doesn't become costly misses.
- **Close** (scores `local_close_score` but isn't confident): retry at `local_every`, not a miss.
- **Miss**: the first `local_free_misses` (1) of a track retry at `local_every` (a clip straddling the lead-in and
  the first note often scores just short); after that wait `local_every + local_miss_k x (that lookup's seconds) x
  (misses in a row)`, at most `local_backoff`. The cost is measured on every lookup, so a small library (fast misses) keeps looking often on
  any hardware and a large one backs off on its own.
- **Stopping**: with a recognizer its decision stops local lookups (the side isn't in the library: for the side;
  no match after every try: for the track). Local only, `local_give_up_s` of misses stops them for the track (or
  side).
- **Naming** still needs two lookups in a row, but the same track of the same record twice is enough
  (`local_pair_by_title`): in repetitive music the best position lands on a repeat.

Replays of 30 archived sides (100 tracks the library can name, private copy of the library, lookups that don't
learn): with lookups every 3 s from 4 s into a track, named within 15 s 60 -> 75 of 100, median 12.0 -> 10 s,
p90 44.7 -> ~27 s, no wrong names. A shadow identifier logs its lookups to `<data>/lookups.jsonl` (it writes
nothing to the store).

### Print traces for training (decision 72)

`[identifier] traces = true` (off by default) keeps a **print trace** of every play in `traces_dir` (default
`<data>/traces`): each 0.5 s window's level and the engine's raw prints, a recognizer's answers, and the two minutes
of levels before the play; no audio. One gzipped JSON-lines file a play, a few hundred KB a side (format:
`needlestack.identifier.trace`).

Levels and raw prints are everything segmentation and local lookups use, so a trace can replay the lookup
schedule, the cutoff, naming, track starts and side ends against a library, the way the local-lookup rules
(decisions 70 and 71) were tuned from archived sides. It can't replay changes to the engine itself (other
Olaf settings, another engine: those need audio) or locked-groove detection. Traces are for training: the identifier
never reads them back, and nothing prunes them.

`traces_dir` can be a network share. **Writing never blocks the audio**: a thread of its own writes each trace and the
loop only queues lines; if the share stalls (a hard NFS mount waits for its server) and ten minutes of a play queue
up, the rest of that play is left out and its trace is closed as truncated once the share answers. While a trace is
open it is `<name>.jsonl.gz.part`, flushed every 30 s, and renamed when the play ends, so a trace a crash or restart
cut short is a `.part` nobody is writing. **A scan** finds those, keeps what is readable (up to the last flush) and
closes them with `"truncated": true` in the footer; one with nothing readable is set aside as `.unreadable`. It runs
at start-up, in the background, and from the identifier's **Scan print traces** action (its console card shows the
last scan). A `.part` touched in the last ten minutes, or open in this process, is left alone, so two identifiers
can share a directory.

## <a id="tunables"></a>Tunables

| Name | Default | Meaning |
|---|---|---|
| `WIN` | 0.5 s | level window |
| `FLOOR_DB` | −70 dBFS | always quiet below this (stylus up ≈ −79) |
| `DROP_DB` | 18 dB | quiet = this far below the sound level |
| `NOISE_MARGIN_DB` | 10 dB | sound = this far above the measured idle floor |
| `SIDE_START_DROP_DB` | 24 dB | between sides, sound = within this of the music level |
| `GAP_SECS` | 1.5 s | quiet this long = a track boundary |
| `hold_start_s` | 90 s | longest a gap's `track.started` waits for the track's name |
| `SIDE_END_SECS` | 10 s | quiet this long = side over |
| `SIDE_MORE_SECS` | 20 s | … when the known record has more on this side |
| `rejoin_s` | 90 s | a play starting this soon after one ended, with that side's next songs, joins it (decision 82) |
| `FLIP_SECS` | 600 s | a side starting this soon after one ended is likely its flip |
| `SETTLED_FIT` | 2 | songs in order that settle a side's record (`[identifier] settled_fit`) |
| `KEEP_MISFITS` | 2 | songs on none of your records that drop a settled record (`keep_misfits`) |
| `KEEP_ALBUM_VOTES` | 2 | a recognizer naming another album this often drops it sooner (`keep_album_votes`) |
| `ON_DECK_SECS` | 2700 s | an announcement lapses after this |
| `LOCAL_EVERY` / `LOCAL_MIN_AGE` | 3 s / 4 s | local lookups while a track is unnamed |
| `local_thin_retry` / `local_thin_max` | 1.5 s / 0 | a thin lookup retries soon and never counts as a miss; `local_thin_max` > 0 backs off after that many in a row (0 = never) |
| `local_rare_start` / `local_rare_step` / `local_rare_floor` | 40 / 5 / 15 | each thin answer in a track lowers the cutoff by the step, to the floor, for the rest of the track; step 0 = never |
| `local_free_misses` | 1 | misses in a track that retry at `local_every` before the cost-based backoff |
| `local_close_score` | 15 | a close miss (this score, not confident) retries at `local_every`, uncounted |
| `local_miss_k` | 4 | after a miss wait `local_every` + k × the miss's own seconds × misses in a row, at most `local_backoff`: observed latency, not a hardware or library constant |
| `local_pair_by_title` | on | two lookups naming the same track of the same record name it, positions aside |
| `local_stop_on_recognizer` | on | a recognizer's no-match after every try stops local for the track |
| `local_give_up_s` / `local_give_up` | 120 s / track | local only: that long with nothing but misses stops local for the track (or side) |
| `join_break_s` | 30 s | breaks this close share one wait for the name |
| `LOCAL_MISSES` / `LOCAL_BACKOFF` | 3 / 30 s | back off when the library doesn't know the record |
| `ID_AT` | 8, 30, 60 s (20, 35, 60 with prints) | recognizer tries into a track |
| `RECHECK_SECS` | 150 s | mid-track recognizer re-check |
| `TRACK_TOL` | 10% | measured vs published track length |
| `INTERLUDE_S` | 90 s | unnamed catalog tracks this short may be inferred |
| `MIN_COVERAGE` | 75% | below this a play is suspect |
| `MAX_TAKES_PER_SIDE` | 3 | labelled plays kept per side |
| `RESUME_MAX_GAP` | 60 s | a restart this short continues the play |

## <a id="cases"></a>Decision cases

Fixtures in `contracts/examples/identifier_case/`; `tests/contract/test_identifier_cases.py` checks they are valid,
that each is listed here, and runs them against every implementation that exists. Records are ones the author owns;
lengths are the catalog's.

| Case | Section | What it pins |
|---|---|---|
| `title-slash-parts` | [titles](#resolution) | a catalog title answers to each ` / ` part |
| `title-edition-tag-ignored` | [titles](#resolution) | `(Remastered 2024)` is not part of the title |
| `title-remaster-suffix-ignored` | [titles](#resolution) | ` - 2011 Remaster` is not part of the title |
| `title-unicode-hyphen` | [titles](#resolution) | `T‐Neck` (U+2010) is `T-Neck` |
| `title-near-spelling` | [titles](#resolution) | one edit in 8+ characters is a weak match |
| `title-short-near-spelling-is-no-match` | [titles](#resolution) | under 8 characters, spelling must be exact |
| `title-digits-must-agree` | [titles](#resolution) | different digits never match |
| `record-tie-is-undecided` | [records](#resolution) | a song on two owned records names neither |
| `record-tie-broken-by-the-flip` | [records](#resolution) | the record whose side just ended wins a tie |
| `record-tie-broken-by-adjacent-tracks` | [records](#resolution) | back-to-back songs that are adjacent tracks pick that record |
| `record-tie-broken-by-where-the-song-starts` | [records](#resolution) | a song opening the play picks the record where it opens a side |
| `record-tie-start-mid-side-fits-the-lp` | [records](#resolution) | a song minutes in picks the record whose side puts it there |
| `record-tie-start-unknown-lengths-stays-undecided` | [records](#resolution) | start time decides only when every other record is known not to fit |
| `record-tie-broken-by-an-announcement` | [records](#resolution), [announce](#announce) | the announced record wins a tie, before the flip |
| `record-announcement-that-does-not-fit-is-ignored` | [announce](#announce) | songs beat announcements |
| `record-stale-flip-is-no-preference` | [records](#resolution) | a side that ended over `FLIP_SECS` ago doesn't count |
| `record-mid-side-needle-drop` | [records](#resolution) | a play may start anywhere on a side |
| `record-out-of-order-does-not-fit` | [records](#resolution) | songs must follow the track list |
| `record-single-and-lp-tie` | [records](#resolution) | a single and its LP tie on the shared song |
| `record-lp-songs-decide` | [records](#resolution) | a song only on the LP decides it |
| `record-featured-artist` | [records](#resolution) | "X feat. Y" matches a record by X |
| `sequence-songs-must-share-a-side` | [records](#resolution) | songs on different sides of a lettered record don't fit together |
| `sequence-one-local-song-is-provisional` | [records](#resolution) | one print match is provisional: the next song not on it drops it |
| `sequence-settled-record-keeps-through-a-stray` | [records](#resolution) | a settled record survives one song not on any record |
| `sequence-a-side-that-begins-late-splits` | [records](#resolution) | a side's first track heard late: the play is cut where the side began |
| `sequence-a-mid-side-start-is-not-late` | [records](#resolution) | a song heard where its side puts it is no reason to cut |
| `sequence-leaving-a-settled-record-splits` | [records](#resolution) | a dropped settled record ends at the first song not on it |
| `sequence-dropped-record-is-not-retaken` | [records](#resolution) | a second stray drops it, and it isn't taken again on the side |
| `sequence-recognizer-album-votes-drop-a-record` | [records](#resolution) | a recognizer naming another album twice drops it sooner |
| `sequence-local-only-ignores-recognizers` | [records](#resolution) | a source that isn't enabled is ignored |
| `sequence-unlabelled-play-names-nothing` | [records](#resolution) | prints of an unlabelled play attribute nothing |
| `segment-quiet-intro-does-not-split` | [segmentation](#segmentation) | 16 dB down is music |
| `segment-gap-is-a-track-boundary` | [segmentation](#segmentation) | 1.5 s of quiet = a gap |
| `segment-long-pause-splits-an-unknown-record` | [segmentation](#segmentation) | 10 s ends the side when the record is unknown |
| `segment-long-pause-on-a-known-record` | [segmentation](#segmentation) | 20 s when the known record has more on the side |
| `segment-known-record-last-track` | [segmentation](#segmentation) | on the side's last track, a known record waits only 10 s |
| `segment-run-out-never-starts-a-side` | [segmentation](#segmentation) | between sides, run-out noise isn't sound |
| `quality-clean-side` | [judging](#quality) | every track within 10% |
| `quality-interludes-inferred` | [judging](#quality) | *Add It Up* side A: intro + interlude inferred, 98% clean |
| `quality-long-missing-track-not-inferred` | [judging](#quality) | an unheard song stays unheard: suspect |
| `quality-shifted-boundary` | [judging](#quality) | short + long neighbours that sum right |
| `quality-skid-is-partial` | [judging](#quality) | one short track, coverage still above 75% |
| `quality-last-track-cut` | [judging](#quality) | the last track stopping early is `cut` |
| `quality-locked-groove-is-long` | [judging](#quality) | a track running 50% long |
| `quality-needle-dropped-into-a-song` | [judging](#quality) | a play starting mid-song is `partial`, still counted |

## <a id="differences"></a>History: what changed in the rewrite

How Needlestack's identifier differs from the system it replaced at the 2026-12-28 cutover. Kept as history: every
right-hand entry is how it works now.

| The earlier system | Needlestack |
|---|---|
| Read the live MP3 stream back from Icecast | the same by default; or an ALSA device (`[identifier] audio`) |
| Recognizer always on | local only by default; recognizers opt-in |
| Called outputs directly (stream titles, notifications, lights) | emits events; outputs are separate subscribers |
| On-deck record shared through a file | web-api `fillRequest` → identifier `announce` |
| Wrote a side-state file for the archive recorder | the same file (`[identifier] side_state`) |
| Catalog fetched from the published site every 10 min | reads the catalog component's `catalog.json` (`getCatalog`, every 10 min) |
| Tunables in environment variables | `[identifier]` config keys, defaults as above |
| Songs on different sides of a lettered record could fit it together | they must share a side |

Settled in the rewrite: `getState` reports the segmenter's music level and noise floor (`music_db`, `floor_db`); a
recognizer plugin declares `clip_s` and `offsets` ([section 8](#live)). Still open: whether `INTERLUDE_S` should
scale with the side's length.
