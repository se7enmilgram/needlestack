# needlestack.toml

Contract: [`contracts/schemas/config.schema.json`](../contracts/schemas/config.schema.json) - every key and its
default. Example: [`needlestack.example.toml`](../needlestack.example.toml). Load with `needlestack.contracts.load_config()`.

**An empty file is a working install:** one host, local fingerprints + manual labels, the page on the LAN, nothing
exposed, no outputs, 14 days of events. Secrets (`NEEDLESTACK_ADMIN_TOKEN`, recognizer keys, forge tokens) come from the
environment, never from this file.

| Section | What |
|---|---|
| `[site]` | page title |
| `[urls]` | where each component is reachable; defaults = one Compose project. Split hosts by changing these. |
| `[capture]` | ALSA device, bitrate |
| `[identifier]` | retention of rejected / unlabelled plays, opt-in `recognizers`, outbox size |
| `[catalog]` | auto-commit rule (`handful` of N songs, `whole_side`, `never`), metadata lookups |
| `[web_api]` | event DB path, `retention_days` (14), requests and presence (both off) |
| `[exposure]` | `none` / `tailscale-funnel` / `proxy`, which public operations, CORS origins |
| `[outputs]` | `site_publish` (GitHub or Forgejo Pages repo), `events` (MQTT / webhooks), `hls` - all off |
| `[stack]` | image `registry` + `tag`, `ci` (`github` / `forgejo` / `none`) - per-install choices, no forge is required |
chombo
