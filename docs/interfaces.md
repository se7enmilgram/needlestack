# Interfaces

Status: **design record, partly built.** The shared event follower (step 2 of the adoption plan) is built
([`follow.py`](../src/needlestack/follow.py), decision 99); the rest is a proposal, not yet a decision. It describes how components could offer and meet contracts that other
components consume, without a plugin framework, a registry service or a message bus.

## Why

Every API operation names one owning component (`x-component` in `contracts/api/openapi.json`) and callers reach it
through `[urls].<component>`. That ties a contract to a *component name* rather than a *role*. It works while each
role has one implementation, and it gets in the way as soon as a second one appears:

- The archive keeper's take index had two producers (first a file written by the system Needlestack replaced, then the fingerprint store). The swap was
  easy only because `archive_index` is a document schema that nobody owns.
- `now` has two producers already: web-api (full, LAN) and public (trimmed, internet).
- Planned notifiers (web push to open pages, SMS to subscribers) would both consume the feed and offer the same
  subscribe/unsubscribe surface, with different addresses and delivery.

The aim is to let a component say "I provide X" and "I consume Y", and to test X once for every provider, while
keeping everything as plain data and configuration.

An interface is an **extension of the contracts**, not a new kind of thing. The contracts already define the shapes
(schemas, operations, event types). An interface groups some of them under a role and a version (`now/1`), says who
may provide them and who consumes them, and has one conformance suite every provider runs.

## Principles

1. **Light.** Interfaces are declarations in `contracts/`, bindings are configuration, compliance is tests.
   No discovery service, no dynamic loading, no bus.
2. **Most operations stay private.** A component's own API (catalog curation, intake, sessions, the archive's
   choices) has one provider by nature and keeps `x-component`. Only boundaries with several providers, several
   consumers or a real chance of being swapped become interfaces.
3. **The feed is the bus.** web-api's event feed is already ordered, durable, replayable (`?since=`) and writable
   (`postEvent`). Fan-out to end users (browsers, phones) is each consuming component's own job.
4. **Strict out, tolerant in** (unchanged): producers are checked strictly, consumers ignore what they don't know.
5. **Versions in the name.** `events/1`; a breaking change is `events/2`, and a provider may offer both for a while.
6. **Every interface has a kind, and the kind sets its delivery rule** (below). Replay belongs to logs only.
7. **Catching up is declared on both sides**: a provider says what it offers, a consumer says what it needs, and
   the two are checked against each other (below).

## Kinds of interface

What a consumer that was down (or just started) needs depends on what the interface carries:

| Kind | Carries | A consumer that missed some | Replay | Conformance checks |
|---|---|---|---|---|
| **log** | things that happened, in order | needs every one it missed, once | yes: from its stored position (`?since=<seq>`) | order, `seq` strictly increasing, resume from a position, `oldest_seq` reported so a gap is detectable |
| **state** | how things are now | needs only the current value | no: fetch it again | the document validates; a change notice (SSE), where offered, is a hint and a reconnect means "fetch again" |
| **stream** | live bytes | rejoins live; what played meanwhile is gone | no | the declared format (codec, rate, channels); reconnecting works |
| **call** | a request to do something | the caller retries if it wants to | no | request and answer validate; each operation says whether a retry is safe |

