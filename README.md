# Needlestack

<https://github.com/se7enmilgram/needlestack>

**Find the needle in the haystack.** Put a record on and Needlestack names every track as it plays — from
fingerprints of your own earlier plays, on your own network, without a recognition service.

> **Status: release candidate.** Running on one real turntable install since 2026-12-28. Setup still assumes you can
> follow the docs: `setup.sh` and Compose install the server side, and the turntable-side components are set up by
> hand from their docs. What exists: the contracts between components (schemas, OpenAPI, fixtures); **capture** (the
> archive recorder and the session tap on the shared input); the **identifier** and the fingerprint store
> (**prints**); the **web-api** (event log, live state, event feed, requests); the **public** component (the only
> internet-facing piece); the **catalog** and the **`needlestack` CLI**; **intake** (records from photos); the private
> **console**; the **archive** (lossless takes, keeper, trash); listening **sessions**; the touch **panel**; **HLS**;
> the **relay** to an external Icecast server; and the outputs that follow the feed (**outputs**, **HA** webhooks,
> **MQTT**). Plus a synthetic-audio test kit and a conformance checker for running installs. See
> [ARCHITECTURE.md](ARCHITECTURE.md) for the design and [DECISIONS.md](DECISIONS.md) for what's settled.

## How it works (the default, local-only setup)

A Raspberry Pi with a USB audio interface sits between the turntable and your amplifier.

1. **Fill your catalog.** You can add records in three ways:
   - by link: `needlestack add https://musicbrainz.org/release-group/…`, or a Discogs, Apple Music or Wikipedia page;
   - by name: `needlestack add "Joy Division" "Unknown Pleasures"`;
   - by importing a collection: `needlestack import musicbrainz <collection>` or `needlestack import discogs <username>`.

   Track lists and cover art come from MusicBrainz unless you prefer other sources.
2. **Play a side.** It streams to your network and is fingerprinted as it plays. The first time, Needlestack doesn't
   know it: `needlestack review` lists what's waiting, with ranked guesses.
3. **Say what it was, once.** `needlestack review ITEM 1` takes the first guess; `needlestack review ITEM rg:… --side A`
   names the record yourself (or `needlestack label PLAY --record rg:… --side A`, by play).
4. **From then on that side is named locally**, track by track, within seconds — offline.

Everything is a CLI command. A page on your LAN shows what's playing and your collection. Nothing is exposed to the
internet and nothing calls a recognition service unless you turn it on.

## Optional, per install

Shazam as a recognizer (unofficial API, personal use) · automatic catalog commits · a public page on GitHub Pages ·
exposure through Tailscale Funnel or any HTTPS proxy · MQTT / webhook events (Home Assistant and friends) · HLS
behind a CDN · party requests and listener presence. Each is a section in [`needlestack.toml`](docs/config.md), off
by default.

## Repository

| Path | |
|---|---|
| [`contracts/`](contracts/) | the contracts: JSON Schemas, [OpenAPI](contracts/api/openapi.json), valid **and** invalid fixtures |
| [`src/needlestack/`](src/needlestack/) | one package per component: `webapi`, `public`, `catalog`, `intake`, `console`, `identifier`, `prints`, `archive` (recorder, keeper, capture tap, sessions), `panel`, `hls`, `relay`, `publisher`, `outputs`, `ha`, `mqtt`; plus `contracts` (validation), `testkit` (synthetic sides, fingerprint contract) and the CLI |
| [`tests/`](tests/) | contract, provider and consumer tests; fakes; per-engine fingerprint goldens |
| [`tools/`](tools/) | `ci.sh`, `conformance.py` (check a running install), fixture and golden generators |
| [`docs/`](docs/) | [events](docs/events.md) · [APIs](docs/api.md) · [identifier](docs/identifier.md) · [prints](docs/prints.md) · [archive](docs/archive.md) · [intake](docs/intake.md) · [public](docs/public.md) · [outputs](docs/outputs.md) · [HA](docs/ha.md) · [MQTT](docs/mqtt.md) · [HLS](docs/hls.md) · [relay](docs/relay.md) · [publisher](docs/publisher.md) · [panel](docs/panel.md) · [config](docs/config.md) · [credentials](docs/credentials.md) · [backups](docs/backups.md) · [catalog sources](docs/catalog-sources.md) · [interfaces](docs/interfaces.md) · [testing](docs/testing.md) |
| [`needlestack.example.toml`](needlestack.example.toml) | a two-host install with a few options turned on |

## Install on a Raspberry Pi

