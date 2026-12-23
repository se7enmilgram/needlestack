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

Measured on 12 photos of 4 singles each (a local 35B-A3B vision model, thinking off): every label found, artist
right on 44 of 48, about 3.5 s a label. Which way is up is the weak spot, so each crop has a turn button (and
"read again").

## Records from labels

Each label or sleeve is an item. A single's two labels are paired into one record when they have the same artist and
the same (or nearly the same, one misread character) catalog number, different songs, came from **different** photos
(you can't see both sides at once) and arrived within `pair_window_h`. Side letters come from what's printed, else
the catalog number's last letter, else the order they arrived. Anything can be merged or split by hand, and every
field edited.

## Filing

`fileIntake` sends the record to the catalog's `proposeRecord`:

- already yours (its songs fit a record in the catalog, or the album is there) -> nothing is added, and it says so;
- a single: the source's record carrying both songs, else Discogs by song (decision 50), else a local 7" from the
  labels;
- an LP: found by artist and title, or refused with a pointer to `needlestack add URL`.

It is kept as a **candidate** with the evidence "from your photo: …". The photo of the A side (or the sleeve)
becomes a cover option (`listCoverOptions`, "your photo of it"), and the cover when the source has none.
