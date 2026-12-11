# Decisions

| # | Date | Decision |
|---|---|---|
| 1 | 2026-12-10 | Audience: friends with a Raspberry Pi who can follow a README. |
| 2 | 2026-12-10 | Scope includes streaming and the web page, not only identification. |
| 3 | 2026-12-10 | License: **AGPL-3.0-or-later** for the whole project (compatible with Olaf, the fingerprint engine). |
| 4 | 2026-12-10 | Docker Compose per component; components may run on different hosts. |
| 5 | 2026-12-10 | GitHub Pages (template repo) hosts the static site; web-api also serves it on the LAN ("LAN mode"). |
| 6 | 2026-12-10 | Public exposure (e.g. Tailscale Funnel) is an optional, loosely coupled adapter. |
| 7 | 2026-12-10 | Default identification = local fingerprints + manual identification; Shazam is an opt-in plugin. |
| 8 | 2026-12-10 | Every action is a local CLI command over an admin API; Home Assistant is an optional overlay. |
| 9 | 2026-12-10 | Outputs are isolated and configurable. Event publishing (MQTT / webhooks) is optional per site; the core needs no broker. |
| 10 | 2026-12-10 | Manual identification UX: CLI **and** LAN page from day one. |
| 11 | 2026-12-10 | Requests/party and listener presence: in the public repo, off by default. HLS/CDN: documented optional output. Site specifics (HA automations, shelf light, Fastly, Loki, network layout) live in a private overlay repo. |
| 12 | 2026-12-10 | Repo stays local (Forgejo, private) until ready to publish. |
| 13 | 2026-12-10 | Unit-test architecture for everything built: contracts (JSON Schema + fixtures) between components are tested from both sides; see docs/testing.md. |

## Open

- Project name (`vinyl-core` is a working name).
- Event log retention in web-api (default proposal: 30 days).
- Capture encoder: keep darkice, or ffmpeg only (one fewer dependency; darkice is GPL, separate process either way).
- Whether `site-publish` pushes `catalog.json` to the Pages repo (current behaviour) or the page fetches it from the
  catalog service when exposed.