```sh
git clone https://github.com/se7enmilgram/needlestack && cd needlestack
./setup.sh
```

`setup.sh` walks through one machine, top to bottom:

- missing packages, via apt (`python3-venv`, `alsa-utils`, `git`);
- the install itself, into `.venv`;
- your site's name and time zone;
- the **audio input**: it lists the ALSA capture devices, USB first, and can test the level while a record plays;
- where record details and covers come from;
- a **Discogs token**, if you list Discogs;
- the optional features, event outputs (MQTT, webhooks such as Home Assistant), and a relay to an external Icecast server;
- systemd services, which start at boot.

It keeps your answers in `~/.config/needlestack/` (`setup.state`, plus the generated `needlestack.toml`). Secrets go
in `secrets.env`, mode 600. Data goes in `~/.local/share/needlestack/`. Make credentials for this install rather
than reusing ones another program has. Setup says where to get each one: see [docs/credentials.md](docs/credentials.md).

Run it again at any time: your answers are the defaults. To change one thing, name it:
`./setup.sh audio`, `./setup.sh discogs`, `./setup.sh outputs`, `./setup.sh relay`, `./setup.sh catalog`, `./setup.sh features` or `./setup.sh site`.

- `--yes` accepts every current answer.
- `--dry-run` shows the sudo and systemd steps instead of running them.

This version of `setup.sh` installs the web-api and the catalog. The turntable-side components (the archive recorder
and session tap, the identifier, the fingerprint store, the panel) are set up by hand for now, from
[docs/config.md](docs/config.md) and each component's doc; your audio input is saved in the config for them. Running
components on several hosts is an advanced setup: see [docs/config.md](docs/config.md).

## Run it with Docker Compose

```sh
cp needlestack.example.toml needlestack.toml      # edit: [urls], [catalog], ...
touch secrets.env && chmod 600 secrets.env        # NEEDLESTACK_ADMIN_TOKEN=..., see docs/credentials.md
docker compose --profile server up -d --build     # web-api :8080 + catalog :8081
```

Pick components with profiles; on several hosts, run the same `compose.yml` on each with that host's profiles and
point `[urls]` in `needlestack.toml` at the others. Ports, the data directory and the image come from `.env`
(`NEEDLESTACK_WEB_API_PORT`, `NEEDLESTACK_CATALOG_PORT`, `NEEDLESTACK_DATA`, `NEEDLESTACK_IMAGE`). Profiles so
far: `server` and `console` (the private admin UI on :8090: set `[console] allow` to the networks you trust,
and `NEEDLESTACK_CONSOLE_BIND=<lan-address>:` to publish it on one address only; its Requests page has a private
set planner: **Plan songs…** picks a side and From..To tracks of a request, and a Planned column totals the time,
counting an untimed track as 3:00); `prints` (the fingerprint store, also in `pi`), `intake`, `hls`, `relay` and `publisher`.
The identifier, the archive and the panel need the turntable's audio device and run outside Compose.

## Try the catalog without installing

```sh
python3 -m venv .venv && .venv/bin/pip install -e .
export NEEDLESTACK_ADMIN_TOKEN=$(openssl rand -hex 16)
printf '[urls]\ncatalog = "http://127.0.0.1:8081"\n[catalog]\ndb = "catalog.sqlite3"\ncovers = "covers"\n' > needlestack.toml
export NEEDLESTACK_CONFIG=$PWD/needlestack.toml
.venv/bin/python -m needlestack.catalog.server --listen 127.0.0.1:8081 & sleep 1
.venv/bin/needlestack add "Fleetwood Mac" "Rumours"
.venv/bin/needlestack list
```

- **web-api:** without one running, the catalog keeps its events in an outbox and delivers them when one appears.
- **Discogs:** links and imports need a free token in `NEEDLESTACK_DISCOGS_TOKEN`
  (see [catalog sources](docs/catalog-sources.md)).

## Develop

```sh
sh tools/ci.sh                 # venv, install, full test suite in parallel (needs Python 3.11+)
.venv/bin/pytest -k webapi     # a subset
docker build -t needlestack .  # the components image (web-api by default; catalog: python -m needlestack.catalog.server)
```

Needlestack isn't published to PyPI; run it from a clone or from the images built here.

Rule of the house: nothing crosses a component boundary without a contract test — see
[docs/testing.md](docs/testing.md). Tests use synthetic audio only; no recordings live in this repository.

## License

[AGPL-3.0-or-later](LICENSE). The fingerprint engine used by the identifier, [Olaf](https://github.com/JorenSix/Olaf),
is AGPL-3.0 as well.
