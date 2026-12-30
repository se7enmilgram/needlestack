# Panel: a touch screen by the turntable

A small screen next to the turntable that says what's playing and goes dark when nothing is. Optional: run it where
the screen is plugged in (`python -m needlestack.panel`, config `[panel]`). Reference hardware is the ESP32-2432S028R
("Cheap Yellow Display": ESP32, 2.8" 320×240 ILI9341, XPT2046 resistive touch, CH340 USB serial), with firmware in
[`firmware/panel-cyd/`](../firmware/panel-cyd/). Any board that speaks the [protocol](#protocol) works.

## What it shows

| When | Screen |
|---|---|
| A track is playing | Title, artist, album, position (`B3`), elapsed time / published length, the cover, and how it was identified: **Identifying…**, then **Local fingerprint**, **Shazam** (the recognizer's name), **Announced** or **Labelled by hand**; **Not identified** after `identify_timeout_s` (120 s) |
| The side ended, the stream is still live, and listeners are tuned in | A countdown: **Stream ends in m:ss**, to the last sound + `[web_api] live_window_s` (300 s), and how many are listening |
| A new catalog question | The question, for `question_s` (60 s), once. Buttons answer it (below); **Later** takes it off the screen. It stays open in the catalog and the console either way |
| Idle: the stream isn't live, or the side ended and nobody is listening | Nothing: backlight off |
| Just after a touch | **Saved**, or why not, for a few seconds |

## Where it gets that

Only contract operations ([api.md](api.md)):

- **Events**: web-api's feed (`getEvents`), from about 300 events back so it starts up showing what's playing. A
  different source can be plugged in (`Host(source=...)`: anything with `poll() -> [event]` returning contract-valid
  events in order), e.g. the built-in demo source (`--demo`) or an adapter for another identifier.
  - `stream.changed`, `listeners.changed`, `play.started`, `track.started` (when the elapsed clock starts),
    `track.identified` (`method`, `recognizer`, `track.image`, `record_id`, `n`), `play.ended` (`duration_s`: where
    silence began).
- **Questions**: the catalog's `listQuestions`, every 30 s and right after a play ends.
- **Lengths**: the catalog's `getCatalog` (cached 10 min): the track's `len` by `record_id` + `n`.
- **Covers**: `track.image`: a URL, or a site-relative `covers/<file>` fetched from `art_base` (default
  `[urls] catalog`, i.e. `getCover`). Cut to a square baseline JPEG of the panel's `art_px` (≤ 12 KB). Needs
  Pillow (`pip install 'needlestack[panel]'`); without it there's no artwork.
- **Answers**: `answerQuestion` (admin: needs `NEEDLESTACK_ADMIN_TOKEN`). Without a token the panel is display-only
  (its one button is **OK**). **Anyone who can touch the panel can answer questions**; `answers = false` turns that
  off.

| Question | Buttons |
|---|---|
| `what_record` | up to 3 candidates (artist - title), **Guest record**, **Skip**, **Later**; without candidates the prompt says to answer in the console |
| `confirm_record` | **Yes**, **Undo**, **Guest record**, **Later** |
| `which_side` | **Side A: …**, **Side B: …** (a record choice naming the candidate and that side), **Later** |
| others | as `what_record` |

## <a id="protocol"></a>Protocol

Serial, 8N1, `[panel] baud` (460800; 115200 always works). Each frame is one JSON object on one line ending in `\n`,
at most 1536 bytes: [`panel_frame.schema.json`](../contracts/schemas/panel_frame.schema.json), examples in
`contracts/examples/panel_frame/`. Anything else on the line (the chip's boot messages) is ignored, and so is a frame
whose `t` the receiver doesn't know.

| Direction | `t` | Meaning |
|---|---|---|
| host → panel | `hello` | on connect; the panel answers `ready` |
| panel → host | `ready` | firmware, screen size, `art_px` (0 = no artwork). Also sent unprompted at boot: the host re-sends everything |
| host → panel | `show` | draw `screen` (`dark`, `track`, `countdown`, `question`, `message`). `seq` increases with every show |
| host → panel | `art` | one chunk of a cover (base64, ≤ 1024 characters); `id` is what `track.art` refers to. Sent before the `show` that uses it |
| host → panel | `light` | backlight level for screens that aren't `dark` |
| host → panel / panel → host | `ping` / `pong` | every 5 s; no answer for 15 s and the host reconnects |
| panel → host | `press` | a button `id` was touched on the screen of show `seq` (a touch on an older screen is ignored) |
| panel → host | `log` | a line for the host's log |

- The panel keeps the clocks running itself (`elapsed_s` up, `remaining_s` down) from the last `show`; the host
  re-sends a screen when it changes and every 30 s.
- All text is printable ASCII: the host folds dashes, quotes and accents (`Add It Up (1981–1993)` → `Add It Up
  (1981-1993)`) and cuts long strings.
- ESP32 boards reset when RTS is asserted without DTR. The host leaves both as the OS raises them on open (together),
  so restarting the host doesn't restart the panel; clearing them one at a time would.
- The host reads the event source, the catalog and questions, and sends answers, in a background thread: a slow or
  unreachable server never stalls the screen.

## Running it

```sh
pip install 'needlestack[panel]'
python -m needlestack.panel --config needlestack.toml            # port auto-detected
python -m needlestack.panel --demo --speed 4                     # replay the testkit evening: try the screens
```

The panel needs its firmware once: see [`firmware/panel-cyd/README.md`](../firmware/panel-cyd/README.md).
