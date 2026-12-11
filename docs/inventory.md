# What exists today → where it goes

The current install (one person's) mapped onto the components. "Overlay" = private site repo, not core.

| Today | Component | Notes |
|---|---|---|
| Pi darkice + Icecast | capture, icecast | core |
| Pi vinyl-id (sides, gaps, Olaf fpstore, Shazam) | identifier (+ shazam plugin) | split recognizer out; emit events instead of direct calls |
| Pi vinyl-web (now.json, requests, presence) | web-api | requests/presence off by default |
| chombo vinyl.py / lookup.py (catalog build, commit rules) | catalog | generalise sources; Discogs import |
| chombo answer.py + HA webhook automations | cli/admin API + **overlay** (HA) | HA calls the admin API |
| GitHub Pages repo + app.js | site | config.json instead of hardcoded URLs |
| Funnel on chombo | exposure/tailscale-funnel | optional |
| HLS via Fastly | outputs/hls + **overlay** (CDN) | |
| HA sensor, phone push, shelf light, Discord | outputs/events + **overlay** | |
| Loki beacon / dashboards | **overlay** | |
| 45s intake (Claude label reading) | **overlay** | not core |
