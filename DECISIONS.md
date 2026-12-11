# Decisions

| # | Date | Decision |
|---|---|---|
| 1 | 2026-12-10 | Audience: friends with a Raspberry Pi who can follow a README. |
| 2 | 2026-12-10 | Scope includes streaming and the web page, not only identification. |
| 3 | 2026-12-10 | License: **AGPL-3.0-or-later** for the whole project (compatible with Olaf, the fingerprint engine). |
| 4 | 2026-12-10 | Docker Compose per component; components may run on different hosts. (Single-host setup: see 43.) |
| 5 | 2026-12-10 | GitHub Pages (template repo) hosts the static site; web-api also serves it on the LAN ("LAN mode"). |
| 6 | 2026-12-10 | Public exposure (e.g. Tailscale Funnel) is an optional, loosely coupled adapter. |
| 7 | 2026-12-10 | Default identification = local fingerprints + manual identification; Shazam is an opt-in plugin. |
| 8 | 2026-12-10 | Every action is a local CLI command over an admin API; Home Assistant is an optional overlay. |
| 9 | 2026-12-10 | Outputs are isolated and configurable. Event publishing (MQTT / webhooks) is optional per site; the core needs no broker. |
| 10 | 2026-12-10 | ~~Manual identification UX: CLI and LAN page from day one.~~ Superseded by 29. |
| 11 | 2026-12-10 | Requests/party and listener presence: in the public repo, off by default. HLS/CDN: documented optional output. Site specifics (HA automations, shelf light, Fastly, Loki, network layout) live in a private overlay repo. |
| 12 | 2026-12-10 | Repo stays local (Forgejo, private) until ready to publish. Public home: **github.com/se7enmilgram/needlestack** (decision 31). |
| 13 | 2026-12-10 | Unit-test architecture for everything built: contracts (JSON Schema + fixtures) between components are tested from both sides; see docs/testing.md. |
| 14 | 2026-12-10 | web-api is the broker: SQLite event log, **14-day** retention by default (`web_api.retention_days`); seq never reused; producers keep a local outbox. |
| 15 | 2026-12-10 | Labelling split: catalog decides what records exist, identifier decides which play belongs to which. Required: a zero-config default that works (label by artist + title). |
| 16 | 2026-12-10 | Stack: Python, SQLite, JSON Schema 2020-12 + OpenAPI 3.1; site tests validate the same schemas in JS when the site is ported. |
| 17 | 2026-12-10 | Exposure publishes only `public` operations (default getNow, getEvents, getStream, addRequest, voteRequest); admin operations can never be exposed (load-time error); CORS + rate limits. |
| 18 | 2026-12-10 | Shazam = opt-in plugin, documented as unofficial / personal use. Olaf licence checked: AGPL-3.0. |
| 19 | 2026-12-10 | Image registry is a stack-level setting (`[stack] registry`); no forge is required. |
| 20 | 2026-12-10 | Tests use synthetic audio tuned to real-world levels, never recordings. Fingerprints are tested by engine-agnostic properties plus per-engine goldens ("this audio produced these prints"). |
| 21 | 2026-12-10 | CI: GitHub Actions or Forgejo Actions, chosen per install (`[stack] ci`); both run `tools/ci.sh`. |
| 22 | 2026-12-10 | Feed contract built from scaffold data now (SQLite log + fake, same tests). API schemas iterate until publishable. |
| 23 | 2026-12-10 | Public tree: no local names/addresses (hygiene test + private word list outside the repo); common components by name are fine; real album names fine; git author identity acceptable. |
| 24 | 2026-12-10 | Existing file shapes are the starting contract: `catalog.json` and `now.json` keep their current fields (now + `v`, `seq`). |
| 25 | 2026-12-10 | Name: **Needlestack** (the needle in the haystack). Package `needlestack`, CLI `needlestack`, config `needlestack.toml`, env `NEEDLESTACK_*`. |
| 26 | 2026-12-10 | `/recent.rss` (web-api) and `/plays.json` (catalog) are contracted public operations, tested from a synthetic-evening test rig; per-record play state lives in plays.json, not catalog.json. `/presence` is contracted but trusted (fire-and-forget POST; not live-checked). |
| 27 | 2026-12-10 | Shadow mode first: the new web-api runs beside the prototype, fed by a bridge in the site overlay, with live parity checks before anything is switched. |
| 28 | 2026-12-10 | Default posture = **local only**: fingerprints from your own plays, records attributed by hand (CLI / LAN page), catalog filled from MusicBrainz/Discogs links or collection imports, `commit_rule = never`, no recognizer, nothing exposed, images built locally, no CI. Everything else is opt-in. |
| 29 | 2026-12-10 | Default interactions are **entirely CLI** (add, import, label, answer, undo); the LAN page displays. Record details and artwork come from MusicBrainz first; `[catalog] lookups` / `artwork` are ordered preference lists a site can reorder (Discogs, Apple, Wikipedia). |
| 30 | 2026-12-10 | Not published to PyPI. Install from a clone (`pip install -e .`, what `tools/ci.sh` does) or use the container images built from the repo. |
| 31 | 2026-12-10 | Public repo `se7enmilgram/needlestack`. Contract identifiers live under its Pages URL: schemas `https://se7enmilgram.github.io/needlestack/schemas/…`, RSS extension namespace `…/ns/rss/1`. |
| 32 | 2026-12-11 | The catalog serves cover art itself (`/covers/…`); publishing covers and catalog to Pages is the optional `site_publish` output. |
| 33 | 2026-12-11 | Record ids stay release groups (`rg:…`, so existing ids and plays survive); the pressing you own is a separate `release` field (`mb:` / `discogs:`) that the track list comes from. Track positions are unique per album: discs numbered separately become `2-3`. |
| 34 | 2026-12-11 | Shelf location is a core, free-text field (plus a sort position); deriving shelf order from photos is a site overlay. |
| 35 | 2026-12-11 | Questions belong to the catalog and are answered by `needlestack answer` (core). Pushing them to a phone (Home Assistant buttons) is an overlay calling the same operation. |
| 36 | 2026-12-11 | Catalog sources are adapters that produce **drafts** (`catalog#/$defs/draft`). Identity comes from the source that named the record; details follow `[catalog] lookups`, covers follow `[catalog] artwork`. A link's own source always works, whatever the config. Apple and Wikipedia stay listed but are unimplemented (skipped with a note). |
| 37 | 2026-12-11 | Choosing the pressing: songs heard and their order first, then vinyl, the most common vinyl track count, side letters, earliest. A match by name can come back as `review`; links are trusted. |
| 38 | 2026-12-11 | Polite HTTP is core: a User-Agent with `[catalog] contact`, per-host gaps (MusicBrainz 1.1 s, Discogs 2.5 s), retries honouring Retry-After, a 30-day cache in the catalog database, and tokens never in cache keys. Tests serve trimmed real-shape fixtures by URL and fail on any unrouted URL. |
| 39 | 2026-12-11 | Apple Music (iTunes Search API) and Wikipedia (MediaWiki API) are sources too; neither needs a key. Apple is digital-only, so a match by name is always `review`. Wikipedia counts only album articles whose infobox artist matches, and its covers are the article's lead image. Wikipedia fixtures are synthetic, so no CC BY-SA text is in the repo. Discogs needs `NEEDLESTACK_DISCOGS_TOKEN` for everything: it has refused anonymous requests since at least 2026-12-11, found by a live smoke test. Without a token Discogs sends nothing and says how to get one. |
| 40 | 2026-12-11 | Catalog service: operations are routed from `openapi.json` and request bodies validated before they run. Events go through an outbox in `catalog.sqlite3`, so a web-api outage loses nothing. New event `record.removed`. A name match needing review is a 409 that names the link to add instead. Questions and undo answer 501 until steps 5 and 6. The `needlestack` CLI is a stateless client with exit codes 0/1/2/3. |
| 41 | 2026-12-11 | The catalog follows web-api's feed by polling `?since=`, with a persisted cursor. It keeps play events itself, so play counts outlive web-api's retention, and counts any gap. It asks `what_record` when a side ends unlabelled. Answers add the record; offline, that's a `local:` record from the play's gaps. They then queue a `labelPlay` call to the identifier, retried while the identifier is down. A label from the identifier answers the question too. |
| 42 | 2026-12-11 | Automatic commits port the prototype's rules. `handful`: N+ songs in order, at most one skip, at most one stray from 4 up, album name agrees on 2/3. `whole_side`: every track of a side. A record you own that fits always wins, with no lookup. A commit comes with a `confirm_record` question. Undo rejects the record for good. `never` keeps candidates only. |
| 43 | 2026-12-11 | `setup.sh` targets one Raspberry Pi (or any one Debian/Ubuntu host). It runs components from a venv as systemd services: Compose v2 needs Docker's own apt repo on Raspberry Pi OS. Compose stays the route for several hosts. Answers live in `setup.state`; `needlestack.toml` is generated from them, and secrets stay in `secrets.env` (0600). Every step is re-runnable on its own (`./setup.sh discogs`). The logic is in a stdlib Python helper, unit-tested, and the script is tested end to end in `--dry-run` with shims. |
| 44 | 2026-12-11 | Credentials are made for each install, never carried over from another program or an earlier install (including the prototype this project grew from). `setup.sh` says where to get each one (Discogs token, an MQTT user, webhook URLs), checks it where that's harmless (Discogs identity, an MQTT login that publishes nothing; webhooks are only shape-checked, since a POST would fire them), takes it without echo and keeps it only in `secrets.env`. The config refers to credentials by name (`env:NEEDLESTACK_WEBHOOK_1`, MQTT password from `NEEDLESTACK_MQTT_PASSWORD`). The admin token is generated locally. |

## Open

- Capture encoder: keep darkice, or ffmpeg only.
- Whether `site-publish` pushes `catalog.json` to the Pages repo (current behaviour) or the page fetches it from the catalog when exposed.
- Forgejo Actions runner for this repo (none installed yet).