**The rule for consumers:** if a consumer needs *every* event (it counts, records or notifies), it consumes a **log**
and keeps a position. If it only needs *the latest* (it shows what's playing), it consumes the **state**
interface, or reads the log for the latest picture and doesn't care what it skipped (the output sinks'
`latest_only`). A consumer that rebuilds its state by replaying recent events (the panel, public's RSS list) is a
state consumer that happens to read the log; it keeps no position.

## Catching up: what a provider offers, what a consumer needs

Catching up after downtime has two sides. A consumer can only get what its provider offers, so both are declared,
and they are checked against each other.

**What a provider offers** (declared per interface provider, in `contracts/interfaces.json`):

| Offer | Meaning | Today |
|---|---|---|
| `none` | nothing to catch up on: rejoin live, or ask again | audio streams (the stream component, the capture tap, the relay); component status |
| `snapshot` | the whole current value, every time | `recent.rss` (rendered from the catalog's versioned list) |
| `versioned` | a snapshot with a version, so "has it changed?" is cheap | the catalog (`etag`, `version`, `generated`; `If-None-Match` answers 304); recently played (`getRecentTracks`, `version`); the take index (`version`, prints) |
| `stamped` | a snapshot that says which log position it reflects, so a consumer can take it and follow the log from there with no gap | `now` (`seq`); public's SSE sends `id: <seq>` and the current `now` on every connect |
| `log` | replay from a position, within a stated retention, with gaps detectable | web-api events: `?since=` / `Last-Event-ID`, `oldest_seq` on every page, `retention_days` (14) |

A log provider also states its **retention**. A state provider says whether it is versioned and whether it is
stamped.

**What a consumer needs** (declared on its `Component(consumes=...)`):

| Need | Who | After downtime |
|---|---|---|
| `every` | record-keepers: the catalog (plays, counts, questions), the generic events webhook | every event, however old, once; a gap is an error to report |
| `fresh(N)` | notifiers: HA now playing, request and new-listener pushes, the presence heartbeat, the Discord card, stream titles | each event once, but only while it is still news (N seconds old at most: 600 for now playing, requests, titles and Discord; 120 for listener joins and presence) |
| `latest` | displays: the panel, public (the page, RSS), the MQTT entities, the shelf light, the console | the current picture only |

Roughly, infrastructure needs `every`, things that tell a person something need `fresh(N)`, and things that show
something need `latest`. A notifier still needs a stored position: without one, a restart of a few seconds loses the
push for the record that just started. Its age limit stops a restart after an hour from flooding a phone.

**The shared follower enforces the need**: a stored position for `every` and `fresh(N)`, the age limit for
`fresh(N)` (built: decision 99; the sinks no longer check it themselves), and for `latest` a
stamped snapshot followed by the log from its position (no stored position).

**Matching** (the Components page and `tools/conformance.py`) flags:

- an `every` consumer on a log whose retention is shorter than that consumer can be down for;
- a `latest` consumer replaying a log when its provider offers a stamped snapshot;
- a consumer polling for changes on a state provider that isn't versioned;
- gaps reported differently by different consumers: one gap report for every consumer, with the same wording.

**What this found in the code** (2026-12-30; the first three are fixed):

- ~~**The panel** guessed how far back to replay (the last 300 events).~~ It now takes `now`, which carries where the
  play is (`play_at`, `track`, `silent_since`; web-api only, public drops them), and follows the feed from its `seq`.
- ~~**Public** replayed from position 0 on start to rebuild its recent-tracks list.~~ Recently played now lives in the
  catalog (`getRecentTracks`, built from the events it keeps as they arrive, versioned); public takes `now` and the
  live feed from its `seq`, and renders `/recent.rss` from the catalog's list (accuracy across history isn't a goal).
- ~~**The take index** wasn't versioned.~~ It carries `version` (a hash of its takes); prints sends it as the ETag and
  answers `If-None-Match` with 304, and the keeper's gate asks with the version it has.
- ~~**Gap reports differed.**~~ One shared follower (`needlestack.follow`) now serves the catalog, outputs, ha and
  mqtt: the position stays the consumer's (catalog `feed_seq` in its database, outputs `cursor.json`), each sink
  declares its need (`fresh_s`, `latest_only` / `need`), the age limit is applied once in `Sink.offer`, and a gap is
  logged one way, counted with the position (`missed`, `last_gap`), shown on status, and yellow for a day where a
  consumer needs every event (the catalog, event webhooks). It is a library, not a component: each consumer runs
  its own, and its health is the consumer's status.

## Inventory: three kinds of boundary

### Component-private APIs (keep as they are)

| Component | Operations | Why private |
|---|---|---|
| catalog | 25 (records, review, covers, lengths, lookups, questions, candidates) | one catalog per install |
| intake | 11 | one intake per install |
| sessions | 11 (incl. share links) | one owner of the sessions folder |
| archive | 8 (takes, unfiled, pins) | one owner of the archive's files |
| prints (lifecycle) | `openPlay` … `rejectPlay`, `splitPlay`, `logIdentifications` | one writer of the store |
| web-api (party) | requests, votes, party | one party at a time |
| identifier | `getState`, `announce` | per turntable |

### Shared interfaces (candidates)

| Interface | Kind | Operations / documents | Providers today | Consumers today |
|---|---|---|---|---|
| `component/1` | state + call | `getComponentStatus` (state), `runComponentAction` (call) | every component (`x-component: any`) | console Components page, CLI |
| `events/1` | log | `getEvents` (JSON + SSE, `?since=`), `postEvent`; `event` schema | web-api; `tests/fakes/feed.py` | with a position: catalog, outputs, ha, mqtt. From `now`'s `seq` (no replay): panel, public. Writing: identifier, prints. Reading during a session: sessions |
| `now/1` | state | `getNow` / `getPublicNow`; `now` schema | web-api (LAN), public (trimmed) | console, panel, the page, mqtt |
| `catalog/1` (read) | state | `getCatalog`, `getRecord`, `getCover`; `catalog` schema | catalog component; a static `catalog.json` (Pages) | identifier, prints, panel, web-api, intake, archive keeper/export |
| `take-index/1` | state (versioned) | `getArchiveIndex`; `archive_index` schema | prints store (versioned); a file of the same shape | archive keeper |
| `audio/1` | stream | a PCM/MP3 stream: capture's `/encoded.mp3`, the stream component's `/stream.mp3`, `getCaptureAudio`, `getStream` (relay) | capture, stream, public relay | identifier, sessions, outputs |
| `recent/1` | state | `getRecentTracks` (JSON, versioned; catalog), `getRecent` (RSS with the extension namespace; public) | catalog; public renders it | public, feed readers, conformance |

`audio/1` is the loosest: it describes a byte stream and its format, not JSON.

### In-process hooks (Python protocols)

| Hook | Shape | Where |
|---|---|---|
| recognizer | `name`, `clip_s`, `offsets`, `identify(pcm, rate)` | `identifier/recognizers.py` |
| output sink | `Sink(types)`: `wants(event)`, `offer(event)`, `latest_only` | `outputs/follow.py` |
| catalog source | `make_sources(cfg, http)`: MusicBrainz, Discogs, links | `catalog/resolve.py` |
| panel source | `FeedSource`, `DemoSource` | `panel/feed.py`, `panel/demo.py` |
| purger | `purge(keys)` (`FastlyPurger`) | `public/site.py` |

These are interfaces too, one process deep. They get the same treatment: a documented protocol, a fake in
`testkit`, and one test suite every implementation runs.

## Mechanics

1. **`contracts/interfaces.json`**: one entry per interface: name, version, **kind** (log, state, stream, call),
   the operations (by operationId), the document schemas, the event types it carries, and a description; and per
   provider, what it **offers** for catching up (none, snapshot, versioned, stamped, or log with a retention).
2. **`x-interface`** on an operation that belongs to an interface; `x-component` stays for private operations. An
   interface operation can be served by any component that declares the interface.
3. **Declarations**: each component's `Component(...)` gets `provides=[...]` and `consumes=[...]` (each consumed
   interface with its **need**: `every`, `fresh(N)` or `latest`), reported on `/component/status`. The Components
   page shows the wiring and flags a consumer whose interface has no provider, or whose need its provider can't meet.
