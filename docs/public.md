# public

The one component meant to face the internet (decision 77). Everything else (web-api, catalog, identifier,
console, ...) answers on the LAN only; this follows web-api's private event feed and gives the internet a trimmed copy,
forwards listeners' requests and votes, relays the stream, takes presence heartbeats, and (in the served model)
serves the page itself.

    python -m needlestack.public.server --config needlestack.toml --listen 0.0.0.0:8094 --status-listen 0.0.0.0:8095

Operations: [api.md](api.md#public). Settings: `[public]` in [config.md](config.md).

It takes only the latest state: `GET /now` (with its `seq`) and then web-api's live feed from that seq; it never
replays the event log. `/recent.rss` is rendered from the catalog's `getRecentTracks` (`[urls] catalog`), read again a few seconds after each identification and
every `recent_s` (a 304 when nothing changed). When the catalog can't be read, the last list stays and the component
shows yellow.

The trimmed copy is an **allowlist**: `/api/now` and every `event: now` on `/api/events` carry only the fields the
`public_now` schema names (`contracts/schemas/api.schema.json`). A field added to web-api's `/now` stays private until
it is added there; `play_id`, `play_at`, `track`, `silent_since` and `prep` never go out.

## Two ways to deploy the page

The served model is the default (setup wires it); the pages model is an optional style for a minimal setup
([publisher.md](publisher.md#a-minimal-setup-with-a-git-target)).

| model | `site_dir` | the page | the live API |
|---|---|---|---|
| **served** (default) | the bundle (the [publisher](publisher.md) writes it: a `dir` target) | this component, at `/` | the same origin: no CORS |
| **pages** (optional) | empty | published to a static host (GitHub Pages or any git host) by the [publisher](publisher.md) (a `git` target) | none, or this component cross-origin: `exposure.cors_origins` lists the page's origin |

The served model is the same whether a browser reaches it directly or through a caching reverse proxy (a CDN):
every site file carries `Surrogate-Key`, `Surrogate-Control` and `ETag`, which cost nothing served directly. The live
paths (`/api/*`, `/live.mp3`) always answer `Cache-Control: no-store`, so a cache passes them through and never has
to rewrite CORS; `/recent.rss` may be cached for a minute.

## Surrogate keys and purging

Decision 78. Each site file carries keys from coarse to exact:

| key | names | purge it when |
|---|---|---|
| `site` | everything | something is wrong everywhere |
| `shell` | the page's code: html, js, css, fonts, svg, icons | the page is deployed |
| `catalog` | what a catalog publish writes: json, rss, xml, txt | the catalog changes |
| `covers` | everything under `covers/` | covers were rebuilt |
| `asset` | anything else | |
| `rec-<stem>` | a record's cover (`covers/<stem>.<ext>`, stem = sha1(record_id)[:12], the catalog's naming) | that record's cover changed (same file name) |
| `f-<16 hex>` | one file (SHA-256 of its path) | that file changed: what the component purges by itself |

`/recent.rss` carries `site feed` and a 60 s life.

`Surrogate-Control: max-age=<surrogate_ttl_s>, stale-while-revalidate=<stale_while_revalidate_s>,
stale-if-error=<stale_if_error_s>` (1 day, 60 s, 7 days): a CDN keeps files until purged, answers at once with a
stale copy while it fetches the new one, and keeps serving the last good copy while this component can't be reached
(the CDN's config must serve stale on errors: Fastly's `return(deliver_stale)` in `vcl_fetch` / `vcl_error`). Browsers
keep files `browser_ttl_s` (60 s) and re-check with `ETag`.

With `[public.purge] kind = "fastly"` purges are **triggered by whoever writes the bundle** (decision 79): after writing,
it runs the component's `purge` action (`needlestack status public purge`, or `POST /component/actions/purge` with the
public token on the status port; the console's Components page has the button). The component then compares `site_dir`
with the last check and, for files changed or removed since, purges their `f-` keys (more than 256 at once: `site`) with one
`POST https://api.fastly.com/service/<service_id>/purge` per batch (`Surrogate-Key: k1 k2 ...`), as **soft** purges
(`Fastly-Soft-Purge: 1`, `soft = true`): the copies are marked stale, not dropped, so the stale directives above still
have them. The token is `NEEDLESTACK_PURGE_TOKEN`: an API token limited to purging that one service (Fastly's
`purge_select` scope, restricted to the service). A failed purge is retried at the next check; the manifest
(`<data>/purge-manifest.json`) survives restarts, so changes made while the component was down are purged when it comes
back (one check runs at start). `scan_s` > 0 adds a periodic check for writers that can't trigger one; it is off by
default. The bundle itself is only read, and dot-files in it (`.git`) are never served.

## What it enforces

- **Operations.** Only those in `exposure.public_operations` answer (default: all of this component's); any other
  path, or one of its operations left out of the list, is a 404. Admin and LAN operations can't be listed (a
  load-time error), and component status is on `--status-listen` only.
- **The client's address.** `X-Forwarded-For` counts only from a peer in `trusted_proxies`, and is read from the
  right: the first address that isn't a trusted proxy is the client (anything left of it the client may have written).
  That address is what web-api's request and vote limits, the presence and stream caps and the visit log see; the
  caps and limits count an IPv6 address by its /64. When a private or loopback peer sends `X-Forwarded-For` that
  isn't believed (it isn't in `trusted_proxies`), status turns yellow for an hour and names it: every listener behind
  that proxy is counting as one network, at home.
- **Bodies** (every component, `needlestack.httpio`): at most 16 KiB here; a `Content-Length` that isn't a plain
  non-negative number is a 400, too large a 413, a chunked body a 411. Whenever it answers without having read a
  body, it closes the connection (`Connection: close`), so those bytes are never read as a next request.
- **Slow clients** (every component): a request's line and headers must all arrive within 15 s, however slowly they
  are sent (a deadline for the whole, not a timeout per read), and its body within 15 s plus its length at 64 KiB/s
  (408 and closed otherwise). Streams (`/api/events`, `/live.mp3`) may then wait up to 2 min on a listener that has
  stopped reading.
- **Connections**: at most 1000 at once here (each is a thread: followers, streams and requests); past that, a
  connection gets a bare 503 and is closed. That limit is for the whole process, not per client: one host opening
  1000 idle connections fills it for everyone (each is dropped after the 15 s above, and opened again). **Exposed to
  the internet, put a proxy or CDN with its own limits in front** (Funnel, Caddy or nginx with per-client connection
  and request limits, a CDN that caches the page), and keep public's port on 127.0.0.1 behind it.
- **Live followers** (`/api/events`): at most 500 at once and 20 from one network (503 beyond). web-api takes at most 100.
- **Streams** (`/live.mp3`): at most `max_streams` upstream connections at once, probes included, and 8 from one
  network (503 beyond); a probe (`Range: bytes=0-N`, N < 64 KiB) is answered from the last probe's bytes for 30 s
  (503 when the stream sent none).
- **Presence**: at most 1000 heartbeat ids counted at once and 20 from one network; more are answered 204 and not
  counted. `listeners.changed` goes to web-api at most every 5 s; the count it ends on always follows.
- **web-api away**: streams, presence and visits go on; a count that didn't reach web-api is sent again (every 10 s)
  until it does, and the failure is logged once per outage.
- **Requests and votes**: web-api's rules ([api.md](api.md), party.py): one vote per listener, at most 10 per
  network per request, rate limits per network.

## Under Compose

Docker's proxy hands every connection to a published port over from the bridge network's gateway (`172.x.0.1`),
whoever the client is, and with `"userland-proxy": false` a connection from the host itself (Tailscale Funnel or
another proxy on the host, reaching `127.0.0.1:8094`) still arrives from the gateway. Left alone, the whole internet
would be one network behind one address: 8 streams, 20 presence ids and web-api's request and vote limits for
everyone, all of them "home", so `listener.joined` never fires.

So compose.yml starts public with `NEEDLESTACK_TRUST_GATEWAY=1` (`--trust-gateway`): at start it reads the
container's default gateway from its routing table and believes that address's `X-Forwarded-For`, as if it were in
`trusted_proxies` (status shows it as *trusted gateway*). Only public does this, and it is safe as long as only a
proxy on this host reaches the gateway: public's port is published on `127.0.0.1` by default, and the proxy in front
(Funnel, Caddy, nginx) appends the client it saw. This was chosen over telling you to turn the userland proxy off,
because that alone doesn't fix it (the host's own proxy still arrives from the gateway) and changes every container
on the host.

