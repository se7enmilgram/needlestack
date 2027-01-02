# Needlestack

<https://github.com/se7enmilgram/needlestack>

**Find the needle in the haystack.** Put a record on and Needlestack names every track as it plays — from
fingerprints of your own earlier plays, on your own network, without a recognition service.

> **Status: release candidate.** Running on one real turntable install since 2026-12-28. Setup still assumes you can
> follow the docs: `setup.sh` installs any machine's components (one machine, or a turntable machine and a server),
> and Compose runs the server side. What exists: the contracts between components (schemas, OpenAPI, fixtures); **capture** (the
> archive recorder and the session tap on the shared input); the **identifier** and the fingerprint store
> (**prints**); the **web-api** (event log, live state, event feed, requests); the **public** component (the only
> internet-facing piece); the **catalog** and the **`needlestack` CLI**; **intake** (records from photos); the private
> **console**; the **archive** (lossless takes, keeper, trash); listening **sessions**; the touch **panel**; the **stream** (the MP3 to every reader); **HLS**;
> the **relay** to an external Icecast server; and the outputs that follow the feed (**outputs**, **HA** webhooks,
> **MQTT**). Plus a synthetic-audio test kit and a conformance checker for running installs. See
> [ARCHITECTURE.md](ARCHITECTURE.md) for the design, [DECISIONS.md](DECISIONS.md) for what's settled, and
> [CHANGELOG.md](CHANGELOG.md) for this release (0.1.0rc1) and its known limits.

## How it works (the default, local-only setup)

A Raspberry Pi with a USB audio interface sits between the turntable and your amplifier ([hardware](docs/hardware.md)).

1. **Fill your catalog.** You can add records in four ways:
   - by link: `needlestack add https://musicbrainz.org/release-group/…`, or a Discogs, Apple Music or Wikipedia page;
   - by name: `needlestack add "Joy Division" "Unknown Pleasures"`;
   - by importing a collection: `needlestack import musicbrainz <collection>` or `needlestack import discogs <username>`;
   - by hand: `needlestack add "Mountain" "Climbing!" --side A "Mississippi Queen 2:32" … --side B …` (or photos in Intake).

   Track lists and cover art come from MusicBrainz unless you prefer other sources; `[catalog] lookups = []` asks
   none at all ([offline](docs/catalog-sources.md#offline-no-lookups)).
2. **Play a side.** It streams to your network and is fingerprinted as it plays. The first time, Needlestack doesn't
   know it: `needlestack review` lists what's waiting, with ranked guesses.
3. **Say what it was, once.** `needlestack review ITEM 1` takes the first guess; `needlestack review ITEM rg:… --side A`
   names the record yourself (or `needlestack label PLAY --record rg:… --side A`, by play).
4. **From then on that side is named locally**, track by track, within seconds — offline.

Everything is a CLI command. A page on your LAN shows what's playing and your collection. Nothing is exposed to the
internet and nothing calls a recognition service unless you turn it on.

## Optional, per install

Shazam as a recognizer (unofficial API, personal use) · automatic catalog commits · the collection page on GitHub Pages or any git host instead of served from home (a publisher `git` target) ·
exposure through Tailscale Funnel or any HTTPS proxy · MQTT / webhook events (Home Assistant and friends) · HLS
behind a CDN · party requests and listener presence. Each is a section in [`needlestack.toml`](docs/config.md), off
by default.

## Repository

| Path | |
|---|---|
| [`contracts/`](contracts/) | the contracts: JSON Schemas, [OpenAPI](contracts/api/openapi.json), valid **and** invalid fixtures |
| [`src/needlestack/`](src/needlestack/) | one package per component: `webapi`, `public`, `catalog`, `intake`, `console`, `identifier`, `prints`, `stream`, `archive` (capture, recorder, keeper, export, sessions), `panel`, `hls`, `relay`, `publisher`, `outputs`, `ha`, `mqtt`, `setup`; plus `contracts` (validation), `testkit` (synthetic sides, fingerprint contract) and the CLI |
| [`tests/`](tests/) | contract, provider and consumer tests; fakes; per-engine fingerprint goldens |
| [`tools/`](tools/) | `ci.sh`, `conformance.py` (check a running install), fixture and golden generators |
| [`docs/`](docs/) | [hardware](docs/hardware.md) · [events](docs/events.md) · [APIs](docs/api.md) · [identifier](docs/identifier.md) · [prints](docs/prints.md) · [stream](docs/stream.md) · [archive](docs/archive.md) · [intake](docs/intake.md) · [public](docs/public.md) · [outputs](docs/outputs.md) · [HA](docs/ha.md) · [MQTT](docs/mqtt.md) · [HLS](docs/hls.md) · [relay](docs/relay.md) · [publisher](docs/publisher.md) · [panel](docs/panel.md) · [console](docs/console.md) · [setup](docs/setup.md) · [ports](docs/ports.md) · [a minimal offline install](docs/minimal.md) · [config](docs/config.md) · [credentials](docs/credentials.md) · [backups](docs/backups.md) · [catalog sources](docs/catalog-sources.md) · [interfaces](docs/interfaces.md) · [testing](docs/testing.md) |
| [`needlestack.example.toml`](needlestack.example.toml) | a two-host install with a few options turned on |

## Install on a Raspberry Pi

```sh
git clone https://github.com/se7enmilgram/needlestack && cd needlestack
./setup.sh
```

`setup.sh` installs Needlestack into `.venv`, then asks what each component on this machine needs
([docs/setup.md](docs/setup.md); for one Pi with no internet at all, see [docs/minimal.md](docs/minimal.md)):

- the machine's **role**: `single` (everything here), `turntable` (the audio input, fingerprints, identifier), or
  `server` (the rest);
- which optional components run here (archive, public page, publisher, HLS, relay, outputs, Home Assistant, MQTT,
  intake, panel, console);
- each component's own questions: the **audio input** (ALSA capture devices, USB first, with a level test while a
  record plays), where record details and covers come from, a **Discogs token** if you list Discogs, broker and
  webhook credentials;
- systemd services for the components on this machine, which start at boot. Where public runs, the publisher
  writes the site it serves, with the page Needlestack ships ([docs/page.md](docs/page.md)). At the end setup says
  what isn't running yet and why (the identifier until Olaf is built).

Each component describes its own setup in its package's `setup.toml`, so the wizard knows about every component.
Your config is `~/.config/needlestack/needlestack.toml`, edited in place: setup changes only the keys it asks about,
and your own edits stay. Secrets go in `secrets.env`, mode 600. Data goes in `~/.local/share/needlestack/`. Make
credentials for this install rather than reusing ones another program has. Setup says where to get each one: see
[docs/credentials.md](docs/credentials.md).

Run it again at any time: your answers are the defaults. To change one component, name it:
`./setup.sh capture`, `./setup.sh catalog`, `./setup.sh relay`... (`./setup.sh --list` shows them all).

- `--yes` accepts every current answer.
- `--dry-run` shows the sudo and systemd steps instead of running them.
- `--status` shows what runs here and which secrets are set.

Then check it's working: [First run](docs/setup.md#first-run-is-it-working) (`needlestack status`, what red means,
the logs). Units listen on every address; `[setup] bind` picks one ([ports](docs/ports.md)).

