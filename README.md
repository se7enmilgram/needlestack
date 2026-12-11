# Needlestack

<https://github.com/se7enmilgram/needlestack>

**Find the needle in the haystack.** Put a record on and Needlestack names every track as it plays — from
fingerprints of your own earlier plays, on your own network, without a recognition service.

> **Status: pre-alpha — not installable yet.** What exists today: the contracts between components (schemas,
> OpenAPI, fixtures), the web-api (event log, live state, event feed, recently-played RSS), the **catalog** service
> and the **`needlestack` CLI** for it (records from MusicBrainz, Discogs, Apple Music or Wikipedia, covers,
> collection imports), a synthetic-audio test kit and a conformance checker for running installs. Capture, the
> identifier and the web page are being ported from a working prototype. See [ARCHITECTURE.md](ARCHITECTURE.md) for the design and
> [DECISIONS.md](DECISIONS.md) for what's settled.

## How it works (the default, local-only setup)

A Raspberry Pi with a USB audio interface sits between the turntable and your amplifier.

1. **Fill your catalog.** You can add records in three ways:
   - by link: `needlestack add https://musicbrainz.org/release-group/…`, or a Discogs, Apple Music or Wikipedia page;
   - by name: `needlestack add "Joy Division" "Unknown Pleasures"`;
   - by importing a collection: `needlestack import musicbrainz <collection>` or `needlestack import discogs <username>`.

   Track lists and cover art come from MusicBrainz unless you prefer other sources.
2. **Play a side.** It streams to your network and is fingerprinted as it plays. The first time, Needlestack doesn't
   know it: `needlestack questions` lists what's waiting.
3. **Say what it was, once.** `needlestack label 12 rg:… A`.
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
| [`src/needlestack/`](src/needlestack/) | `contracts` (validation), `webapi`, `catalog`, `testkit` (synthetic sides, fingerprint contract) |
| [`tests/`](tests/) | contract, provider and consumer tests; fakes; per-engine fingerprint goldens |
| [`tools/`](tools/) | `ci.sh`, `conformance.py` (check a running install), fixture and golden generators |
| [`docs/`](docs/) | [events](docs/events.md) · [APIs](docs/api.md) · [config](docs/config.md) · [catalog sources](docs/catalog-sources.md) · [testing](docs/testing.md) |
| [`needlestack.example.toml`](needlestack.example.toml) | a two-host install with a few options turned on |

## Try the catalog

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
sh tools/ci.sh                 # venv, install, full test suite (needs Python 3.11+)
.venv/bin/pytest -k webapi     # a subset
docker build -t needlestack .  # the components image (web-api by default; catalog: python -m needlestack.catalog.server)
```

Needlestack isn't published to PyPI; run it from a clone or from the images built here.

Rule of the house: nothing crosses a component boundary without a contract test — see
[docs/testing.md](docs/testing.md). Tests use synthetic audio only; no recordings live in this repository.

## License

[AGPL-3.0-or-later](LICENSE). The fingerprint engine used by the identifier, [Olaf](https://github.com/JorenSix/Olaf),
is AGPL-3.0 as well.
