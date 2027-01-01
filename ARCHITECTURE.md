# Needlestack — architecture

> Status: **release candidate.** Every component below is built and has run on one real turntable install since the 2026-12-28 cutover (the fingerprint store since 2026-12-23): contracts, test kit, capture, stream, the fingerprint store (`prints`), the identifier, recorder, web-api, public, catalog, publisher, console, intake, archive, sessions, panel, HLS, relay, and the outputs that follow the feed (outputs, HA, MQTT). Decisions so far: [DECISIONS.md](DECISIONS.md).

Play a record → it is **streamed** on your network, **identified** track by track, **logged**, matched to your
**catalog**, and shown on a **web page** (now playing, player, the collection). Everything else is an optional output.

Audience: someone with a Raspberry Pi, a USB audio interface and a turntable, who can follow a README.

## Components

```
 turntable ─► USB audio interface ─► ALSA input (dsnoop: capture, archive recorder and session tap share it)

┌──────────────────────────── Pi (has the audio) ───────────────────────────┐
│  capture ─► stream /stream.mp3 ─► identifier                              │
│  (encoder)  (LAN stream)          plays · tracks · gaps · the matcher ·   │
│                                   recognizers (optional)                  │
│                                        │ HTTP                             │
│                                        ▼                                  │
│                                   prints   the fingerprint library: the   │
│                                   index, lookups, a play's lifecycle,     │
│                                   labelling, retention, daily backup      │
│  archive recorder (FLAC, optional) ─► spool ─► mover / write-only upload  │
│  session tap (optional)                                                   │
│  panel host (optional) ─► touch screen by the turntable                   │
└────────────────────────────────────┬──────────────────────────────────────┘
                                     │ HTTP to configured URLs
┌────────────────────── same host or any other ─────────────────────────────┐
│  web-api   event log + feed · live state · requests and presence state    │
│  catalog   records · lookups · commit rules · review · catalog.json       │
│  intake    (optional) photos of records → read → filed with the catalog   │
│  sessions  (optional) listening sessions recorded from the tap            │
│  archive   (optional) best take per side · music-library export           │
│  console   private web UI over the admin APIs · Components page           │
│  hls       (optional) the stream as HLS segments; public serves them      │
│  relay     (optional) the stream to another Icecast server while live     │
│  publisher (optional) catalog.json + covers + page → public's dir         │
│            (default) or a git repo for a static host (optional)           │
│  ha        (optional) Home Assistant webhooks from the feed               │
│  mqtt      (optional) the stream as one Home Assistant device             │
│  outputs   (each optional) events (MQTT/webhooks) · the stream's titles   │
└───────────────────────────────────────────────────────────────────────────┘
   site: served by public from the publisher's dir (default), or pushed by a publisher git target to a static host
   such as GitHub Pages (optional, a minimal setup); the page reads catalog.json and public's live paths
   exposure (optional): none · tailscale-funnel sidecar · any HTTPS reverse proxy / CDN
```

Who calls whom (all HTTP, all in [docs/api.md](docs/api.md)):

- **identifier → prints**: open a play, add its prints, close it; look up clips; split a play at a record change;
  which sides of a record are stored; the identification log.
- **identifier, prints → web-api**: events (prints only for labelling, restoring and detaching).
- **catalog → prints**: label a play when a review item is answered. **prints → catalog**: the catalog, for
  attributing plays whose record arrived later and detaching records that left.
- **archive, panel, outputs, catalog ← web-api**: the event feed. **console, cli → every component**: the admin
  APIs, plus each component's status and actions (decision 60).

