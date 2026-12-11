# Testing — contracts first

**Rule: nothing crosses a component boundary unless a contract test covers it.** Every event, API body, file
another component reads (`catalog.json`, `config.json`) and config section has a schema in `contracts/schemas`, at
least one valid and one *invalid* fixture, and is exercised from both sides.

## Layers

| Layer | Where | What it proves |
|---|---|---|
| **Contract** | `tests/contract/` | schemas are well-formed; fixtures validate (and invalid ones don't); every event type has a schema branch, a fixture and docs; `fold_now` semantics; the feed contract (seq, since, catch-up == live) |
| **Provider** | `<component>/tests/` | what the component *emits/serves* validates against the schema (`vinyl_contracts.validate`) — e.g. identifier's events, catalog's `catalog.json`, web-api's `/now == fold_now(feed)` |
| **Consumer** | `<component>/tests/` | the component *accepts* every valid fixture (`vinyl_contracts.examples(kind)`) and ignores unknown event types; runs against fakes (`tests/fakes`), never a live peer |
| **Replay** | `identifier/tests/replay/` | recorded audio → expected plays/tracks/events (quiet intros, run-out noise, skids, letterless sides) |
| **Smoke** | CI, Compose | all services up on one host; one replayed side produces a valid `/now` and `catalog.json` |

## Mechanics

- `vinyl_contracts` (this repo, `contracts/python`) is the only shared code: validate, fixtures, reference reducers.
  Components depend on it, not on each other.
- Fakes in `tests/fakes` implement a contract in memory (e.g. `FakeFeed`); the same contract test module is
  parametrised over the fake and the real implementation, so the fake can't drift.
- Changing a contract = schema + fixture(s) + docs in one commit; `pytest` fails otherwise.
- Run: `python -m venv .venv && .venv/bin/pip install -e '.[test]' && .venv/bin/pytest`