If you publish public's port on a LAN or internet address **directly**, with no proxy in front and Docker's userland
proxy on, anyone could then write their own `X-Forwarded-For`: set `NEEDLESTACK_PUBLIC_TRUST_GATEWAY=0` in `.env`
(and put a proxy in front if you want listeners told apart). The other components never trust the gateway; see
[console.md](console.md#behind-docker) for the console.

## Trust between public and web-api

`NEEDLESTACK_PUBLIC_TOKEN`, set on both, is not an admin token: with it web-api believes the forwarded listener
address on requests and votes (rate limits are per network) and accepts `listeners.changed` and `listener.joined`, and
refuses every other event. The public component has no admin token for web-api and answers no admin operation.

It never holds the admin token at all. Its status port's actions (`purge`, the places update, `restart`) take the
public token instead (`component.ACTION_TOKENS`), and whoever runs them sends that one: the console's Components
page, `needlestack status public <action>` and the publisher's purge after a publish all read
`NEEDLESTACK_PUBLIC_TOKEN` from their own environment (`secrets.env`). So a machine that runs them needs the public
token; without it they answer 401 "public token required". Anyone who had public's token could already act as public
toward web-api, so it can do no more with these actions than purge the CDN's copy or restart public.

## Listeners and visits (decision 84)

Everything about who is listening and who visits the page happens here, the one component that sees the internet:

- **Sessions.** A listener is one session however they listen: the page player's heartbeats (`postPresence`), a
  relayed `/live.mp3`, or both (the page passes its `sid` on the stream). LAN players reading the stream component count, but have no
  session.
- **`listener.joined`.** An outside listener (not home or the tailnet, not a test client) present `join_s` (20 s) is
  news: joiners within `batch_s` (20 s) are one event, `{new, places, count}`, and a network (a salted hash of the
  address, never stored as an address) is news at most once per `quiet_s` (30 min). Sinks turn it into whatever
  this install wants (a phone push). With `presence` off there are no sessions and no joins.
- **The listen log** (`listen_log`): one private JSON line per session start and end - address, user agent, how it
  listened, GeoIP city/region/country and network (`asn_db`), how long and how much was relayed - to the service log,
  or to a syslog server (`listen_syslog` host:port, tag `listen_tag`), for the owner's own logs. Never served.
- **Places data** (`geoip_download`, decision 91): public downloads DB-IP's free *IP to City Lite* (places) and
  *IP to ASN Lite* (networks, for the listen log only) into `<data>/geo/` and keeps them current: every 6 hours it
  looks for the new month's files (they appear in a month's first days), keeps last month's until then and whenever
  a download fails, checks a new file is a MaxMind-format database before it replaces the old one, and uses it at
  once (no restart). Explicit `geoip_db` / `asn_db` paths win over the downloads. Status shows each database's
  month (yellow when one is missing or over 45 days old); **Download the places databases again now** forces it.
  The Lite databases are CC BY 4.0: credit DB-IP wherever places are shown. Needs `maxminddb`
  (`needlestack[public]`) and outbound HTTPS to `download.db-ip.com`.