4. **Binding**: a consumer resolves an interface to a base URL from `[interfaces] <name> = "<url>"`, falling back to
   today's `[urls].<component>` for its default provider. Existing installs don't change.
5. **Conformance per interface**: `tests/contract/interfaces/` holds one suite per interface, parametrized over every
   provider in the tree (and the fakes), starting from the checks its kind requires (table above).
   `tools/conformance.py` gains `kind = "interface"` to check a live provider.

## `events/1`: what it adds

- **Consumer positions, as part of the contract.** They exist already, twice: the catalog keeps its last `seq` with
  its data (`feed_seq`) and logs a gap when web-api has purged events it never saw; outputs, ha and mqtt share one
  follower (`outputs/follow.py`) that keeps its position in `<data>/cursor.json`. `events/1` makes this the
  interface's rule instead of two implementations: a consumer that needs every event stores its position, resumes
  from it (delivery at least once across restarts, `seq` the idempotency key: no duplicate text message after a
  restart), and reports a gap (`oldest_seq` past its position + 1) the same way. One shared follower in the core
  library, used by every such consumer, and one conformance suite for it.
- **Retention is part of it.** web-api keeps events 14 days by default; a consumer down longer than that has a gap,
  and says so (the catalog's count of missed events is the model).
- **Derived events.** A component may post its own event types (namespaced, e.g. `notify.*`) with `postEvent`;
  consumers filter by type. Nothing else is needed for components to talk through the feed.

## Worked example: notifiers

Two planned components, web notifications to open pages and SMS to subscribers, both about "on air" moments.

- Both **consume** `events/1` (log, with a position: a missed "on air" must still be sent once) and `now/1`
  (state), and **provide** `component/1`.
- Each **owns its fan-out**: the web notifier keeps its connected or subscribed browsers and pushes over SSE or
  WebSocket (or Web Push); the SMS notifier keeps its subscribers and sends through its provider's own mechanisms
  (messaging service, opt-out handling, delivery callbacks). Retries live in each one's own outbox.
- **One rule for "on air"**, documented with the event types (`docs/events.md`) so both announce the same moments.
  If their rules start to drift, the rule can become a derived event (`notify.on_air`) posted once.
- **Optional `subscriptions/1`**: subscribe to topics, confirm, unsubscribe, list topics; an admin count and a test
  send. Each notifier meets it with its own address type (push subscription, phone number) and confirmation step,
  so the page can offer one consistent flow.
- **Exposure**: subscribing is an internet-facing write, so it goes through the public component (decision 77),
  which forwards `/api/notify/*` to the notifier the way it forwards requests and votes.
- **Privacy**: addresses (phone numbers, push endpoints) stay inside the notifier: never on the feed, in `now`, or
  in a repository; unsubscribing deletes them.

## Adoption plan (incremental)

The order the proposal would be adopted in. Step 2 is built (decision 99); the others are not.

1. `component/1` (formalise what `any` already is) and `take-index/1` (two providers exist).
2. **Built** (decision 99). `events/1`: the two existing position-keeping followers (catalog, outputs/ha/mqtt) become one shared
   follower with the same resume and gap rules; then new log consumers (the notifiers) use it.
3. `now/1` and `catalog/1` (static catalog.json as the second provider).
4. The in-process hooks: protocols + testkit fakes + shared suites.
5. New components (the notifiers) are written against interfaces from the start.

## Not doing

- A message bus (Redis, NATS, MQTT as the core): the feed covers ordering, replay and fan-in at this scale;
  MQTT stays an output.
- A registry or discovery service: configuration says where things are.
- Dynamic plugin loading: in-process hooks are chosen in configuration from what is installed.
