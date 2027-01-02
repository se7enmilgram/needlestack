# ha: Home Assistant webhooks (decision 90)

`python -m needlestack.ha --config needlestack.toml [--listen 0.0.0.0:8188] [--data /data/ha]`

Follows web-api's event feed (like [outputs](outputs.md): its position in `<data>/cursor.json`, a first start begins
at the end of the feed, never replaying old events to a phone) and posts to Home Assistant webhooks. Each webhook
in `[ha]` that is set turns its output on; webhook URLs carry their secret, so give them as `env:NAME`. Off by
default. The device itself (sensors, cover, the requests-mode select) is the [mqtt](mqtt.md) component.

| `[ha]` key | Posts | Body |
|---|---|---|
| `now_playing` | each named track; a gap; a side's end | `{"event": "track", artist, title, album, image, notify}` (`notify` false and "(probably)" for a guess); `{"event": "clear", "reason": "gap" \| "side_over"}` |
| `shelf_light` | a light by the turntables | `{"event": "white"}` when a side ends, `{"event": "blink", ...}` at each of `shelf_light_stages` (default 30 / 60 / 120 s of silence, body `stage` 1 / 2 / 3; a stage's fields other than `after_s` are its body, e.g. `{after_s = 30, speed = 207, intensity = 234}` for a light effect), `{"event": "stuck", title, record}` on a locked groove, `{"event": "restore"}` when music is back or after 300 s |
| `request_push` | a listener's new request | `{"event": "request", artist, title, cover, where, open, tag}` (`where` = shelf + neighbours from `page`'s catalog.json) |
| `listener_push` | `listener.joined` from [public](public.md) | `{"event": "listeners", new, places, total, playing}` |
| `heartbeat` | every `heartbeat_s` (60), and at once when the listener count crosses zero | `{"ok", "mode", "sessions", "listeners", "hls", "relay", "pi_snapshot_age_s", "via"}`; `ok` = [public](public.md)'s status (`[urls] public`) answers and isn't red |

`page` (the public catalog page) makes cover paths absolute and gives requests their shelf. Nothing older than ten
minutes is posted (two for listener pushes and the heartbeat's zero crossing): a restart doesn't re-announce.

Status: green while it follows the feed; yellow when a webhook is failing (each output with its count of posts sent
and given up); red when the feed can't be read.
