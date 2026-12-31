# Testing - contracts first

**Rule: nothing crosses a component boundary unless a contract test covers it.** Every event, API body, shared file
(`catalog.json`, `now`), and config section has a schema, valid **and** invalid fixtures, docs, and tests from both
sides. Run: `sh tools/ci.sh` (or `.venv/bin/pytest -n auto`: in parallel, one worker per core; plain `pytest` runs them one at a time, about 4 minutes). Tests must not share fixed ports, paths or global state, so they can run side by side.

## Layout

| Path | What |
|---|---|
| `contracts/schemas/` | JSON Schema 2020-12: `event`, `now`, `catalog`, `config`, `api` (bodies) |
| `contracts/api/openapi.json` | every operation: component, access (lan/public/admin), bodies, errors |
| `contracts/examples/<kind>/` + `invalid/` | fixtures; `api/<operationId>/request*.json`, `response*.json` |
| `src/needlestack.contracts` | validate (strict/tolerant), `receive_event`, `load_config`, `operations`, `fold_now` |
| `src/needlestack.testkit` | synthetic sides, fingerprinter interface + property contract, scaffold scenarios |
| `src/needlestack.webapi` | components as they get built (event log so far) |
| `tests/contract/` | the contracts and every implementation of them |
| `tests/fakes/` | in-memory implementations, run through the same contract tests as the real ones |
| `tests/golden/` | "this synthetic audio produced these prints", per fingerprint engine |

## <a id="modes"></a>Strict and tolerant

Producers validate **strict** (closed objects and enums). Consumers validate **tolerant**: unknown fields ignored,
`x-open-enum` values accepted, unknown event types skipped (`receive_event` → `None`). `test_modes.py` pins this.

## Synthetic data, no recordings

Tests use **synthetic** sides from `needlestack.testkit.synth`, never recordings (copyright, size, privacy). They are tuned to
the levels a real turntable produces (table in `synth.py`: music level, gaps, quiet intros, surface noise and clicks,
run-out groove, speed error, skids) and `test_synth.py` checks that they stay that way. Each synthetic side comes
with ground truth (where songs, gaps, run-out, and skids are), so replay tests can assert exact expected events.

## Fingerprints: properties, not mechanisms

Nothing outside the identifier knows what a fingerprint is. The identifier talks to an engine through
`needlestack.testkit.fingerprint.Fingerprinter` (`prints(pcm) -> [(t, hash)]`), and every engine adapter must pass the
**property contract** on synthetic audio: deterministic, repeatable across plays, discriminative between songs, quiet
on noise, correctly timed - with thresholds the adapter declares. `tests/golden/prints-<engine>.json` records what
each synthetic spec produced ("this audio produced this fingerprint"), compared by Jaccard ≥ 0.97 to absorb float
noise between CPUs. `ToyFingerprinter` is the reference engine for these property tests and the only one in `ENGINES`. Olaf is
built on the machine (`needlestack.identifier.olaf_build`) and yields raw prints rather than `(t, hash)` pairs, so it is checked where it is built
instead: `tests/test_identifier_live.py` runs `OlafEngine` when `NEEDLESTACK_OLAF_DIR` is set (repeatable prints, the
`-eps2` version) and skips otherwise. Regenerate goldens only on purpose: `tools/regen_golden.py`, and say so in the commit.

## Layers

| Layer | Where | Proves |
|---|---|---|
| Contract | `tests/contract/` | schemas, fixtures, docs and OpenAPI agree; feed semantics; `fold_now`; config defaults; access rules |
| Provider | `<component>` tests | what it emits/serves validates strictly (identifier events, `catalog.json`, `/now == fold_now(feed)`) |
| Consumer | `<component>` tests | it accepts every valid fixture tolerantly, skips unknown types; uses fakes, never a live peer |
| Decision cases | `tests/contract/test_identifier_cases.py` | the [identifier spec](identifier.md)'s rules, as data with no audio (`contracts/examples/identifier_case/`): every case listed in the spec has a fixture and every implementation decides it as written |
| Replay | identifier tests | synthetic side + truth → expected events (quiet intros don't split, run-out doesn't start, skids) |
| Smoke | CI, Compose | all services on one host; a synthetic side produces a valid `/now` and `catalog.json` |

## Scaffold data

`needlestack.testkit.scenario.evening()` is a whole evening as events (plays, an unknown record answered by name, an
auto-commit and its undo, a party with requests, listeners). The feed and `fold_now` tests replay it; components use it
as their first consumer input.

## CI

`tools/ci.sh` is the only entry point. `.github/workflows/test.yml` and `.forgejo/workflows/test.yml` are the same
except the runner label (a test enforces it); each forge runs its own copy (the other is ignored).

## Hygiene

`tests/test_hygiene.py`: no private IP addresses in tracked files, and none of the words listed (outside the repo) in
`~/.config/needlestack/private-words`. Common component names (Home Assistant, Funnel, Fastly, Loki) are fine.

## Conformance (a running install)

`tools/conformance.py targets.toml --config needlestack.toml` checks a *running* install against the same
contracts: documents (`catalog.json`, `/now`) validate, endpoints answer with the expected status, the event feed
speaks SSE, and operations that must be refused (admin, non-public) are refused. `allow_missing` marks fields a
not-yet-migrated producer still lacks. The targets file is site-specific and lives in the site's overlay repo.
