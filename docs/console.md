# Console

The console is the private admin web UI (decision 45): server-rendered HTML, a little plain JavaScript, no build step.
It answers only on your own networks, behind a passphrase, and it has no code path of its own: every button is one
documented admin operation (also a `needlestack` CLI command), called through `console/client.py` by operationId.

Run: `python -m needlestack.console.server [--listen 0.0.0.0:8090]`; configured in `[console]` ([config.md](config.md)).

## Behind Docker

`[console] allow` judges the address a connection comes from. Under Compose, with Docker's default **userland proxy**
(`docker-proxy`), a connection to a published port reaches the container from the Docker network's gateway
(`172.x.0.1`), not from the client: every client looks the same, and that address is in `private`. So:

- **Don't put Docker's bridge range in `allow` or `trusted_proxies`** (by default inside 172.16/12, or what `docker network
  inspect` shows; `private` contains it) unless the userland proxy is off. With it on, such an entry lets in everyone
  who can reach the port, and in `trusted_proxies` lets anyone set their own address with `X-Forwarded-For`. The
  same goes for `[web_api]` and `[public] trusted_proxies`. (public's own service trusts the gateway for you, and
  only while its port stays on 127.0.0.1 behind a proxy: [public.md](public.md#under-compose).)
- With the proxy on, **the published address is the only gate**: keep `NEEDLESTACK_CONSOLE_BIND` at its default
  (127.0.0.1: this host only) or an address only trusted networks reach, not one a guest Wi-Fi can.
- To have `allow` tell clients apart, turn the proxy off (`"userland-proxy": false` in `/etc/docker/daemon.json`,
  then restart Docker): IPv4 clients then keep their address. List your trusted networks explicitly, without the
  bridge range, and keep `loopback` (the container's own healthcheck asks from 127.0.0.1).
- **IPv6**: a port published on IPv6 on a network without IPv6 is still forwarded by `docker-proxy`, proxy setting or
  not, so every IPv6 client looks like the gateway. Publish the console on an IPv4 address.

## The names it answers

A page on another site can point its own name at the console's address (DNS rebinding) and then read what the
console answers: the browser is on your network, so the allow list lets it in. The browser still sends that name as
`Host`, so the console answers only names no outsider can point at it, the same ones every LAN component answers
([api.md](api.md#the-lan-trust-model)): an address (`http://192.0.2.10:8090`), `localhost`, a single-label name
(`http://turntable:8090`), a name under `.local`, `.lan`, `.internal`, `.home.arpa` or `.localhost`, a host
`[urls]` or `[console] components` names, and the names in `[http] allowed_hosts`. Any other name gets a 403 page
saying so. Reaching it by another name (a MagicDNS name, your own domain, a proxy's hostname), list it:

```toml
[http]
allowed_hosts = ["console.example.org"]      # or "*.example.org": any name under it
```

**Behind a reverse proxy** the browser's name arrives as `Host` when the proxy passes it on (Caddy does; nginx needs
`proxy_set_header Host $host`), and as `X-Forwarded-Host` when the proxy is in `[console] trusted_proxies` and sends
it: both are checked, so list the proxy's public name either way. A proxy that sends its upstream's address as `Host`
and no `X-Forwarded-Host` passes every name through: have it answer only its own name (no catch-all server block in
front of the console).

## The shell and the parts (decision 111)

The console is a **shell** around **parts**. The shell (`needlestack/console/`) owns:

- who may ask (`[console] allow`, `trusted_proxies`: anyone else gets a bare 404), by which name (the names above:
  any other is a 403), the login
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
| web-api | `webapi/console.py` (+ `webapi/planner.py`) | **Requests**: the party, the queue, on deck, the set planner beside it. Only with `[web_api] requests` on or public configured: otherwise nothing can make a request, so there's no page |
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
| `nav(con)` | -> its nav entries, when they depend on the install (used instead of `NAV`): web-api's Requests only with `[web_api] requests` on or public configured |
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
