# Component APIs (v1 draft)

All JSON over HTTP. Bodies that have a schema are validated in tests (`contracts/schemas/*`). Admin calls need
`Authorization: Bearer <token>` (per-site token from the env file); reads are open on the LAN.

## web-api

| Call | Contract |
|---|---|
| `GET /now` | `now.schema.json`; must equal `fold_now(events)` (tested) |
| `GET /events` (SSE) | each `data:` line is an `event`; `id:` = seq; `Last-Event-ID` resumes |
| `GET /events?since=N` | JSON array of `event`, seq > N, oldest first <a id="feed"></a> |
| `POST /events` (admin) | body = event without `seq`; 202 + assigned event, 422 + errors if invalid |
| `GET /live.mp3` | relay of the Icecast stream |
| `GET /` | the site bundle (LAN mode) |

## identifier

| Call | Purpose |
|---|---|
| `GET /state` | current play/track/levels (diagnostics) |
| `POST /announce` `{record_id, side}` | "I'm putting this on" — labels the current/next play |
| `POST /plays/{id}/label` `{record_id, side}` | manual label |
| `GET /plays?status=pending` | plays waiting for an answer |
| `POST /plays/{id}/restore` | un-reject a retained play |

## catalog

| Call | Purpose |
|---|---|
| `GET /catalog.json` | `catalog.schema.json` |
| `POST /records` `{artist, title}` / `{musicbrainz}` | add by name / id |
| `POST /import/discogs` `{username}` | collection import |
| `GET /questions` | open questions |
| `POST /questions/{id}/answer` | `{answer, record?}` |
| `POST /records/{id}/undo` | reverse an auto-commit |

## cli

`vinyl now | announce | label | questions | answer | add | import discogs | undo | restore | calibrate` — each maps
1:1 onto a call above; HA and the LAN page use the same calls.
