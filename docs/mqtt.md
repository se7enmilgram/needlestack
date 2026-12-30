# mqtt: the stream as a Home Assistant device (decision 90)

`python -m needlestack.mqtt --config needlestack.toml [--listen 0.0.0.0:8189] [--data /data/mqtt]`

One device with these entities, made by HA's MQTT device discovery: Player (playing / between records / idle),
Track, Artist, Album, Cover (an image), Listening, Listeners (with places), Requests (closed / open / active),
Request count (with the list and when requests close) and a **Requests mode** select (auto / open / closed).
Needs paho-mqtt: `pip install needlestack[mqtt]`. Off by default.

```toml
[mqtt]
enabled = true
broker = "mqtt://user@broker.local:1883"    # or env:NAME; password from NEEDLESTACK_MQTT_PASSWORD
topic = "needlestack"                       # <topic>/state, /cover, /availability, /requests_mode/set
device_id = "needlestack"                   # HA's identifier and the unique_id prefix: keep it to keep the entities
device_name = "Needlestack"
page_url = ""                               # the public catalog page: the device's link + the base for cover paths
```

- **One standing connection** with a last will: `<topic>/availability` is `offline` the moment this stops, and
  `online` only while it is connected and web-api's `/now` answered within `fresh_s` (90 s).
- **State** is web-api's `/now`, re-read on every feed event and every `poll_s` (30 s), published as one retained
  JSON document on `<topic>/state` so every entity updates together, and only when it changed. The cover URL goes
  on `<topic>/cover` and stays when nothing plays. Listener counts are the public component's sessions; how each
  listens (`hls` / `mp3`) isn't in `/now` and is null.
- **Discovery** (`ha_discovery`, on): `<discovery_prefix>/device/<device_id>/config`, retained, sent on every
  (re)connect. The broker user needs to publish there and to use `<topic>/#`.
- **Requests mode**: a message on `<topic>/requests_mode/set` is carried out with web-api's `setParty`
  (`POST /party {"mode"}`) using `NEEDLESTACK_ADMIN_TOKEN`; the new mode comes back through `/now`. Without the
  token the select does nothing, and status says so.

Status: green with what the device shows ("Den Turntable: playing, 3 listening"); yellow while connecting or when
`/now` isn't answering (the device shows unavailable); red when the broker refuses the login. Actions: **Publish
everything again now** (discovery, availability, cover, state; a broker that lost its retained messages) and
restart.

`[outputs] events.mqtt` is something else: every feed event, raw, on `<prefix>/<type>`, for whatever wants them.
