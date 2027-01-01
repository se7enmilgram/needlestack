# relay

The stream sent on to another Icecast server while the turntable is live (decision 92). Optional; off by default.

    python -m needlestack.relay.server --config needlestack.toml [--listen 0.0.0.0:8098] [--data /data/relay]

It runs anywhere that can read the stream and web-api; it needs ffmpeg (the image's `hls` target has it).

## What it does

- It reads web-api `GET /now` every second. While `live` is true (music, until `[identifier] idle_s` of quiet) and
  the switch is on, ffmpeg copies the stream (`[relay] upstream`, empty = `[urls] stream`) to `[relay] target`.
- **On air** means the server took audio (ffmpeg reports bytes sent), not just that ffmpeg is running.
- The song in `now.playing` becomes the mount's title (`/admin/metadata`, once per song).
- **A busy mount** (409: someone else's live set is on it) isn't retried by starting ffmpeg again and again. Every
  `retry_s` it reads the server's `/status-json.xsl`, and starts ffmpeg once our mount is free. A server with no
  readable status page gets ffmpeg itself, waiting twice as long after each refusal, up to 5 minutes.
- Quiet for `idle_s`, or switched off: it leaves the mount.

## Switch and status

The switch is the component's own (`<data>/switch.json`), **off** until you turn it on. Actions (console Components
page, or `needlestack` CLI): **on** (on air within a few seconds if a record is playing, else at the next one) and
**off** (leaves the mount within a second).

| State | When |
|---|---|
| green | on air; switched off; on and waiting for a record; `enabled = false` |
| yellow | connecting; the mount is busy or refused us; web-api `/now` can't be read (it carries on as it was) |
| red | no usable `target`, no password, no ffmpeg |

Details: target, switch, upstream, whether the turntable is live, the last change, the title on the mount, and,
with `[relay] precedence`, whether that mount is live.

## Config

```toml
[relay]
enabled = true
target  = "icecast://source@radio.example.org:8000/fallback"   # no password here
password = "env:NEEDLESTACK_RELAY_PASSWORD"
precedence = "live"           # optional: a mount that takes precedence over ours
```

The password reaches ffmpeg as its icecast `-password` option, never in the target URL, so ffmpeg's error messages
(kept for the status) don't carry it; every line kept or logged is scrubbed of `user:password@` and of the password
itself anyway. ffmpeg can't take it other than on its command line, so another user on the same host can read it
in `ps`: run the relay where only Needlestack's user has a shell (its own container does that).

See [config.md](config.md) for every key.
