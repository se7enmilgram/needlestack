# Console

The console is the private admin web UI (decision 45): server-rendered HTML, a little plain JavaScript, no build step.
It answers only on your own networks, behind a passphrase, and it has no code path of its own: every button is one
documented admin operation (also a `needlestack` CLI command), called through `console/client.py` by operationId.

Run: `python -m needlestack.console.server [--listen 0.0.0.0:8090]`; configured in `[console]` ([config.md](config.md)).

## The shell and the parts (decision 111)

The console is a **shell** around **parts**. The shell (`needlestack/console/`) owns:

- who may ask (`[console] allow`, `trusted_proxies`: anyone else gets a bare 404), the login
  (`NEEDLESTACK_CONSOLE_PASSPHRASE`, or the admin token; a back-off after five wrong tries from one address, an
  IPv6 /64 counting as one), sessions (`sessions.json` beside `plan_file`, hashed; sliding `session_hours`; the
  cookie is `HttpOnly; SameSite=Strict`, plus `Secure` when a trusted proxy says `X-Forwarded-Proto: https`),
  same-origin and CSRF checks on every POST (a form's `csrf` field; an upload, whose body is the photo, sends it as
  the `X-CSRF-Token` header: never in the URL, where logs and history keep it);
- the layout and nav (`pages.page`), and the rendering toolkit every part uses (`pages.py`: `e()` escaping, `_btn` /
  `_choice` forms, `_act` action URLs, times and lengths, the CSS and the page scripts);
- the **Components page**: every configured component's heartbeat, active state, details and actions
  (`getComponentStatus` / `runComponentAction`, decision 60), plus its own card;
- the catalog reads several parts share (`con.albums()`, `con.tracks()`), cached, and running a part's actions.

Each component with console UI keeps it **in its own package** as a part:

| Component | Part | Pages, and what it adds to others' pages |
|---|---|---|
| web-api | `webapi/console.py` (+ `webapi/planner.py`) | **Requests**: the party, the queue, on deck, the set planner beside it |
| catalog | `catalog/console/` | **Review** (one queue, decision 88; `decided.py`), **Library** (records, shelves, the record editor), **Find**, the cover picker, track lengths; the lookup block on Review and Intake cards |
| intake | `intake/console.py` | **Intake**; on Review, the camera on a card and what its photo read |
| sessions | `archive/sessions_console.py` | **Sessions** |
| archive | `archive/console.py` | no page: on Review the recordings' cards, the bulk cards and "the archive didn't answer"; on a Library record each side's takes |
| prints | `prints/console.py` | no page: on a Library record each side's plays; the play buttons (name, join, bring back, set aside) |

A part runs inside the console process and talks to its component only through that component's API.

## Only what the install has

The console loads the parts of the components **configured** on this install (`component.configured`), and nothing
else: no nav entry, no page (its routes answer 404), no card on another part's page, no "didn't answer" banner, no
card on the Components page. Configured means:

1. `[console] components` (name -> base URL), when it is set: exactly those. Setup writes it from the components it
   installed.
2. Otherwise the `[urls]` entries written in `needlestack.toml` (not the schema defaults: `http://sessions:8083` is
   no sign you run sessions), the stream excepted.

`needlestack status` asks the same list. A component with no part (identifier, recorder, stream, public, relay, hls,
publisher, ha, mqtt, outputs, panel, capture) shows only as its card on the Components page.

A component installed with an outside dependency switched off says so itself, in its status (green, off by choice:
relay, hls, publisher, ha, mqtt, outputs off; the catalog's `lookups` detail), and its part renders that way. The catalog
part asks the catalog's status (at most once a minute; the config when it doesn't answer): when its `lookups` detail
starts with "off" nothing offers MusicBrainz / Discogs: Find searches your own records, there is no "paste a link", no
"Look it up", no pressing field, and records come in through Intake (an LP's tracks typed per side, filed as typed) or
the Library's **Add a record by hand** (artist, title, kind, year, one textarea per side: A and B, C and D under More
sides; one track a line, `A1.` and `3:45` optional). A record's sides can be retyped on its page (updateRecord
`tracks`: replaces that side's titles and lengths).

## Pages

| Page | Part | Reads |
|---|---|---|
| `/requests` | web-api | `getNow` (+ the catalog's `getRecord` / `getCatalog` for track lists and shelves) |
| `/review` | catalog | `listReview` (+ archive `listIncoming`, intake `listIntake`) |
| `/library`, `/library/shelf`, `/library/record` | catalog | `getCatalog`, `getRecord` (+ prints `listPlays`, archive `listTakes`) |
| `/find`, `/library/lengths`, `/records/{id}/covers`, `/nocover/next` | catalog | `searchSources`, `listLengthOptions`, `listCoverOptions` |
| `/intake` | intake | `listIntake` (+ the catalog's `listLookups`) |
| `/sessions` | sessions | `listSessions` |
| `/components` | the shell | every configured component's `/component/status` |

`/` goes to the first page there is. A `.live` twin of a page (`/requests.live`) is the part of it that refreshes.

## The parts interface

A part is a plain module (no plugin registry, no entry points: `console/parts.py` names the six). Everything is
optional; the shell reads only what the module defines.

| Name | What |
|---|---|
| `NAV` | `[(label, path, badge)]`: its nav entries; `badge(con)` -> a count or None (Review's waiting cards) |
| `GET` | `{regex: fn(h, m)}`: its pages (fullmatch on the path; `m` the match) |
| `POST` | `{regex: fn(h, m, form)}`: form posts that aren't one operation (bulk actions, the planner's own state) |
| `UPLOAD` | `{regex: fn(h, m)}`: raw-body posts (a photo); the part checks the session itself (`h.session()`) |
| `ACTIONS` | `{regex: (operationId, params(m, form), body(form), back)}`: one API operation per route; `back` a path or `fn(m, form)` |
| `DONE` | `{operationId: note}`: what a successful action says (formatted with its body) |
| `after(h, op, code, body, answer, m, form, back)` | -> `(note or None, back)`: a note that depends on the answer, or another page to return to |
| `retry(op, m, form, back)` | where a failed action returns (a cover pick stays on its picker) |
| `NOTHING` | `{operationId: note}`: an empty body means nothing to send (the record editor unchanged) |
| `DOWNLOADS` | `{regex: operationId}`: files streamed through (covers, crops, take audio, session MP3s) |
| `attach(con)` | keep its state on the console (the planner, what you decided on Review) |
| `acted(con, op, m, body, form, note)` | hears every successful action (the catalog part drops its caches and hides the Review card) |

A part contributes to another part's page by defining the functions that page asks for (the archive's `incoming`,
`rec_card`, `bulk`, `side_takes`; prints' `record_plays`, `side_plays`; intake's `review_photos`, `camera`,
`photo_read`). The page asks `con.part(name)` and leaves the card out when that component isn't configured.

The request object `h` a part gets: `h.con` (the console), `h.s` (the session: `h.s["csrf"]` goes in every form),
`h.path`, `h.arg(name)`, `h.msg()` (the note a redirect carried), `h.read(operationId)` (a page's read, or None once
the error page is sent), `h.page(body, ...)` (the layout, with the nav), `h.send(code, body)`, `h.go(path)`.