- **Restarts.** Sessions, quiet windows and the salt are kept in `<data>/listeners.json`: a session seen in the last
  minute goes on (no second push, no second start line); one that ended while the component was down gets its end
  line at its last-seen time (`recovered`).
- **Visits** (`visits`): the page sends one beacon per load (`postVisit` `{v, p, r}`: a random visitor id it keeps,
  the path, the referrer). Each is one private JSON line (`"event": "visit"`, with the address, user agent, `tailnet`
  and `home`) in the service log, at most 20 a minute per address (an IPv6 /64; 5000 networks are remembered, the
  longest quiet forgotten first). Never an event, never served.
- **Play statistics** (`/api/plays.json`): the catalog's `getPlays`, kept here the way recently played is (re-read
  with `If-None-Match` a few seconds after a play is named, labelled or rejected, and every `recent_s`), served with
  its ETag and `Cache-Control: public, max-age=60`, so plays change on the page without a site publish.

## HLS (decision 85)

With `[public] hls_dir` set, public serves the hls component's directory read-only at `/hls/*` (getHls).

- Only `*.m3u8` and `*.ts` names are served.
- Any origin may fetch them (`Access-Control-Allow-Origin: *`).
- Headers are made for a CDN: the playlist is cached 2 s, segments an hour (their names are never reused).
- Errors are never cached.

The packaging itself is the hls component's job ([hls.md](hls.md)), so ffmpeg never runs in the internet-facing
process.
