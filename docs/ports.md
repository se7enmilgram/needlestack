# Ports

Every component's port, from its setup manifest (`run.port`, `run.url_port`) and `compose.yml`. The contract test
([`tests/test_ports_doc.py`](../tests/test_ports_doc.py)) checks this table against both, and that **Who asks** names
every component whose manifest `needs` its `[urls]` entry.

- **Setup** (systemd units): every port listens on `0.0.0.0`, or on `[setup] bind` when set ([setup.md](setup.md#the-units)).
- **Compose**: every port is published on `127.0.0.1` until its `NEEDLESTACK_<NAME>_BIND` in `.env` names an
  address (`192.0.2.5:`, or `0.0.0.0:` for every address; the trailing colon is part of it).
- **Reach** is who needs it: *LAN* = other machines of the install or your browser on the home network, never the
  internet; *public* = the internet, through Tailscale Funnel, a proxy or a CDN that forwards to it on 127.0.0.1.

| Component | Port | Status port | Compose bind | Reach | Who asks |
|---|---|---|---|---|---|
| web-api | 8080 | 8080 | `NEEDLESTACK_WEB_API_BIND` | LAN | every component, the CLI, the console |
| catalog | 8081 | 8081 | `NEEDLESTACK_CATALOG_BIND` | LAN | web-api, the identifier, intake, archive, sessions, public, the publisher, ha, mqtt, the panel, the CLI, the console |
| identifier | 8082 | 8082 | not in Compose | LAN | web-api (on deck), the panel, the console, the CLI (`announce`), `needlestack status` |
| sessions | 8083 | 8083 | `NEEDLESTACK_SESSIONS_BIND` | LAN | the console, the CLI |
| capture | 8084 | 8084 | not in Compose | LAN | sessions (the tap), the stream (its encoder), the console |
| intake | 8085 | 8085 | `NEEDLESTACK_INTAKE_BIND` | LAN | the console, the CLI (photos) |
| panel | 8086 | 8086 | not in Compose | LAN | the console (status only; `[panel] listen`) |
| prints | 8087 | 8087 | `NEEDLESTACK_PRINTS_BIND` | LAN | the identifier, the catalog (labels), archive, the console, the CLI |
| outputs | 8088 | 8088 | `NEEDLESTACK_OUTPUTS_BIND` | LAN | the console (status only) |
| archive | 8089 | 8089 | `NEEDLESTACK_ARCHIVE_BIND` | LAN | the console, the CLI |
| console | 8090 | 8090 | `NEEDLESTACK_CONSOLE_BIND` | LAN (trusted networks only: `[console] allow`) | your browser |
| recorder | 8091 | 8091 | not in Compose | LAN | the console (status only) |
| stream | 8092 | 8092 | `NEEDLESTACK_STREAM_BIND` | LAN | public, hls, relay, the identifier, players on the LAN |
| public | 8094 | 8095 | `NEEDLESTACK_PUBLIC_BIND`, `NEEDLESTACK_PUBLIC_STATUS_BIND` | public (8094); LAN (8095) | listeners and the page (8094); the console, the publisher's purge, ha (8095) |
| hls | 8097 | 8097 | `NEEDLESTACK_HLS_BIND` | LAN | the console (status only); public serves its files |
| relay | 8098 | 8098 | `NEEDLESTACK_RELAY_BIND` | LAN | the console (status, on/off) |
| publisher | 8099 | 8099 | `NEEDLESTACK_PUBLISHER_BIND` | LAN | the console (status, publish now) |
| ha | 8188 | 8188 | `NEEDLESTACK_HA_BIND` | LAN | the console (status only) |
| mqtt | 8189 | 8189 | `NEEDLESTACK_MQTT_BIND` | LAN | the console (status only) |

Only public's 8094 is ever meant for the internet (decision 77). On one machine with nothing else reaching it, all of
them can stay on 127.0.0.1 but the console (and the stream, for players on the LAN).
