# Intake (optional)

Photos of records you own become catalog records (decision 59). Take a photo from the console's **Intake** page
(or `needlestack intake upload FILE…`): four 45s laid two by two, one label close up, or an LP sleeve. The intake
component finds each label and sleeve, cuts it out, reads it, and groups what it read into records. You check each
record, fix what was misread, and **file** it: the catalog finds it at a source (MusicBrainz, Discogs) or makes it
from what's printed, and it waits in **Review** like any record heard but not yet in the catalog. "Mine – add it"
there adds it.

## How a photo is read

`[intake.reader] kind`:

- `manual` (the default): nothing is read. Each photo is one item and you type what it is. No model needed.
- `openai_compat`: a vision model behind any OpenAI-compatible chat API. A local server is the intended setup (for
  example Lemonade or llama.cpp's server with a Qwen-VL model); a hosted API with `api_key_env` is an opt-in.

Two passes: the whole photo (shrunk to `find_size`) gives a box and type (label or cover) for everything visible;
then each crop is cut at full resolution and read alone (at `read_size`): artist, title (a single's song on that
side, or the album), side letter, label, catalog number. Reading a crop alone is what makes small print readable:
asking for everything from the whole photo invents text.

Not every "cover" the model finds is one (decision 94). A plain or company sleeve (Atlantic, MGM, Capitol, a dealer's
ad sleeve) looks like an album cover from above, with the record's label showing through its hole. So a cover box
with a label's centre inside it is that record's own sleeve: it isn't a record and isn't read. A real picture
sleeve is sized against the labels in the same photo: about twice a label across is a 7", three times or more an
LP. A sleeve alone in a photo is an LP until you say otherwise.

Measured on 12 photos of 4 singles each (a local 35B-A3B vision model, thinking off): every label found, artist
right on 44 of 48, about 3.5 s a label. Which way is up is the weak spot, so each crop has a turn button (and
"read again").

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
- an LP: found by artist and title, or refused with a pointer to `needlestack add URL`.

Filing from the Intake page is a pick: when a record has been read (and again each time you save a change) the intake
component asks the catalog to **look it up** (below), and the card lists what was found, best first, each with its
reasons. One click on the right one files it; "None of these: make it from what's printed" makes a local 7" from the
labels; a pasted link files that. Only when there's no lookup (nothing read yet to look up by, or the catalog didn't
answer) is the old **File it** button there, which takes the first match.

It is kept as a **candidate** with the evidence "from your photo: …". The photo of the A side (or the sleeve)
becomes a cover option (`listCoverOptions`, "your photo of it"), and the cover when the source has none.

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
pressings like it"). `best` marks an option at 0.45 or more and 0.12 ahead of the next. The automatic adds keep their own, cheaper
order (they run on every recognized song); a lookup costs a few seconds to a minute (MusicBrainz allows one request a
second), so it runs in the background and the card refreshes when it's done.

On **Review**, each card (but "which side") has **🔎 Look it up** (when songs were heard) and **📷 Photo of it**. A
photo is sent to the intake component tagged with the item (`uploadIntakePhoto?review=`): whatever is in it becomes
one record, which isn't listed on Intake; Review's card shows the crop and what was read, which you can turn, read
again or put right (saving looks it up again), and the lookup runs with what's printed and the item's songs
together. Picking an option files the photo's record (`fileIntake` with the pick) and answers the item with it; the
photo becomes a cover option. Without a photo, picking answers the item directly (`answerReview` with the ref).
