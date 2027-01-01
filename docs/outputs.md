# Outputs

Outputs act on what's playing: the stream's title, MQTT, webhooks, and whatever an overlay adds (a light by the
turntable, a home-automation sensor, a chat card). **Nothing calls an output**: each follows web-api's event feed
([events.md](events.md)), so the identifier never waits for one, and a slow or dead target never delays another
(decision 69).

    python -m needlestack.outputs --config needlestack.toml [--listen 0.0.0.0:8088] [--data /data/outputs]

All are off by default ([config.md](config.md), `[outputs]`). With none enabled the runner says so and exits.

## Following the feed

`needlestack.outputs.follow.Follower` is the shared follower (`needlestack.follow`, also the catalog's): it reads
`GET /events?since=N` every 2 s and offers each event to each sink.

- **No replay.** A follower without a position starts at the end of the feed: switching an output on must not send
  last week's tracks to a phone. Its position is kept in `<data>/cursor.json`; a restart carries on from there.
- **What each sink needs** is declared, not coded: `fresh_s = N` (`fresh(N)`: an event more than N s old is counted
  as "too old" and never handed to the sink: now playing, request and listener pushes, stream titles, the Discord
  card), `latest_only` or `need = "latest"` (state mirrors: the shelf light, the presence heartbeat, mqtt), or
  neither (`every`: the events webhook and MQTT event outputs). Status shows each sink's need and its too-old count.
- **Purged events** (the follower was off longer than web-api keeps events) are skipped, logged the shared way
  (`<name>: events A..B (N) were purged by web-api before they were read`) and counted in `cursor.json`
  (`missed`, `last_gap`). Status shows the count; it turns yellow for a day only if a sink needs every event.
- **Unknown event types** are skipped; an event that breaks the contract is logged and skipped (tolerant reading,
  [events.md](events.md)).
- **One thread per sink.** `offer()` never blocks. A failed delivery is retried twice with a backoff, then dropped and
  counted; the sink goes on with the next event. A sink can be `latest_only` (only its newest waiting event
  matters: the stream title). A sink's queue holds at most `max_queue` events (1000): when one is full the follower
  stops reading the feed until it drains (status yellow, "… events waiting"), so nothing is dropped. If
  `cursor.json` can't be written (a full disk, a read-only remount) the sink keeps working, its status row says
  "position not saved: …" (yellow), and the next event it finishes tries the save again.
- **Nothing queued is lost on a restart.** The position saved in `cursor.json` is held back to the oldest event a
  sink still has waiting, and each sink's last finished seq is kept beside it (`delivered`, only while it is ahead
  of the position). A restart reads from the held position again and hands each sink only what it hadn't finished.
  Delivery is **exactly once** per sink except the one event a sink was delivering when the runner died, which it
  may get twice (at least once for that one event). An event a sink gave up on counts as finished.

## Built in

| Output | Config | What it does |
|---|---|---|
| Stream title | `[outputs] stream_titles` | `track.identified` sets the stream's title (the stream component's `setStreamTitle`, admin token; `target = "icecast"` uses an Icecast mount's admin `updinfo`, password from `NEEDLESTACK_ICECAST_ADMIN_PASSWORD`): "Artist - Title"; a `guess` as "Title (probably)" (unless `guesses = false`); `play.ended` sets `idle_text` ("Between records"; empty = leave the last title). A title older than 10 minutes is never sent. |
| MQTT | `[outputs] events.mqtt` | Every event (filtered by `types`) published at QoS 0 to `<prefix>/<type>` as its JSON, and a **retained** `<prefix>/now`: `{"playing", "play_id", "track", "since"}`, so a sensor that connects later knows at once. `mqtt://user@host:port/prefix`, password from `NEEDLESTACK_MQTT_PASSWORD`; one short connection per event. |
| Webhooks | `[outputs] events.webhooks` | Every event (filtered by `types`) POSTed as JSON to each URL. `env:NAME` reads a URL from the environment (keep secrets in it out of the config file). |

`types` are patterns: `["*"]` (everything), `["track.*", "play.ended"]`.

## Writing one

A sink is a `needlestack.outputs.follow.Sink` with a `name`, optional `types` and `latest_only`, and
`handle(event)`; raising means "failed, retry". An overlay runs its sinks with the same follower:

```python
from needlestack.outputs.follow import Follower, Sink, http_fetch

class Lamp(Sink):
    name = "lamp"
    def handle(self, ev):
        if ev["type"] == "groove.locked":
            ...   # the needle is stuck: flash something

Follower(http_fetch("http://web-api:8080"), [Lamp(types=["groove.*", "play.*"])], data_dir="/data/lamp").run()
```

Status: the runner serves `GET /component/status` on `--listen` (green: following; yellow: an output failing; red:
the feed can't be read). Add it to `[console] components` to see it on the Components page.
