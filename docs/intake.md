# Intake (optional)

Photos of records you own become catalog records (decision 59). Take a photo from the console's **Intake** page
(or `needlestack intake upload FILE…`): four 45s laid two by two, one label close up, or an LP sleeve. The intake
component finds each label and sleeve, cuts it out, reads it, and groups what it read into records. You check each
record, fix what was misread, and **file** it: the catalog finds it at a source (MusicBrainz, Discogs) or makes it
from what's printed, and it goes straight into your records (decision 97): Review doesn't ask again.

## How a photo is read

`[intake.reader] kind`:

- `manual` (the default): nothing is read. Each photo is one item and you type what it is. No model needed.
- `openai_compat`: a vision model behind any OpenAI-compatible chat API. A local server is the intended setup (for
  example Lemonade or llama.cpp's server with a Qwen-VL model); a hosted API with `api_key_env` is an opt-in.

Two passes: the whole photo (shrunk to `find_size`) gives a box and type (label or cover) for everything visible;
then each crop is cut at full resolution and read alone (at `read_size`): artist, title (a single's song on that
side, or the album), side letter, label, catalog number. Reading a crop alone is what makes small print readable:
asking for everything from the whole photo invents text.

A label carries many names and numbers, and the ones that aren't the artist, title or catalog number used to be
taken for them (a matrix number as the catalog number, most often). So a label is read field by field (decision
96): besides those five, the matrix number, playing time, RPM, writers, publisher, producer, "from the album", year,
whether it's a promo ("promotion copy", "not for sale", "DJ copy"), stereo or mono, and any other text or stickers.
A catalog number that is the matrix number is dropped. The extra fields are kept with the read; every number read is
sent with the lookup, and a promo's flag lets its two sides pair.

Not every "cover" the model finds is one (decision 94). A plain or company sleeve (Atlantic, MGM, Capitol, a dealer's
ad sleeve) looks like an album cover from above, with the record's label showing through its hole. So a cover box
with a label's centre inside it is that record's own sleeve: it isn't a record and isn't read. A real picture
sleeve is sized against the labels in the same photo: about twice a label across is a 7", three times or more an
LP. A sleeve alone in a photo is an LP until you say otherwise.

Measured on 14 photos of 4 singles each (a local 35B-A3B vision model, thinking off; `needlestack.intake.evaluate`,
below): every label and picture sleeve found, artist right on 52 of 54 reads, title 54 of 55, catalog number 38 of
43, about 3.5 s a label. Which way is up is the weak spot, so each crop has a turn button (and "read again").

## Records from labels

Each label or sleeve is an item. Items that arrived within `pair_window_h` are put together into one record
(decision 93) when:

- **A single's two labels**: one label each, from **different** photos (you can't see both sides at once), different
  songs, the same artist (a letter or two misread is still the same: "Squirrely" / "Squirrelly"), and the same or
  nearly the same catalog number. When the catalog numbers were misread, the same record company is enough, but only
  if no other record fits as well. Two labels that both say "side A" are two singles.
- **A picture sleeve and its record**: the same artist, and the same catalog number or the same song (read a little
  differently: "Sing Me All the Love You've Got" / "Give Me All the Love You've Got"). The sleeve can be in the same
  photo as the record.
