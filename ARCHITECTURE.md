# Needlestack — architecture (draft v0)

> Status: **design draft; contracts + test kit + web-api event log built, components not yet.** Decisions so far: [DECISIONS.md](DECISIONS.md).

Play a record → it is **streamed** on your network, **identified** track by track, **logged**, matched to your
**catalog**, and shown on a **web page** (now playing, player, the collection). Everything else is an optional output.

Audience: someone with a Raspberry Pi, a USB audio interface and a turntable, who can follow a README.

## Components

```
            ┌──────────────────────── Pi (has the audio) ────────────────────────┐
 turntable →│ capture ──► icecast ──► identifier                                 │
   USB in   │ (ffmpeg)    (LAN        (sides, gaps, fingerprints, plays,         │
            │              stream)     recognizers)                              │
            └──────────────────────────────┬─────────────────────────────────────┘
                                           │ HTTP (configured URLs)
        ┌────────────────────── same host or any other ──────────────────────────┐
        │ web-api   live state · event feed · /live.mp3 relay · admin API · LAN page│
        │ catalog   records · metadata lookup · commit rules · questions · catalog.json│
        │ outputs   (each optional) site-publish · events (MQTT/webhooks) · hls ·    │
        │           notify · discord · logs                                         │
        └───────────────────────────────────────────────────────────────────────────┘
   static site: GitHub Pages template repo (or served by web-api on the LAN), reads config.json + catalog.json
   exposure (optional): none · tailscale-funnel sidecar · any HTTPS reverse proxy / CDN
```

| Component | Runs on | Owns | Core? |
|---|---|---|---|
| **capture** | Pi | — (ALSA device → encoder → Icecast) | core |
| **icecast** | Pi | the LAN stream (`/live.mp3`) | core |
| **identifier** | Pi (needs the audio) | `fingerprints.db` (library of plays), `plays.db` (history) | core |
| **web-api** | anywhere (near the stream for the relay) | live state, event log, requests/presence state | core |
| **catalog** | anywhere | `catalog.db`, `catalog.json` | core |
| **site** | GitHub Pages or web-api (LAN mode) | static assets only | core |
| **cli** (`needlestack`) | anywhere | nothing — a thin client of the admin APIs | core |
| outputs/* | anywhere | their own state, if any | optional |
| exposure/* | wherever web-api is | — | optional |

## Boundaries (the rules)

1. **Components talk HTTP to configured URLs.** No shared files, no shared databases, no broker required.
   A single-host install puts everything in one Compose project; a split install changes URLs, not code.
2. **One event vocabulary** ([docs/events.md](docs/events.md)). web-api is the broker: a SQLite event log (14 days by
   default) served as SSE (live) and `?since=<seq>` (catch-up). Producers queue locally while it's down. The catalog
   and every output read that feed; MQTT / webhooks are just one optional output that republishes it.
3. **Every action is a CLI command over an admin API** ([docs/api.md](docs/api.md), `contracts/api/openapi.json`). Home Assistant, a phone, or the
   LAN page are other clients of the same API — never a separate code path.
4. **Each component owns its data.** Others ask its API. Schema changes are numbered migrations.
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
  **announced** ("putting on Abbey Road side 2", from the LAN page / CLI / HA). Answering labels it from the
  silences between tracks plus the catalog's track lengths.
- **Every later play** → identified locally, track by track, in ~10–15 s, offline.
- **Recognizer plugins** answer questions automatically: `shazam` (opt-in; unofficial API — personal use, off by
  default), `acoustid` (opt-in, open data; later). Policy: local first; a recognizer only for what local can't name.
- Nothing is thrown away: unlabelled plays are kept (configurable retention) and labelled when the answer arrives,
  including when a record is added to the catalog later.

Robustness lessons already learned (kept as configurable behaviour, regression-tested by replay fixtures):
quiet intros must not end a side; run-out-groove / hum must not start one; a play with partial coverage is stored
"provisional" when it's the only play of its side; letterless track numbering gets one side per physical side.

## The default path (nothing configured)

Empty `needlestack.toml`, one host, **local only**: no recognizer, no exposure, no outputs. Every interaction is
a CLI command; the LAN page only shows what's playing and the collection.

1. **Fill the catalog** from links: `needlestack add https://musicbrainz.org/release-group/…` or a Discogs release
   page, or import a whole public collection (`needlestack import https://musicbrainz.org/collection/…`, or a Discogs
   username). Artist + title works too. Details and cover art come from MusicBrainz (Cover Art Archive) unless
   `[catalog] lookups` / `artwork` list other sources first.
2. **Play a side.** It's fingerprinted and waits as a question ("what was this? 5 tracks, 21 min").
3. **Attribute it by hand**: `needlestack questions`, then `needlestack label 12 rg:… A`. The track list comes from
   the catalog.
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

One static bundle (`site/`), configured by `config.json`: API base URL, stream URL, title/branding, features.

- **LAN mode** (default): web-api serves the bundle; everything works with no exposure.
- **Public mode**: the bundle on GitHub Pages (template repo) — the catalog works for anyone; live features
  (now playing, player, requests) need web-api reachable over **public HTTPS** (an exposure adapter), because an
  HTTPS page can't call a LAN HTTP address.

## Deployment

Docker Compose per component (arm64 + x86 images), profiles for optional parts:

```
docker compose --profile pi up -d                    # capture, icecast, identifier
docker compose --profile server up -d                # web-api, catalog (or both profiles on one Pi)
docker compose --profile shazam --profile hls ...    # optional recognizers / outputs
```

One `needlestack.toml` ([docs/config.md](docs/config.md)), a section per component; secrets in an env file. Image registry
and CI forge (GitHub or Forgejo) are stack-level settings (`[stack]`), not requirements.
`needlestack calibrate` measures the turntable's levels (music vs. silence vs. surface noise) on first setup.

## Not in core (overlay examples)

HA automations, a shelf light, a CDN in front of HLS, Loki dashboards, specific network layouts. They consume the
event feed / admin API and live in a site's own overlay repo.
