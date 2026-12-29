# needlestack.toml

Contract: [`contracts/schemas/config.schema.json`](../contracts/schemas/config.schema.json) - every key and its
default. Example: [`needlestack.example.toml`](../needlestack.example.toml). Load with `needlestack.contracts.load_config()`.

**An empty file is a working install, and the defaults are the local-only posture:** one host; identification from
your own plays' fingerprints only (no recognizer, nothing leaves the network except catalog lookups); every record
attributed by hand from the CLI (`needlestack label`); the catalog filled from MusicBrainz or Discogs links or a
collection import, with details and artwork from MusicBrainz first; the page on the LAN; nothing exposed; no outputs; 14 days of events. Secrets (`NEEDLESTACK_ADMIN_TOKEN`, `NEEDLESTACK_DISCOGS_TOKEN`, `NEEDLESTACK_MQTT_PASSWORD`, `NEEDLESTACK_WEBHOOK_<n>`, `NEEDLESTACK_RELAY_PASSWORD`,
recognizer keys, forge tokens) come from the environment, never from this file; settings that hold one say `env:NAME`.
Make credentials for each install rather than reusing another program's: [credentials](credentials.md) says where to
get each one, and `setup.sh` walks through them.

| Section | What |
|---|---|
| `[site]` | page title |
| `[urls]` | where each component is reachable; defaults = one Compose project. Split hosts by changing these. |
| `[capture]` | ALSA device, bitrate |
| `[prints]` | the fingerprint store ([prints.md](prints.md)): `data` dir, `listen`, `engine` (olaf), `keep_per_side` (3), retention of rejected / unlabelled plays (`retain_days` 180, `pending_days` 365), daily backups (`backup_dir`, `backup_keep` 3), the speed prior (`speed_prior`, `speed_prior_min` 20, `speed_prior_share` 0.95) and hit statistics (`segment_s` 10) |
| `[identifier]` | `mode` (`live`; `shadow` = beside another identifier: lookups only, events to a file), `audio` (`stream` = `urls.stream`, or `device` = `[capture] device`), `listen` (`0.0.0.0:8082`), `data` (outbox, resume state), `engine` + `olaf_dir` (Olaf, built outside Needlestack), `side_state` (the file the archive recorder follows; empty = none); opt-in `recognizers`, `outbox_max`; how sure the matcher must be before it keeps a record: `settled_fit`, `keep_misfits`, `keep_album_votes` (2 each; [identifier.md](identifier.md#resolution)); the [tunables](identifier.md#tunables) as keys (`local_every`, `local_min_age`, `local_misses`, `local_backoff`, `id_at`, `id_at_with_library`, `recheck_s`, `on_deck_s`, `flip_s`, `resume_max_gap`, `rejoin_s`, `retain_min_s`, `idle_s`) |
| `[catalog]` | auto-commit rule (`never` by default; `handful` / `whole_side` need a recognizer, and also file a single heard on both sides: `single_side_max_s` 480, `flip_window_s` 600); `lookups` and `artwork`: sources in order of preference (default MusicBrainz; see [catalog-sources.md](catalog-sources.md)); `contact` for the User-Agent |
| `[web_api]` | event DB path, `retention_days` (14), requests (off), `party_idle_minutes`, `on_deck_minutes`, `live_window_s`, `trusted_proxies` |
| `[public]` | the internet-facing component ([public.md](public.md)): `site_dir` (empty = Pages), `data`, `base_url`, `browser_ttl_s` (60), `surrogate_ttl_s` (86400), `stale_while_revalidate_s` (60), `stale_if_error_s` (604800), `[public.purge]` `kind` (`none` / `fastly`), `service_id`, `scan_s` (0: purge only when triggered), `soft` (true); listeners: `presence` (off), `presence_level`, `max_streams`, `trusted_proxies`, `geoip_db`, `asn_db`, `listen_log` (off), `listen_syslog` (host:port; empty = the service log), `listen_tag`, `join_s` (20), `quiet_s` (1800), `batch_s` (20), `internal_agents`; `visits` (off); `live_dir` (decision 84); `hls_dir` (empty = no `/hls/*`; decision 85) |
| `[hls]` | the hls component ([hls.md](hls.md)): `enabled` (off), `upstream` (empty = `[urls] stream`), `dir` (`/hls`), `playlist` (`live.m3u8`), `segment_s` (4), `list_size` (6), `delete_threshold` (15), `read_timeout_s` (15), `stale_s` (20), `user_agent` (`needlestack-hls/1`), `ffmpeg` |
| `[exposure]` | `none` / `tailscale-funnel` / `proxy`, which public operations, CORS origins |
| `[archive]` | the archive component ([archive.md](archive.md)): `root` (the keeper's `--root`), `grace_days` (30: the keeper's `--grace-days`, shown as when each spare will be pruned) |
| `[sessions]` | private listening sessions: `dir` (one folder per session), `max_hours` (12: a forgotten session stops itself) |
| `[intake]` | photos of records you own, read and filed ([intake.md](intake.md)): `data`, `max_photo_mb` (25), `pair_window_h` (12: two labels pair into one single only within this), `[intake.reader]` `kind` (`manual`: you type what it is; `openai_compat`: a vision model), `url`, `model`, `api_key_env` (empty = a local server; a hosted one is an opt-in), `timeout_s`, `find_size`, `read_size`, `body` (merged into each request) |
| `[console]` | the private admin UI: `allow` (CIDR ranges it answers; default private ranges, so list only trusted networks if you run a guest Wi-Fi), `trusted_proxies`, `session_hours`, `title`, `plan_file` (the private set planner, default `/data/console/plan.json`; empty = memory only), `changeover_s` (seconds allowed between planned records, default 60), `share_base` (the public URL session share links live under, for showing full links), `components` (name -> URL for the Components page; empty = every `[urls]` entry but the stream); login with `NEEDLESTACK_CONSOLE_PASSPHRASE` or the admin token |
| `[outputs]` | `site_publish` (GitHub or Forgejo Pages repo), `events` (MQTT / webhooks), `stream_titles` (the stream's title from `track.identified`; Icecast admin password from `NEEDLESTACK_ICECAST_ADMIN_PASSWORD`; [outputs.md](outputs.md)), `relay` (to an external Icecast mount while a record plays: `url = "icecast://user@host:port/mount"`, password from `NEEDLESTACK_RELAY_PASSWORD`, optional `precedence` mount) - all off |
| `[panel]` | the touch screen by the turntable ([panel.md](panel.md)): serial `port` (`auto`), `baud` (460800), `question_s` (60), `identify_timeout_s` (120), `answers` (true: anyone at the panel can answer questions; needs the admin token), `brightness`, `art_base`, `listen` (`0.0.0.0:8086`: component status and actions; empty = none) |
| `[stack]` | image `registry` (empty = build locally) + `tag`, `ci` (`none` / `github` / `forgejo`) - per-install choices, no forge is required |
