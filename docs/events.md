# Events (v1)

Contract: [`contracts/schemas/event.schema.json`](../contracts/schemas/event.schema.json); fixtures in
`contracts/examples/event/`. **The schema wins** if this page disagrees; `tests/contract` fails if a type is undocumented.

## Envelope

```json
{"v": 1, "seq": 104, "ts": "2026-12-10T20:01:15Z", "type": "track.identified", "source": "identifier", "data": {}}
```

- `seq` is assigned by **web-api** when it accepts the event (`POST /events`): strictly increasing, never reused, even
  after retention purges or restoring an older backup of web-api (the highest seq is also kept in
  `events.sqlite3.highwater` beside the database). Consumers resume with `GET /events?since=<seq>`; if
  `since < oldest_seq - 1` they missed events and refetch `GET /now`.
- Every events page carries `log`, the event log's id (made with web-api's database; the SSE response has it as
  `X-Event-Log`). A new id is a different log: the shared follower (`needlestack.follow`) keeps the id with its
  position and, when it changes, reads the new log from its start. A position past `last_seq` under the same id
  moves back to `last_seq`. After either, seqs come again that a consumer has seen on other events: `seq` is an
  idempotency key only within one log and one run of it, so the catalog knows an event by what it says (ts, type,
  source, data) and outputs forget the seqs they had finished. (If the restored copy has already handed out seqs
  past the follower's position before it looks, those events can't be told from ones it read: keep the
  high-water file.)
- `source` is a component (`identifier`, `catalog`, `web-api`, `cli`) or an overlay name (e.g. `ha`).
- Producers send **strict** events (closed objects). Consumers read **tolerantly** (`needlestack.contracts.receive_event`):
  unknown fields ignored, unknown types skipped, `x-open-enum` values accepted.
- Compatibility: a new optional field, a new type, or a new value in an `x-open-enum` is a minor change.
  Removing/renaming/retyping anything, or adding a required field, bumps `v`.
- Producers that can't reach web-api queue events locally (identifier: `outbox_max`) and send them in order later.

## Types

| Type | From | Meaning |
|---|---|---|
| `stream.changed` | identifier | Music is / isn't reaching the stream (`live`). |
| `play.started` | identifier | A side began. `announced` present if someone said what it is. |
| `track.started` | identifier | A new track within the play (after a gap). Title unknown yet. |
| `track.identified` | identifier | The current track has a name. `method` local / announced / manual / recognizer, with `evidence`; `guess` = nothing matched after every recognizer try and this is the known record's next track (show it as *probably*; it is never stored as a mark). |
| `play.ended` | identifier | The side ended. `quality` clean/partial/suspect; `status` how it was stored. |
| `groove.locked` | identifier | The same audio has repeated once per revolution for ~17 s (`t` on the play's clock, `score` 0..1): the needle is stuck. The play goes on. |
| `groove.cleared` | identifier | Playing on after a locked groove. |
| `play.labelled` | prints | A stored play now belongs to a record side (immediately, or later by attribution). |
| `play.rejected` | prints | A play was set aside (kept until `retained_until`, can be restored). |
| `play.restored` | prints, cli | A rejected play is back. |
| `question.asked` | catalog | Needs a human: what was this / is this the right record / which release. |
| `question.answered` | catalog, cli | Answer received (record, guest, skip, undo). A guest answer carries `record` when the guest's record was named (the play is labelled with it). |
| `record.added` | catalog | Record entered the catalog by hand / import / an answer. |
| `record.committed` | catalog | Record auto-committed by rule; `evidence` explains why. Comes with an Undo path. |
| `record.undone` | catalog, cli | An auto-commit was reversed. |
| `record.detached` | prints | Plays of a record that left the catalog returned to unattributed. |
| `record.removed` | catalog | Record removed from the catalog by hand; the identifier detaches its plays (kept, re-attributable). |
| `catalog.updated` | catalog | `catalog.json` changed (new `etag`). |
| `listeners.changed` | public | Listener count, and coarse places if presence is on. |
| `listener.joined` | public | Someone new is listening (decision 84): outside listeners present `join_s`, batched, one per network per `quiet_s`; coarse places and the count, never an address. |
| `party.changed` | web-api | Requests open/closed, automatic or held by hand. |
| `request.added` | web-api | Someone requested a record. |
| `request.voted` | web-api | A request's vote count changed. |
| `request.on_deck` | web-api | The host is putting a request on: out of the queue, on deck (`/now` `on_deck`) until its record is recognised or it lapses. |
| `request.closed` | web-api, cli | Request played, dropped, expired, or the party ended. |