| Component | Runs on | Owns | Core? |
|---|---|---|---|
| **capture** | Pi | the input: its level, the MP3 encoder (`/encoded.mp3`), the session tap (decision 107) | core |
| **stream** | Pi (or anywhere near capture) | the LAN stream to every reader (`/stream.mp3`), its title ([docs/stream.md](docs/stream.md), decision 106) | core |
| **identifier** | Pi (needs the audio) | the live side: segmentation, the matcher, announcements | core |
| **prints** | next to the identifier (or anywhere) | `prints.sqlite3`: plays, their prints, labels ([docs/prints.md](docs/prints.md)) | core |
| **web-api** | anywhere | live state, event log, requests/presence state | core |
| **catalog** | anywhere | `catalog.db`, `catalog.json`, the review queue | core |
| **hls** | anywhere that reads the stream | a rolling playlist + segments (tmpfs) for public's `/hls/*` ([docs/hls.md](docs/hls.md)) | optional |
| **publisher** | beside the catalog | what it last published (`/data/publisher`); writes the site to a dir (public's `site_dir`, the default) or, optionally, a git repo for a static host ([docs/publisher.md](docs/publisher.md)) | optional |
| **site** | public (`site_dir`, the served model, default) or optionally a static host such as GitHub Pages (a publisher `git` target) | static assets only | core |
| **console** | anywhere on the LAN | nothing: a client of the admin APIs; a shell (login, nav, Components) around each configured component's own part ([docs/console.md](docs/console.md), decision 111) | core |
| **cli** (`needlestack`) | anywhere | nothing: a thin client of the admin APIs | core |
| **archive** | recorder on the Pi, the rest anywhere | lossless takes, best takes, the library export ([docs/archive.md](docs/archive.md)) | optional |
| **sessions** | anywhere (tap on the Pi) | listening sessions | optional |
| **intake** | anywhere (needs a vision model) | its photo queue ([docs/intake.md](docs/intake.md)) | optional |
| **panel** | Pi (USB serial to the screen) | nothing: folds the feed into a screen ([docs/panel.md](docs/panel.md)) | optional |
| **ha** | anywhere | its feed position ([docs/ha.md](docs/ha.md)) | optional |
| **relay** | anywhere that reads the stream and web-api | its on/off switch ([docs/relay.md](docs/relay.md)) | optional |
| **mqtt** | anywhere that reaches the broker | its feed position; the device's retained topics live on the broker ([docs/mqtt.md](docs/mqtt.md)) | optional |
| outputs/* | anywhere | their own state, if any | optional |
| exposure/* | wherever web-api is | — | optional |

## Boundaries (the rules)

1. **Components talk HTTP to configured URLs.** No shared files, no shared databases, no broker required.
   A single-host install puts everything in one Compose project; a split install changes URLs, not code.
2. **One event vocabulary** ([docs/events.md](docs/events.md)). web-api is the broker: a SQLite event log (14 days by
   default) served as SSE (live) and `?since=<seq>` (catch-up). Producers queue locally while it's down. The catalog
   and every output read that feed; MQTT / webhooks are just one optional output that republishes it.
3. **Every action is a CLI command over an admin API** ([docs/api.md](docs/api.md), `contracts/api/openapi.json`). Home Assistant, a phone, the
   console or the panel are other clients of the same API — never a separate code path.
4. **Each component owns its data.** Others ask its API. A store refuses a database it doesn't know (decision 109).
5. **Site-specific setup is configuration or an overlay** (a site's own private repo: its `needlestack.toml`,
   automations, conformance targets), never core code.
6. **Outputs are isolated**: each has its own config section, its own failure domain, and can be off. The core
   works with all of them off.
7. **Every contract is tested** ([docs/testing.md](docs/testing.md)): schema + valid/invalid fixtures in
   `contracts/`, provider (strict) and consumer (tolerant) tests per component, fakes run through the same contract
   tests as the real thing, synthetic audio instead of recordings, fingerprint engines judged by properties.

## Identification (default: local fingerprints + manual)

The identifier cuts the audio into **plays** (one side of a record, start to end) and **tracks** (by the silences
between them), fingerprinting every play as it streams. A play is matched against **your own earlier plays**, so:

- **First play of a side** → nothing to match. The play waits as a **question** ("what was this?") unless it was
  **announced** ("putting on Abbey Road side 2", from the console / panel / CLI / HA). Answering labels it from the
  silences between tracks plus the catalog's track lengths.
- **Every later play** → identified locally, track by track, in ~10–15 s, offline.
- **Recognizer plugins** answer questions automatically: `shazam` (opt-in; unofficial API — personal use, off by
  default), `acoustid` (not built). Policy: local first; a recognizer only for what local can't name.
- Nothing is thrown away: unlabelled plays are kept (configurable retention) and labelled when the answer arrives,
  including when a record is added to the catalog later.

Robustness lessons already learned (kept as configurable behaviour, regression-tested by replay fixtures):
quiet intros must not end a side; run-out-groove / hum must not start one; a play with partial coverage is stored
"provisional" when it's the only play of its side; letterless track numbering gets one side per physical side.

## The default path (nothing configured)

Empty `needlestack.toml`, one host, **local only**: no recognizer, no exposure, no outputs. Every interaction is
a CLI command; the page only shows what's playing and the collection.

1. **Fill the catalog** from links: `needlestack add https://musicbrainz.org/release-group/…` or a Discogs release
   page, or import a whole public collection (`needlestack import musicbrainz https://musicbrainz.org/collection/…`, or
   `needlestack import discogs USERNAME`). Artist + title works too. Details and cover art come from MusicBrainz (Cover Art Archive) unless
   `[catalog] lookups` / `artwork` list other sources first.
2. **Play a side.** It's fingerprinted and waits as a question ("what was this? 5 tracks, 21 min").
3. **Attribute it by hand**: `needlestack review`, then `needlestack review ITEM rg:… --side A` (or pick a ranked
   guess: `needlestack review ITEM 1`). The track list comes from the catalog.
4. **Every later play of that side is identified locally**, track by track, from your own fingerprints.

Recognizers (e.g. Shazam) and auto-commit rules are opt-in on top of this; nothing in the default path calls a
recognition service.

## Catalog

Filled from **MusicBrainz or Discogs links**, **collection imports** (MusicBrainz collection, Discogs username) or
**artist + title**. With a recognizer enabled, records heard but not in the catalog can become candidates that are
**committed by rule** (`handful`: 3+ songs in tracklist order, album name agrees) or asked about as a question;
the default rule is `never`. Every automatic commit is announced with *Undo / wrong record / guest's record*.
Produces `catalog.json` for the site and the identifier.

## Web page

The **publisher** writes the site: `catalog.json`, its covers and the page (the reference page Needlestack ships, or
your own: `[publisher] page`, [docs/page.md](docs/page.md)) to a directory that **public** serves, or to a git repo for static hosting (decision 100;
[docs/publisher.md](docs/publisher.md)). Live features (now playing, the player, requests, play statistics) come from
public, the only internet-facing component (decision 77), behind an exposure adapter such as Tailscale Funnel.

## Deployment

The machine with the turntable is set up by `needlestack setup` (role `turntable`: capture, stream, identifier,
prints, recorder, panel as systemd units; it writes the shared ALSA input and builds Olaf, decisions 101, 103 and 108).
Nothing outside Needlestack is needed for the stream: capture encodes it and the stream component serves it. The
rest runs anywhere, as units from setup or with Docker Compose (images built locally), picked by profile:

```
docker compose --profile server up -d                # web-api, catalog
docker compose --profile hls up -d                   # optional: the stream as HLS (docs/hls.md)
docker compose --profile relay up -d                 # optional: the stream to another Icecast server (docs/relay.md)
```

One `needlestack.toml` ([docs/config.md](docs/config.md)), a section per component; secrets in an env file. How a machine
runs its components (systemd units from `needlestack setup`, or Compose building the images locally) and which forge
runs CI are install choices outside the config; every component is described once, in its setup manifest (decision 102).

## Not in core (overlay examples)

HA automations, a shelf light, a CDN in front of HLS, Loki dashboards, specific network layouts. They consume the
event feed / admin API and live in a site's own overlay repo.
