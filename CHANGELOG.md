# Changelog

## 0.1.0rc1 (2027-01-01): first release candidate

The first public release. `needlestack --version` and every component's `/component/status` say `0.1.0rc1`.

### What Needlestack is

Put a record on and Needlestack names every track as it plays. It uses fingerprints of your own earlier plays
([Olaf](https://github.com/JorenSix/Olaf)) and runs on your own network, with no recognition service. A Raspberry Pi
with a USB audio interface sits between the turntable and the amplifier ([hardware](docs/hardware.md)). The first time
a side plays, `needlestack review` asks what it was, with ranked guesses. After that, that side is named track by
track within seconds, offline. Everything is a CLI command over an HTTP API. The default install is local only:
nothing is exposed to the internet, and nothing calls an outside service you haven't turned on.

### Components

Each component is a Python package with its own HTTP API, status page and setup manifest. They talk to each other
only through the contracts in [`contracts/`](contracts/) ([ARCHITECTURE.md](ARCHITECTURE.md)).

- **On the turntable machine:**
  - **capture**: the shared input. It encodes the stream and feeds the session tap.
  - **identifier**: finds plays, tracks and gaps, and names them from your prints. Recognizers are optional.
  - **prints**: the fingerprint store.
  - **recorder**: lossless takes of each side (optional).
  - **panel**: a touch screen by the turntable (optional; firmware in `firmware/panel-cyd`).
- **On the same machine or any other:**
  - **web-api**: the event log and feed, live state, and requests.
  - **catalog**: your records, lookups, review and `catalog.json`.
  - **intake**: records from photos.
  - **console**: the private admin web UI.
  - **stream**: the MP3 to every reader.
  - **public**: the only part that faces the internet.
  - **publisher**: the collection page.
  - **archive**: best takes and a music-library export.
  - **sessions**: listening sessions.
  - **hls**, **relay**, **outputs**, **ha** and **mqtt**: optional outputs.

### Ways to install

- **One Pi, minimal and offline** ([docs/minimal.md](docs/minimal.md)):
  `./setup.sh --offline --wheels /media/usb/wheels --olaf-src /media/usb/Olaf --answers examples/minimal-offline.answers.toml`.
  This runs the identifier, prints, catalog,
  web-api, intake and console, with no stream, archive or online lookups. apt packages, wheels and Olaf all come from
  local copies. Setup then asks only for the site's name and time zone, the input, the level test and a console
  passphrase.
- **A Pi and a server** ([docs/setup.md](docs/setup.md)): run `./setup.sh` on each machine. Give the Pi the role
  `turntable` (the audio input, fingerprints and identifier) and the other machine the role `server` (the rest).
  Setup writes a systemd unit for each component, keeps your config in
  `~/.config/needlestack/needlestack.toml` (edited in place) and keeps secrets in `secrets.env`.
- **Docker Compose** for the server side ([README](README.md#run-it-with-docker-compose)): choose components with
  profiles (`server`, `console`, `prints`, `stream`, `publisher`, `intake`, `archive`, `sessions`, `hls`, `relay`,
  `outputs`, `ha`, `mqtt`). Published ports are loopback-only by default, and the containers run as a non-root user
  on a read-only root filesystem. Capture, the recorder, the identifier and the panel need the turntable's hardware,
  so they run outside Compose.

### Highlights

- **Local identification:** Needlestack names tracks from your own plays. A play you name once is fingerprinted into
  the store, and later plays of that side match locally (decisions 64, 89). Setup builds a pinned Olaf commit
  (decision 103).
- **One review queue:** one queue covers unnamed plays and records heard but not yet filed, with ranked guesses,
  "not this record…", guests' records and undo (decision 88).
- **A catalog from any source:** add records by link, by name, from a Discogs or MusicBrainz collection, by hand,
  or from photos in Intake. MusicBrainz is the first lookup, and `lookups = []` turns lookups off completely.
- **The shipped page:** your collection, now playing, a player and an RSS feed of recent plays. The public
  component serves it from home (decision 100), or the publisher pushes it to any git host.
- **Optional extras**, each a section in `needlestack.toml` and off by default: lossless takes and the best take per
  side, listening sessions (MP3 with chapters and cue), HLS behind a CDN, a relay to an external Icecast server,
  party requests and listener presence, Home Assistant webhooks and an MQTT device.
- **Generic setup:** each component's `setup.toml` says what to ask and check (decision 101). Setup writes the
  shared ALSA input (decision 108), and `needlestack status` and the console's Components page show each component
  as green, yellow or red with a reason.
- **Contracts and tests:** JSON Schemas, OpenAPI, and valid and invalid fixtures for everything that crosses a
  component boundary. The tests use only synthetic audio, and `tools/conformance.py` checks a running install. CI
  runs on Python 3.11, 3.12 and 3.13 and checks the built wheel.

### Known limits

- The relay's Icecast password is visible in ffmpeg's argv (`ps`, `/proc/<pid>/cmdline`) to other users on the
  same machine ([docs/relay.md](docs/relay.md)).
- On installs built by setup, every unit runs as the same user, so components are only partly isolated from each
  other ([docs/credentials.md](docs/credentials.md)).
- If you restore web-api's event log without its `events.sqlite3.highwater` file, seq numbers can be reused after
  the restore, and followers can miss events ([docs/events.md](docs/events.md)).
- If the recorder restarts during a take, the audio from before the restart is kept as an orphan chunk in the
  archive's trash. It isn't joined to the rest of the take ([docs/archive.md](docs/archive.md)).
- If the prints store is down for more than an hour, the play in progress is lost: the store abandons it and the
  identifier's spool drops it ([docs/identifier.md](docs/identifier.md)).
- The shipped page's heading and title say "Records" instead of `[site] title`.
- No CI job runs the systemd units or the Compose file under real systemd or Docker. Tests check what setup writes
  and what `compose.yml` says, not how they run.
- Needlestack isn't on PyPI (another project has the name). Install from a clone or build the images.

### Upgrading

This is the first public release. There's no upgrade path from earlier development versions, and the release
carries no migration or compatibility code (decision 109). Start with a fresh install.
