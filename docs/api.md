# Component APIs (v1 draft)

Contract: [`contracts/api/openapi.json`](../contracts/api/openapi.json) (OpenAPI 3.1; bodies in
`contracts/schemas/api.schema.json` and the document schemas). Fixtures: `contracts/examples/api/<operationId>/`.
`tests/contract/test_api.py` fails if an operation is undocumented here, lacks fixtures, or breaks the access rules.

## Access

- **lan** - open on the LAN, never exposed.
- **public** - open, and *may* be exposed. Only the **public** component has public operations (decision 77): it is the
  one thing an exposure adapter or a CDN points at, and every other component stays on the LAN. The public component
  answers only the operations in `exposure.public_operations` (default: all of its own; any other is a 404). Requests
  and votes are rate-limited per network by web-api; presence beacons, visits and streams are capped per network
  ([public.md](public.md#what-it-enforces)); the rest is not rate-limited. CORS from `exposure.cors_origins`.
  Exception, until it moves behind the public component: the sessions component's share links (token-gated).
- **admin** - `Authorization: Bearer $NEEDLESTACK_ADMIN_TOKEN`; can never be listed in `public_operations` (load-time error).

### The LAN trust model

Needlestack trusts the LAN the way a home network is usually trusted, and says exactly how far:

- **Behind the admin token**: every write that changes the collection, the party or a component (posting events,
  labelling, filing, deleting, settings, component actions, backups) and every private read (recordings, session
  files, the capture tap). One token for all of them ([credentials.md](credentials.md#the-admin-tokens-reach)).
- **Open on the LAN, no token**: reads (`/now`, the event feed, the catalog, status pages), because the page, the
  panel, Home Assistant and the console read them and none of it is secret beyond the LAN; and three writes whose
  worst case is noise: `addRequest` and `voteRequest` (party mode only, rate-limited per network, once per listener,
  the same rules as from the internet) and `queryPrints` (a lookup that changes nothing). Anyone on the LAN can do
  these; put a component's port behind a firewall if the LAN isn't yours.
- **Never from another website**: a page on some other site can make your browser send a POST to a LAN address
  (DNS rebinding makes it look same-site too). Every LAN component refuses a POST / PUT / PATCH / DELETE whose
  `Origin` isn't its own (`http://<address>:<its port>` or `localhost`; a name never counts, since rebinding uses
  one) with 403, and a body a page can send cross-site without asking first (form, multipart, `text/plain`, no
  `Content-Type`) with 415 (`httpio.cross_site`). Components, the CLI and the console call each other server-side,
  with no `Origin` and `application/json` (a photo upload: its image type), so they aren't affected. The public
  component answers browsers by its own rules (CORS, `exposure.cors_origins`); the console by its session, CSRF
  token and same-origin check.
- **Never read by another website either**: DNS rebinding points a page's own name at a LAN address, and the
  browser then lets that page read the answers, whatever the `Origin` check does for writes. The browser still
  sends `Host: <that name>`, so every LAN component answers only a `Host` no outsider can point at it: an address,
  `localhost`, a single-label name (Compose service names such as `catalog` or `web-api`, a host's short name), a
  name under `.local`, `.lan`, `.internal`, `.home.arpa` or `.localhost`, a host `[urls]` or `[console] components`
  names, or one listed in `[http] allowed_hosts` (a MagicDNS name, your own domain). Anything else is a 403
  (`httpio.host_ok`). The console checks the same names (and, behind a trusted proxy, `X-Forwarded-Host` too),
  answering a refused one with a page that names the key to add it to. Only the public component (reached by its
  public name) doesn't check it.
- **Streams**: `HEAD` on any stream (`/live.mp3`, `/api/events`, `/events`, `/stream.mp3`, `/encoded.mp3`) answers
  the headers only and never takes a reader's place.

Errors are `{"error": "...", "details": [...]}` with the status codes listed per operation. No path prefix:
versions live in the bodies (`v`).

## The zero-setup path

`labelPlay`, `announce` and `answerQuestion` accept **artist + title** instead of a `record_id`. With an empty
catalog and no recognizers that is enough: the catalog adds the record by name (MusicBrainz lookup when online,
otherwise a `local:` record whose tracks come from the play's gaps), the play is labelled, and the next play of that
side is identified locally.

## every component

Components that keep data (prints, catalog, web-api, intake) also offer the `backup` action: one snapshot now ([backups.md](backups.md), decision 86).

Decision 60. Each component serves these at its own URL (`x-component: any`).

| operationId | call | access | purpose |
|---|---|---|---|
| `getComponentStatus` | `GET /component/status` | lan | Version, uptime, `active` (green / yellow / red with a reason), details, and the actions it accepts |
| `runComponentAction` | `POST /component/actions/{action}` | admin | Run one of its actions; `restart` answers 202 and exits, and Docker / systemd start it again |

One exception to "admin": public's actions take the public token (`NEEDLESTACK_PUBLIC_TOKEN`), since the
internet-facing process never holds the admin token; its callers send that one ([public.md](public.md#trust-between-public-and-web-api)).

**Heartbeat** is measured by whoever asks: an answer within a few seconds that matches the contract. A component
that is down can't report anything, so heartbeat is never in the body. **Active** is what the component says:

- **green** - doing what it was told to do, including *off* when it was told to be off
- **yellow** - working, but idle or only partly doing its job
- **red** - told to do something it can't: it needs you

The reason line always says which (two greens read differently: "off" and "3 listeners").

## web-api

| operationId | call | access | purpose |
|---|---|---|---|
| `getNow` | `GET /now` | lan | Live state (fold of the event feed) |
| `getEvents` | `GET /events` | lan | Event feed: JSON page after ?since=N, or SSE when Accept: text/event-stream (id = seq; Last-Event-ID resumes) |
| `postEvent` | `POST /events` | admin | Publish an event (components, CLI, overlays) |
| `addRequest` | `POST /requests` | lan | Request a record (party mode only); the internet reaches it through `postPublicRequest` |
| `voteRequest` | `POST /requests/{id}/vote` | lan | +1 a request (once per listener); the internet reaches it through `postPublicVote` |
| `dropRequest` | `DELETE /requests/{id}` | admin | Drop a request |
| `hostRequest` | `POST /party/requests` | admin | Add a catalog record to the queue as the host (party mode only): a fresh request with one vote, e.g. to re-add one that closed |
| `setParty` | `POST /party` | admin | Hold requests open / closed / automatic; `prep` = prep mode (plays don't fill requests; on deck still does) |
| `fillRequest` | `POST /requests/{id}/fill` | admin | Fill a request: `turntable` (you're putting it on) or `archive` (your archived recording; only on this explicit request) |
| `getHealth` | `GET /health` | lan | Liveness + feed position |

Requests and the party (decision 76; rules in `webapi/party.py`): a party is on while a record plays and
`party_idle_minutes` after the music stops, or while held open by hand; `closed` refuses requests even while music
plays. Requests are **catalog picks only** (`record_id`; a guest's record can't be requested): requesting an open
one is a vote. One vote per listener: the page sends a random per-browser token in the `X-Listener` header (never in
the body); without one, one vote per network. Limits per network: 60 actions / 10 min, 6 new requests / 10 min,
10 votes on one request; 25 open requests. `fillRequest` `turntable` puts the request **on deck**
(`request.on_deck`; `/now` `on_deck`) and calls the identifier's `announce`; its record recognised closes it
`played`, otherwise it lapses after `on_deck_minutes` back into the queue with its votes. A recognised record closes
its open request `played`, except in prep mode. `fillRequest` `archive` answers 409 while archive playback is on hold.
web-api is LAN only (decision 77): no CORS, no stream, no presence. The public component forwards requests and votes
with the listener's address, believed because it carries `NEEDLESTACK_PUBLIC_TOKEN` (or comes from `trusted_proxies`);
with that token `postEvent` accepts `listeners.changed` and `listener.joined` and nothing else (403).

## public

The only internet-facing component ([public.md](public.md)). It follows web-api's feed and holds no state but listeners.

| operationId | call | access | purpose |
|---|---|---|---|
| `getSite` | `GET /` | public | The site bundle (`[public] site_dir`) with `Surrogate-Key` / `Surrogate-Control` / `ETag`; 404 when the page is published elsewhere |
| `getPublicNow` | `GET /api/now` | public | `GET /now`'s public fields only (an allowlist in `public_now`; `play_id`, `play_at`, `track`, `silent_since`, `prep` stay private) |
| `getPublicEvents` | `GET /api/events` | public | SSE: `now` (that document) on connect and on every change, `ping` every 15 s. Never the event log. At most 500 followers, 20 from one network (503) |
| `postPublicRequest` | `POST /api/requests` | public | Request a record: forwarded to `addRequest` |
| `postPublicVote` | `POST /api/requests/{id}/vote` | public | +1 a request: forwarded to `voteRequest` |
| `postPresence` | `POST /api/presence` | public | Listener heartbeat `{sid, ev, t}` (only when `[public] presence` is on) |
| `postVisit` | `POST /api/visit` | public | A page visit `{v, p, r}`: one private log line (only when `[public] visits` is on; decision 84) |
| `getHls` | `GET /hls/{name}` | public | The hls component's playlist (`*.m3u8`) and segments (`*.ts`) from `[public] hls_dir`: any origin, CDN cache headers, Range ([hls.md](hls.md), decision 85) |
| `getPublicPlays` | `GET /api/plays.json` | public | Per-record play statistics for the page: the catalog's `getPlays`, kept here and re-read with `If-None-Match` after a play changes and every `recent_s`; ETag (304), cached a minute; 503 before the first read |
| `getStream` | `GET /live.mp3` | public | Stream relay (`urls.stream`): at most `max_streams` upstream connections, probes included, 8 per network; 503 beyond |
| `getRecent` | `GET /recent.rss` | public | Recently identified tracks as RSS 2.0 (contract: `needlestack.contracts.rss`); links to `base_url` |

The relay counts each listener once with the page player's presence heartbeats (`?sid=` on `/live.mp3` = the
heartbeat's `sid`) and the stream component's LAN readers, and publishes `listeners.changed` to web-api (coarse places from
`geoip_db` at `presence_level`; LAN and tailnet = "home"). Addresses only reach the private `listen_log`. Component
status answers on its own `--status-listen` port, never on the public one.

## identifier

What these operations decide (segmentation, naming, which record and side, play quality) is specified in
[identifier.md](identifier.md).

| operationId | call | access | purpose |
|---|---|---|---|
| `getState` | `GET /state` | lan | Levels, current play, outbox depth (diagnostics) |
| `announce` | `POST /announce` | admin | 'I'm putting this on' - labels the current or next play |

## prints

The fingerprint store (decision 65): plays and their prints, labelling, retention, lookups. Specified in
[prints.md](prints.md).

| operationId | call | access | purpose |
|---|---|---|---|
| `openPlay` | `POST /plays` | admin | Start storing a play (idempotent by key) |
| `addPrints` | `POST /plays/{id}/prints` | admin | Add a batch of a building play's prints (idempotent by seq) |
| `closePlay` | `POST /plays/{id}/close` | admin | Close a play: its marks, and its record if known; judged and filed |
| `queryPrints` | `POST /query` | lan | Which labelled play (and where) a clip's prints come from |
| `listPlays` | `GET /plays` | lan | Stored plays, filterable by status; `?record_id=`: every play of one record, each with `prints`, and for a set-aside one its `note` and `retained_until` (restorePlay works until then) |
| `labelPlay` | `POST /plays/{id}/label` | admin | Say what a play was (record id, or artist+title) |
| `rejectPlay` | `POST /plays/{id}/reject` | admin | Set a play aside by hand `{reason?}` (a skip, a dirty record): its prints stop counting and are kept `retain_days`; 409 while it is playing or when already set aside |
| `restorePlay` | `POST /plays/{id}/restore` | admin | Un-reject a retained play |
| `detachRecord` | `POST /plays/detach` | admin | A record left the catalog: its plays go back to unattributed |
| `splitPlay` | `POST /plays/{id}/split` | admin | Split a building play where another record started: the part before is a play of its own (idempotent by play and `at_s`) |
| `joinPlays` | `POST /plays/{id}/join` | admin | Make later plays part of this one (one side taken for several plays), then file it (decision 82) |
| `listSides` | `GET /sides` | lan | Which sides of a record the library can recognise |
| `getArchiveIndex` | `GET /archive-index` | lan | The archive keeper's take index (`archive_index` contract), straight from the store (decision 81): per play its archive status (`labelled` / `provisional` when its side is known, `set_aside` when a person set it aside, `pending` / `suspect`, `unknown` for a long play nothing named, `rejected` for noise, `recording`), record, side and quality. Versioned: `version` is the ETag, and `If-None-Match` with it answers 304 |
| `logIdentifications` | `POST /log` | admin | Record identification attempts (local and recognizer) for tuning |

## catalog

| operationId | call | access | purpose |
|---|---|---|---|
| `getCatalog` | `GET /catalog.json` | lan | The catalog |
| `getRecentTracks` | `GET /recent-tracks` | lan | Recently identified tracks, newest first, built from the events the catalog keeps as they arrive (no replay of the log). `version` is the ETag: send it as `If-None-Match` and an unchanged list is a 304. Public renders its `/recent.rss` from this |
| `addRecord` | `POST /records` | admin | Add a record: MusicBrainz/Discogs link, MusicBrainz id, Discogs release id, artist + title, or typed by hand (`manual_record`: artist, title, kind, year, `sides` each a `tracks` list or one-per-line `text`; made as typed, `local:N`, never looked up). With `[catalog] lookups = []` only by hand (anything else is 409) |
| `importMusicbrainz` | `POST /import/musicbrainz` | admin | Import a public MusicBrainz collection |
| `importDiscogs` | `POST /import/discogs` | admin | Import a public Discogs collection |
| `listQuestions` | `GET /questions` | lan | Open questions |
| `answerQuestion` | `POST /questions/{id}/answer` | admin | Answer a question |
| `undoRecord` | `POST /records/{id}/undo` | admin | Reverse an automatic commit |
| `getPlays` | `GET /plays.json` | lan | Per-record play statistics (kept out of catalog.json). ETag (a hash of its records): `If-None-Match` answers 304 |
| `getRecord` | `GET /records/{id}` | lan | One record with its track list |
| `updateRecord` | `PATCH /records/{id}` | admin | Change shelf, format, speed, guest flag, names, year, the pressing you own (409 with lookups off), or `tracks`: sides typed as for addRecord, each replacing that side's tracks (titles and lengths; other sides stay) |
| `deleteRecord` | `DELETE /records/{id}` | admin | Remove a record (its plays are detached, kept, re-attributable) |
| `listCandidates` | `GET /candidates` | lan | Records a recognizer heard that aren't in the catalog (recognizers only) |
| `confirmCandidate` | `POST /candidates/{id}/confirm` | admin | It's ours: add it |
| `rejectCandidate` | `POST /candidates/{id}/reject` | admin | Not ours / wrong id |
| `listReview` | `GET /review` | lan | Everything to decide (plays to name, sides to pick, automatic adds to confirm, heard records that may be yours), each with ranked record candidates and the reasons (replaces listQuestions + listCandidates) |
| `answerReview` | `POST /review/{id}/answer` | admin | Pick a record (a not-yet-owned candidate is added), guest (optionally with the guest's record, to label the play: see [Answer flow](#feed)), skip, undo, or not_mine |
| `listCoverOptions` | `GET /records/{id}/covers` | admin | Artwork to choose from: current, Cover Art Archive (pressing + album), Discogs images (fetched only when asked) |
| `setCover` | `POST /records/{id}/cover` | admin | Use one listed option as the cover (only listed options are ever fetched) |
| `searchSources` | `GET /sources/search` | admin | `?artist=&title=` (blank title = an album named after the artist): records you own by that artist, then MusicBrainz release groups and Discogs masters, to pick one yourself (titles containing every word asked for count too; artist `Various Artists` for a compilation). Answering a review item with `record: {ref}` (a pick, or a pasted MusicBrainz / Discogs link) adds that record first |
| `listLengthOptions` | `GET /records/{id}/lengths` | admin | Track lengths to choose from: your plays (plays that were one song start to end; approximate) and each MusicBrainz pressing / the Discogs release, matched to your tracks by title |
| `setLengths` | `POST /records/{id}/lengths` | admin | Use one listed option: `fill` (tracks with no length) or `replace` (every track it has) |
| `lookupRecord` | `POST /lookups` | admin | Look a record up (decision 73) from a review item's songs (and the other side's, when the record was turned over) and the play's length, and/or what's printed on a label or sleeve (artist, title, label, catalog number, kind). 202 at once; it runs in the background. Every record the searches find is scored like a Review candidate, with reasons; `best` is set when one is clearly ahead. A review item's lookup is shown on its card (`listReview` `lookup`). 409 with `[catalog] lookups = []` |
| `listLookups` | `GET /lookups` | lan | Running lookups and this week's finished ones; a review item's goes when the item is answered |
| `proposeRecord` | `POST /proposals` | admin | File a record you own as read from a photo (intake): found at a source, or made from what's printed; added to your records at once (decision 97). Your photo becomes a cover option (and the cover when the source has none). `ref` = what you picked from its lookup (a source ref or link, a catalog id) or `printed` (make it from the labels, and for an LP its title and `tracks`, each side typed as for addRecord); `review` = the Review item the photo was taken for, answered with the record (status `confirmed`) |
| `getCover` | `GET /covers/{file}` | lan | Cover art served by the catalog |

<a id="feed"></a>
## Answer flow

`needlestack review q-1 https://musicbrainz.org/release-group/…` → **catalog** resolves the answer to a record (adds it
from the link, or from artist + title, if it's new: `record.added`), emits `question.answered`, then calls the
fingerprint store's (**prints**) `labelPlay` → the store emits `play.labelled`. Home Assistant (or any overlay) answers
through the same operation.

A *guest* answer (`{"answer": "guest"}`) says the record was a guest's: real, just not yours.
- With a `record` (the same shapes as a record answer: `record_id`, `ref` / link, or `artist` + `title`, and `side`),
  that record is found or added as a guest's record (`visitor`) and the play is labelled with it, exactly as a record
  answer does. The recording reaches the archive and the Plex export correctly named; the record stays out of your
  collection (your page hides it unless a visitor asks to include guests' records, and it can't be requested).
- A record that is already yours (in the catalog and not a guest's) is refused with 409: naming it as a guest's would
  silently take it out of your collection. Answer `record` to label the play with yours.
- Without a `record`, nothing is labelled: the play stays unlabelled and its recording never reaches the export.
- On a `confirm_record` question ("Added X automatically"), guest without a record (or naming X) marks X as a guest's
  record; naming another record undoes the commit and labels the play with the guest's record. A `which_side`
  question's guest answer takes no record.

## Feed semantics

`GET /events?since=N&limit=L` returns `{events, last_seq, oldest_seq, log}` with events seq > N, oldest first
(`log`: the log's id, [events.md](events.md)).
With `Accept: text/event-stream` the same events stream as SSE (`id:` = seq, `Last-Event-ID` resumes). Retention is
by age (`web_api.retention_days`, default 14); seq is never reused. Implementations: `needlestack.webapi.eventlog.EventLog`
(SQLite) and `tests/fakes/feed.py`, both run through `tests/contract/test_feed_contract.py`.

## archive

The archive component (decision 74, `python -m needlestack.archive.server`, `[archive]`): what the archive keeper
([archive.md](archive.md)) holds for each record, read from its files, and the few choices made by hand. Changes wait
for no keeper run: while one holds the archive's lock the answer is 409, try again in a minute.

| Operation | Method + path | Access | What |
|---|---|---|---|
| `listTakes` | `GET /takes?record_id=` | lan | A record's takes, side by side: the master (`best`), fills, spares (with `prune_after`), each with its length, music length, level and the songs heard; `waiting` = takes in `incoming/` already labelled with the record |
| `pinTake` | `POST /takes/{take}/pin` | admin | Choose this take as its side's master: written beside the takes (`pin.json`); the keeper ranks it first from its next run (minutes: the keeper's gate notices a pin), and the music library export follows |
| `unpinTake` | `DELETE /takes/{take}/pin` | admin | Let the keeper choose the master again |
| `deleteTake` | `DELETE /takes/{take}` | admin | Move a spare (now instead of after the grace period) or an unfiled take (decision 81) to the archive's trash (decision 98, `trashed`); 409 for the master, a fill, a pinned take, a take still recording or one being saved as a session |
| `listIncoming` | `GET /incoming` | lan | Takes the keeper hasn't filed under a side (decision 81), each with `why`: `overlong` (more music than the side holds), `set_aside` (its play was set aside by hand), `waiting` (record not known or not in the catalog yet), `unidentified` (nothing named it); `only_copy` = no session holds a copy. Takes still recording are left out |
| `getTakeAudio` | `GET /takes/{take}/audio` | admin | The take's FLAC, filed or not, with byte ranges (`Range`) so a player can seek |
| `saveTakeSession` | `POST /takes/{take}/session` | admin | `{title?}` -> 202: copy an unfiled take to a listening session (lossless `session.flac`, MP3 320k with chapters from the songs heard, cue sheet), then remove it from the archive; `listIncoming` says `saving` meanwhile. 409 while recording, being saved, or filed |
| `unfileTake` | `POST /takes/{take}/unfile` | admin | `{then?: review / session / delete, title?}`: any filed take, the master too, isn't that record (decision 88): its play is set aside in the fingerprint store (502/503 when it refuses or is away: nothing changes), then the take moves back to incoming now with `unfiled` = the side it isn't, its pin gone; then kept for Review, saved as a session, or deleted. 409 while the keeper runs |
| `fileTake` | `POST /takes/{take}/file` | admin | File an unfiled take under the record side it was labelled with, however long it is (a pin the keeper honours on its next run); 409 when it has no side, or its play is set aside (bring the play back first) |

## sessions

Private listening sessions (decision 55): every operation is admin, nothing here is on the event feed, `/now` or the
page, and the audio comes from the capture tap, so a session is never a listener.

| operationId | call | access | purpose |
|---|---|---|---|
| `listSessions` | `GET /sessions` | admin | The session recording now (if any) and the finished ones, newest first |
| `startSession` | `POST /sessions` | admin | Start recording `{title?}`; 409 if one is already recording, 503 if the event feed can't be read |
| `stopSession` | `POST /sessions/current/stop` | admin | Stop it; status `finishing` while chapters and files are built, then `done` (or `failed` with `error`) |
| `getSession` | `GET /sessions/{id}` | admin | One session with its chapters |
| `getSessionAudio` | `GET /sessions/{id}/audio` | admin | The MP3 (320k CBR, ID3 chapters) as a download |
| `getSessionCue` | `GET /sessions/{id}/cue` | admin | The cue sheet (same marks as the chapters) |
| `deleteSession` | `DELETE /sessions/{id}` | admin | Delete a finished session and its files |
| `shareSession` | `POST /sessions/{id}/share` | admin | Make (or return) a share link for a finished session |
| `unshareSession` | `DELETE /sessions/{id}/share` | admin | Revoke its share link (stops working at once) |
| `getSharedSession` | `GET /s/{token}` | public | The shared session's page: player, track list, download; only with a valid token |
| `getSharedAudio` | `GET /s/{token}/audio` | public | The shared MP3, seekable (Range); `?download=1` as an attachment |

## intake

Optional ([intake.md](intake.md), decision 59). Photos of records you own: labels and sleeves found and read in the
background, grouped into records (a single's two labels paired), checked by you, then filed with the catalog.

| operationId | call | access | purpose |
|---|---|---|---|
| `uploadIntakePhoto` | `POST /intake/photos` | admin | A photo as the raw body (JPEG / PNG / WebP, up to `max_photo_mb`); 202, read in the background. `?review=ITEM`: taken for a Review item (everything in it is one record, looked up with the item's songs) |
| `listIntake` | `GET /intake` | lan | Photos being read, records to check (oldest first), this week's filed ones |
| `getIntakeCrop` | `GET /intake/crops/{file}` | lan | A label or sleeve cut from a photo |
| `updateIntake` | `PATCH /intake/{id}` | admin | Say what a record is: artist, title, kind, label, catalog number, shelf, each side's song; `tracks`: each side's track list, typed (an LP's sleeve), `null` clears |
| `fileIntake` | `POST /intake/{id}/file` | admin | File it with the catalog (proposeRecord), with any last changes; `ref` = the record picked from its lookup (or `printed`), `played_side` for a Review item's photo |
| `mergeIntake` | `POST /intake/{id}/merge` | admin | Join another intake record into this one (the other side of the same single) |
| `dismissIntake` | `POST /intake/{id}/dismiss` | admin | Not a record to file |
| `rotateIntakeItem` | `POST /intake/items/{id}/rotate` | admin | Turn a crop clockwise so it reads upright |
| `readIntakeItem` | `POST /intake/items/{id}/read` | admin | Read a crop again (after turning it) |
| `splitIntakeItem` | `POST /intake/items/{id}/split` | admin | Take a side out into a record of its own |
| `retryIntakePhoto` | `POST /intake/photos/{id}/retry` | admin | Find and read a photo again |

## stream

Decision 106, [stream.md](stream.md).

| operationId | call | access | purpose |
|---|---|---|---|
| `getLiveStream` | `GET /stream.mp3` | lan | The MP3 stream: a short burst, then live; a reader that falls behind is dropped. `Icy-MetaData: 1` = the title in the stream every `metaint` bytes |
| `setStreamTitle` | `POST /title` | admin | The title players show (outputs' stream_titles sets it) |
| `listStreamReaders` | `GET /readers` | lan | Who reads the stream now: user agent, from this machine or not, since, bytes. Never an address (public counts LAN listeners from it) |

## capture

| operationId | call | access | purpose |
|---|---|---|---|
| `getEncodedAudio` | `GET /encoded.mp3` | lan | The shared input as MP3 (decision 107, LAME VBR `[capture] quality`): the stream component's upstream; at most `encoded_readers`, a reader that falls behind is dropped. 404 with `[capture] encode = false` |
| `getCaptureAudio` | `GET /capture.pcm` | admin | Raw PCM from the shared input for as long as the client stays connected (one at a time); the sessions service is its client |

## cli

`needlestack add | import | list | show | edit | remove | undo | review | lookup | find | lengths | cover | intake | now | session | takes | take | unfiled | plays | restore | label | join | discard | status | party | request | fill | drop | announce`
- Each is one operation above. Home Assistant and the LAN page call the same operations.
- **Commands:**
  - `add`: link, id, or `ARTIST TITLE`;
  - `import discogs USER` and `import musicbrainz COLLECTION`;
  - `list [--shelf]`, `show ID`, `edit ID --shelf/--pos/--kind/--rpm/--release/--artist/--title/--visitor/--ours`,
    `remove ID`;
  - `undo ID` (reverse an automatic commit), `now`;
  - `review [ITEM [N | LINK | ID | ARTIST TITLE | guest | skip | not-mine | undo] [--side B] [--guest]]`: what needs deciding
    (plays to name, records heard), ranked guesses; answer one. A link is added first, or reused if you already own
    it.
  - `cover ID [OPTION]`: a record's cover choices, or pick one.
  - `intake [list] | upload PHOTO... | edit | file | merge | split | rotate | read | retry | dismiss`: photos of
    records you own, through to filed ([intake.md](intake.md)).
  - `session start [TITLE] | stop | status | list | show ID | download ID [--cue] [-o FILE] | delete ID`:
    private listening sessions.
  - `lookup ITEM`: look a review item's record up by the songs heard (and the other side's); answer with
    `review ITEM <link>`.
  - `takes RECORD`, `take pin|unpin|delete|session|file|unfile TAKE`: the archive's recordings of a record; choose a
    side's master, keep a take as a session, file or unfile it.
  - `unfiled [--accept | --flush | --incomplete]`: the recordings the archive hasn't filed, and why; the bulk
    actions Review offers.
  - `plays [--record ID] [--status S]`, `restore PLAY`, `discard PLAY... [--why]`: the fingerprint store's plays; bring a set-aside one back.
  - `label PLAY --record ID [--side S]`: name a play's record by hand; `join PLAY LATER... [--record ID] [--side S]`:
    make later plays part of an earlier one (decision 82).
  - `find ARTIST [TITLE]`: search MusicBrainz / Discogs (and your catalog); answer with `review ITEM <link or ref>`.
  - `lengths ID [OPTION] [--replace]`: a record's track-length options (your plays, each pressing), or use one.
  - `status [NAME [ACTION]]`: every component's heartbeat and active state (exit 1 if any is down or red); `NAME`
    for its details and actions; `NAME ACTION` runs one (`needlestack status panel reset-screen`). Who is asked:
    `[console] components`, or every `[urls]` entry but the stream. The console's Components page shows the same.
  - `announce [RECORD_ID | LINK] [--artist A --title T] [--side S]`: tell the identifier what you're putting on
    (`announce`).
  - `party [open | closed | auto] [--prep on|off]` (`setParty`), `request RECORD_ID` (`hostRequest`),
    `fill REQUEST_ID turntable|archive` (`fillRequest`), `drop REQUEST_ID` (`dropRequest`): listening-party requests.
  - Relay on / off: `needlestack status relay on|off`.
- `--json` prints the raw response.
- **Exit codes:** 0 done, 1 refused or not found, 2 usage error, 3 service unreachable.
- **Adding by name:** a name that needs a closer look (a loose title, no vinyl release, a late compilation) is refused
  with 409, and the response says which link to add instead.

### catalog service

`python -m needlestack.catalog.server [--config needlestack.toml] [--listen 0.0.0.0:8081]`

- **Routing:** operations are routed straight from `openapi.json`. A route test fails if one is missing.
- **Requests:** request bodies are validated against the contract before an operation runs. Admin operations need
  `NEEDLESTACK_ADMIN_TOKEN`.
- **Following web-api:** the catalog reads web-api's feed every few seconds (`GET /events?since=`).
  - It resumes from a cursor kept in its database.
  - Play events are kept in the catalog's database, so `plays.json` (and the play fields of `catalog.json`) outlive
    web-api's retention.
  - Events web-api purged before the catalog read them are counted and logged as a gap.
- **Questions:** a side that ends unlabelled (`play.ended`, status `pending`) becomes a `what_record` question. A
  later `play.labelled` for that play answers it.
- **Answering by name:** the catalog uses a record you own by that name, else adds one by name. When offline or
  unknown it adds a `local:` record whose tracks come from the play's gaps.
- **Labelling:** the label call to the fingerprint store (`labelPlay`) is queued and retried while it is down.
  A refusal is logged and dropped.
- **Automatic commits** (opt-in via `[catalog] commit_rule`, which needs a recognizer):
  - When a recognizer names songs that no record you own fits, the catalog looks the album up.
  - `handful` commits on 3+ songs in tracklist order whose album name agrees; `whole_side` only on every track of a
    side; `never` (the default) only makes a **candidate**.
  - A commit emits `record.committed` with its evidence, plus a `confirm_record` question: "Added X automatically
    (…). Right?".
  - The answers are: yes, `undo`, `guest` (a real record, just not yours), `skip`, or another record. Another record
    undoes the commit and labels the play with that one.
  - `undoRecord` (CLI `undo`) works on automatic commits only. An undone record is never committed or suggested
    again.
  - **Singles** (decision 49): two one-song sides of the same artist, each at most `single_side_max_s` long with no
    gap between tracks, the second started within `flip_window_s` of the first ending, are a single (rule
    `both_sides`). It's the source's record when one carries both songs, else a `local:` 7" from what was heard. Each
    play is labelled with its side. With `never` it's a candidate.
  - **Which side** (`which_side` questions): when both sides have the same title (vocal / instrumental), or a play
    is filed by title on a record where that song is on more than one side, the catalog asks which side it was. The
    question lists `sides`; answer with a record choice naming the record and one of them. The answer labels the
    play.
- **`catalog.json`:** served with an `ETag`; `If-None-Match` gives 304.
- **Covers:** served from `[catalog] covers` with a one-day cache.
- **Events:** `record.added`, `record.removed` and `catalog.updated` are written to an outbox in the catalog's
  database and posted to web-api in order. An event stays queued until web-api accepts it.
  - At start the catalog announces `catalog.updated` if `catalog.json` changed while it was down (a migration,
    `import`, a restored backup).
