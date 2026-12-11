# Events (v1)

Machine-readable contract: [`contracts/schemas/event.schema.json`](../contracts/schemas/event.schema.json); fixtures in
`contracts/examples/event/`. **The schema wins** if this page disagrees; `tests/contract` fails if a type is undocumented.

## Envelope

```json
{"v": 1, "seq": 104, "ts": "2026-12-10T20:01:15Z", "type": "track.identified", "source": "identifier", "data": {}}
```

- `seq` is assigned by **web-api** when it accepts the event (strictly increasing; consumers resume with `?since=`).
- `data` is closed (`additionalProperties: false`): new fields mean a schema change + fixture, not an ad-hoc key.
- Compatibility: adding an **optional** field or a **new type** is a minor change (consumers must ignore unknown
  types). Removing/renaming/retyping anything bumps `v`.

## Types

| Type | From | Meaning |
|---|---|---|
| `play.started` | identifier | A side began. `announced` present if someone said what it is. |
| `track.started` | identifier | A new track within the play (after a gap). Title unknown yet. |
| `track.identified` | identifier | The current track has a name. `method`: local / announced / manual / recognizer. |
| `play.ended` | identifier | The side ended. `quality` clean/partial/suspect; `status` how it was stored. |
| `play.labelled` | identifier | A stored play now belongs to a record side (immediately, or later by attribution). |
| `question.asked` | catalog | Needs a human: what was this / is this the right record / which release. |
| `question.answered` | catalog, cli | Answer received (record, guest, skip, undo). |
| `record.added` | catalog | Record entered the catalog by hand / import. |
| `record.committed` | catalog | Record auto-committed by rule; `evidence` explains why. Comes with an Undo path. |
| `record.undone` | catalog, cli | An auto-commit was reversed; its plays get re-attributed. |
| `catalog.updated` | catalog | `catalog.json` changed (new `version`). |
| `listeners.changed` | web-api | Stream listener count changed. |
