# Existing prototype → components

How the prototype this project grew out of maps onto the components. "Overlay" = a site's private repo, not core.

| Prototype piece | Component | Notes |
|---|---|---|
| darkice + Icecast on the Pi | capture, icecast | core |
| identifier service (sides, gaps, Olaf store, Shazam) | identifier (+ `shazam` plugin) | recognizer split out; events instead of direct calls |
| Pi web service (now.json, requests, presence) | web-api | requests/presence off by default; now.json shape kept (+ `v`, `seq`) |
| catalog builder (MusicBrainz/Discogs lookups, commit rules) | catalog | catalog.json shape kept; Discogs import added |
| answer handler + Home Assistant webhooks | admin API + **overlay** (HA) | HA calls the admin API |
| GitHub Pages site | site | `config.json` instead of hardcoded URLs |
| Tailscale Funnel | exposure/tailscale-funnel | optional |
| HLS behind a CDN (e.g. Fastly) | outputs/hls + **overlay** (CDN) | |
| HA sensor, phone push, shelf light, Discord | outputs/events + **overlay** | |
| Loki visitor beacon / Grafana dashboards | **overlay** | |
| 7" singles intake from label photos | **overlay** | |