## Run it with Docker Compose

Needs Docker Compose 2.24 or later (`docker compose version`: optional env files, `required: false`).

```sh
cp needlestack.example.toml needlestack.toml      # edit: [urls], [catalog], ...
touch secrets.env public.env && chmod 600 secrets.env public.env   # see docs/credentials.md
mkdir -p data/public data/site console-data archive sessions && sudo chown -R 1000 data console-data archive sessions   # the image's user
docker compose --profile server up -d --build     # web-api :8080, catalog :8081, public :8094 (status :8095)
docker compose ps                                 # each service turns healthy when its /component/status answers
```

- **Ports are loopback-only by default.** Every published port is `127.0.0.1:<port>` until you set its
  `NEEDLESTACK_<NAME>_BIND` in `.env` to an address with a trailing colon: `NEEDLESTACK_CATALOG_BIND=192.0.2.5:`
  (that LAN address), or `0.0.0.0:` (every address). Open only what another machine or a browser needs: on several
  hosts the turntable machine needs web-api and catalog, the server needs prints, the stream and the capture tap.
  Keep `public` on 127.0.0.1 behind whatever takes it to the internet (Tailscale Funnel, a proxy), and its status port
  (`NEEDLESTACK_PUBLIC_STATUS_BIND`) LAN-only at most. Every port: [docs/ports.md](docs/ports.md).
- **Secrets.** Every service reads `secrets.env` except `public`, the internet-facing one, which reads only
  `public.env`: `NEEDLESTACK_PUBLIC_TOKEN` (the same value goes in `secrets.env`: web-api checks it),
  and `NEEDLESTACK_PURGE_TOKEN` with a CDN. Never the admin token: its status-port actions (purge, places update,
  restart; the publisher's purge after a publish) take the public token, which the console, the CLI and the
  publisher send from `secrets.env`.
- **The user.** The image runs as uid 1000 (`needlestack`), never root, with a read-only root filesystem, no
  capabilities and `no-new-privileges`; it writes only to `/data` (its mounts) and a tmpfs `/tmp`. For another uid, set
  `NEEDLESTACK_UID` in `.env` (it is both the build argument and the services' `user:`) and `chown` to it. A directory
  Docker creates for a missing mount source is root's, and the services can't write it: make them first (above, and
  `archive`, `sessions` for those profiles).
- **Backups** land in `/data/backup` (each component's empty `backup_dir`): the same disk as the data. Mount another
  disk at `/backup` (the commented line in `compose.yml`) and set the `backup_dir` keys under it
  ([docs/backups.md](docs/backups.md)).

Pick components with profiles; on several hosts, run the same `compose.yml` on each with that host's profiles and
point `[urls]` in `needlestack.toml` at the others. Ports, the data directory and the image come from `.env`
(`NEEDLESTACK_WEB_API_PORT`, `NEEDLESTACK_WEB_API_BIND`, `NEEDLESTACK_DATA`, `NEEDLESTACK_IMAGE`). Profiles: `server`
(web-api, catalog, public), `console` (the private admin UI on :8090: set `[console] allow` to the networks you trust,
and read [the Docker note](docs/console.md#behind-docker) first), `prints`, `stream`, `publisher`, `intake`, `archive`,
`sessions`, `hls`, `relay`, `outputs`, `ha` and `mqtt`. Capture, the recorder, the identifier and the panel need the
turntable's audio device or screen and run outside Compose (`./setup.sh` on the Pi).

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
is AGPL-3.0 as well; it isn't included here: setup builds a pinned commit of it on the machine the identifier runs on.
