# hls

The stream as HLS (decision 85): a rolling playlist and its segments, for players and CDNs that want HLS rather
than one long MP3 connection.

```
python -m needlestack.hls.server --config needlestack.toml --listen 0.0.0.0:8097    # or: docker compose --profile hls up -d
```

## What it does

- Reads the LAN stream: `[hls] upstream`, or `[urls] stream` when that is empty.
- Runs ffmpeg to copy the audio into `[hls] dir` without re-encoding it: `segment_s` seconds per segment (4),
  `list_size` segments in the playlist (6), and old segments deleted after `delete_threshold` more (15).
- Names segments by epoch second (`seg_<epoch>.ts`), so a restart never reuses a name a cache already holds.
- Restarts ffmpeg with backoff (1, 2, 4, 8, 15, 30 s) when it exits. A run of a minute or more resets the backoff.
- Restarts ffmpeg when the playlist stays older than three times `stale_s` while ffmpeg is still running (a hung
  read).
- Deletes a previous run's leftover segments and temp files before each start.
- Reads the stream with `user_agent` (`needlestack-hls/1`). Public's `internal_agents` default (`needlestack-`)
  already skips it, so it is never counted as a listener.

It serves nothing to the internet. The public component serves the same directory at `/hls/*` (getHls; set
`[public] hls_dir`, mounted read-only), so public stays the only internet-facing component (decision 77).

## What public sends

Only `*.m3u8` and `*.ts` names are served; anything else is a 404.

| | Content-Type | Cache-Control | Surrogate-Control | Surrogate-Key |
|---|---|---|---|---|
| playlist | `application/vnd.apple.mpegurl` | `no-cache` | `max-age=2` | `hls hls-playlist` |
| segment | `video/mp2t` | `public, max-age=3599, immutable` | `max-age=3599` | `hls hls-segment` |
| error | `text/plain` | `no-store` | `max-age=1` | — |

- **CORS:** `Access-Control-Allow-Origin: *`, because any page may play it. `OPTIONS` answers 204 and may be cached
  for a day.
- **Other headers:** single byte ranges (206/416), `ETag` and `Last-Modified`.

## Sharing the directory

The segments are small and short-lived, so a tmpfs is the right home (about 32 MB is plenty). In Compose, the `hls`
volume in `compose.yml` is a tmpfs: the hls service mounts it at `/hls` and public mounts it at `/hls:ro`. Set
`[public] hls_dir = "/hls"`.

## Status and actions

- **green:** the playlist is fresh (no older than `stale_s`, 20), or `[hls] enabled` is false.
- **yellow:** ffmpeg is running but the stream isn't arriving (the turntable's encoder is off), or ffmpeg is between
  restarts.
- **red:** ffmpeg isn't installed, or `dir` can't be written.

Actions:

- **Reconnect to the stream now:** stops ffmpeg now. The next one starts within a second, and new segments follow a
  few seconds later.
- **Restart service.**

## Image

ffmpeg is only in the image's `hls` build target (`docker build --target hls .`). The default image stays without
it.