- **A promo's two sides with the same song** (a stereo side and a mono side): both read as promos, or one stereo and
  one mono, and the same catalog number (or, when one wasn't read, the same matrix number).
- **A sleeve's front and back**: different photos, the same catalog number, and the same artist or title.

When two records fit equally well, nothing is joined: you choose. Side letters (labels only) come from what's
printed, else the catalog number's last letter, else the order they arrived. Anything can be merged or split by
hand, and every field edited; a record you edited is never joined automatically. On start, intake tidies what's still
open and unedited once more, so records read before an upgrade get the same treatment: own sleeves are dropped
(a record that was only an own sleeve goes, the rest are refilled from their labels and looked up again), picture
sleeves get their size, and records are paired again.

## Filing

`fileIntake` sends the record to the catalog's `proposeRecord`:

- already yours (its songs fit a record in the catalog, or the album is there) -> nothing is added, and it says so;
- a single: the source's record carrying both songs, else Discogs by song (decision 50), else a local 7" from the
  labels;
- an LP (or a 12"): found by artist and title; else, when you typed its tracks, a local LP named as its sleeve
  says, with those tracks (below); else refused, asking for its tracks (and, with lookups on, offering
  `needlestack add URL`).

Filing from the Intake page is a pick: when a record has been read (and again each time you save a change) the intake
component asks the catalog to **look it up** (below), and the card lists what was found, best first, each with its
reasons. One click on the right one adds it; "None of these: add it now, as printed" makes a local 7" from the
labels (for an LP, from its title and the tracks you typed); a pasted link files that. Only when there's no lookup (nothing read yet to look up by, or the catalog didn't
answer) is the old **File it** button there, which takes the first match.

It goes straight into your records (decision 97): you have it in hand and you filed it, so Review doesn't ask
again. Its evidence says "from your photo: …"; a record filed by mistake is removed from its Library page. The photo
of the A side (or the sleeve) becomes a cover option (`listCoverOptions`, "your photo of it"), and the cover when the
source has none.

Filing claims the record first (status `filing`), so filing it twice at once (two tabs, a double tap) makes one
catalog record: the second gets a 409 "being filed right now", as do edits, joins and set-aside while it is filed. A
file the catalog refuses, or that fails, leaves it `open` for another try; one cut short by a restart comes back
`open` with a note to check the catalog has it before filing again.

Photos are bounded before they are decoded: at most `[intake] max_photo_mb` (25) bytes and 100 megapixels (from the
image header); a bigger one is a 413 with its size. A JPEG is decoded at a reduced scale when it is bigger than
needed.

## An LP typed by hand

A sleeve's photo gives the artist and the title; the tracks are on the back, so you type them, one side at a time:
`updateIntake` `tracks` (a list of sides, each `{"side": "A", "text": "one track per line"}` or a `tracks` list;
the same sides as a record typed by hand, [catalog-sources.md](catalog-sources.md#offline-no-lookups)), or
`needlestack intake edit ID --tracks A "Call Me the Breeze 2:39" "Call the Doctor" --tracks B "Magnolia 3:24"`.
They're kept with the intake record (`tracks` on its card), replaced each time you send them, and cleared with
`null`. They go when the record goes (its photos deleted or read again); merged into another record, they go with
it, unless that one has tracks typed already (its own are kept). Intake record ids are never reused. Filing it as printed (`fileIntake` `ref: "printed"`, `needlestack intake file ID --printed`) makes a local
LP called what the sleeve says, with those tracks; so does File it when nothing is found. With `[catalog] lookups =
[]` nothing is looked up at all: intake doesn't ask, and every record is filed as printed.

## Looking a record up (decision 73)

`lookupRecord` finds the records something could be, from whatever is known about it, and ranks them:

- **heard:** a Review item's songs in play order and the play's length. When the play just before or after (within
  20 minutes) was by the same artist, its songs count too: the record was turned over.
- **printed:** artist, title, label, catalog number, kind, and the songs on the labels (from a photo, or typed).

The searches are the automatic path's (the album the recognizer named, Discogs by track, the artist's MusicBrainz
albums carrying the songs in order) plus the printed title and a **catalog-number search** (Discogs, then
MusicBrainz releases: the pressing itself). Unlike the automatic path, nothing stops at the first hit: up to ten
records are fetched and each is scored with Review's own scoring (songs on one side, in order, side length against
the play), plus the catalog number (+0.25), the title as printed (+0.15), the artist as printed (+0.1), songs on the
labels (up to +0.3), the other side's songs (up to +0.15), and a kind that doesn't fit (a 7" photo, an LP record:
-0.1), and no vinyl pressing listed (-0.25: never `best`, this is a vinyl library). One catalog number is often a
dozen reissues of the same record: two are fetched per title, and pressings that read alike are listed once ("N other
pressings like it"). `best` marks an option at 0.45 or more and 0.12 ahead of the next that isn't another pressing of
it (the same artist and the same songs).

What photos showed (decision 95): Discogs matches catalog numbers loosely, and a misread one finds a page of other
records. So the search by song always runs when songs were read, its hit (checked to carry every printed song, by the
artist) is fetched first, and a single's songs are also searched together as free text, which is what a person
types, and finds what the strict artist field doesn't ("With the DeLons"). A catalog-number hit whose pressing
carries a different number counts half (+0.125, "catalog number like ..."); a 7" whose two printed songs are both on
it scores +0.15 ("both sides as on the labels"). Each Discogs pressing carries its labels, catalog numbers and
matrix / runout text, and a number or record company read from the photo that is on it counts: the catalog number
(+0.25 when not found by it already), a matrix number (+0.25), the record company (+0.1). A 7" picture sleeve's title
is looked up as a song.

## Scoring intake against photos you know

`python -m needlestack.intake.evaluate --truth truth.json --photos DIR [--lookup] [--wrong] [--json OUT]` runs photos
whose contents you know through a scratch intake (nothing live changes) and scores each stage: labels and picture
sleeves found (and anything extra), each field read, records whole / split / mixed and their kind, and with
`--lookup` whether each record's lookup picked the right record, offered it in the top three, or didn't find it.
Every reader answer is cached by prompt, model and image, so a change to pairing or lookups re-runs in seconds and a
prompt change re-reads only what it changes; lookups keep the catalog's HTTP cache beside it. The truth file format
is in the module's docstring. Run it before and after a change to the reader, pairing or lookups. The automatic adds keep their own, cheaper
order (they run on every recognized song); a lookup costs a few seconds to a minute (MusicBrainz allows one request a
second), so it runs in the background and the card refreshes when it's done.

On **Review**, each card (but "which side") has **🔎 Look it up** (when songs were heard) and **📷 Photo of it**. A
photo is sent to the intake component tagged with the item (`uploadIntakePhoto?review=`): whatever is in it becomes
one record, which isn't listed on Intake; Review's card shows the crop and what was read, which you can turn, read
again or put right (saving looks it up again), and the lookup runs with what's printed and the item's songs
together. Picking an option files the photo's record (`fileIntake` with the pick) and answers the item with it; the
photo becomes a cover option. Without a photo, picking answers the item directly (`answerReview` with the ref).
