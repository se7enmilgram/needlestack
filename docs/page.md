# The page

The page is what listeners open: the collection, what's playing, and a player. Needlestack ships a small reference
page, and the [publisher](publisher.md) publishes it unless you give it your own.

## What ships

`src/needlestack/publisher/page/` (inside the package, so it's in a git checkout, an install and the Docker image):
`index.html`, `app.js` and `style.css`. It needs no build step, loads nothing from another site (no CDN, no web fonts),
follows the system's light or dark mode, and works on phones. It has:

- **The collection**, from `catalog.json`: covers, title, artist, year and kind, track lists, play counts; search
  (artist, title, song, genre) and sort (artist, title, recently added, recently played).
- **Guests' records** (`album.visitor`: a record a guest brought, real and played here but not yours) are hidden
  by default and left out of the count. When there are any, an "Include guests' records" box lists them too, each
  with a "guest" badge; the choice is kept in the URL (`?guests=1`), so a link can open with them shown.
- **What's playing**, from public's `/api/now`, then kept current by `/api/events` (the `now` event). The record
  playing is marked in the collection. Up next (`on_deck`), the listener count and places, and open requests during a
  party are shown when there are any.
- **A player** for `/live.mp3`, with presence heartbeats (`/api/presence`) while it plays. Public ignores them
  unless `[public] presence` is on.
- **Play counts between publishes**, from `/api/plays.json`.
- A link to `/recent.rss`.

When the live paths aren't there (the page on a static host, [publisher.md](publisher.md#a-minimal-setup-with-a-git-target)),
the page shows the collection only.

It doesn't take requests or votes, and doesn't send visit beacons. A page of your own can do both (see below).

## What a page can read

Same origin, as published (the publisher writes these files):

| Path | What | Contract |
|---|---|---|
| `catalog.json` | the collection | [`catalog.schema.json`](../contracts/schemas/catalog.schema.json) |
| `covers/<name>` | the covers `catalog.json` names (`album.cover`) | |

From the public component (in the served model it's the same origin; [api.md](api.md#public) lists them all):

| Path | What | Contract |
|---|---|---|
| `GET /api/now` | live state: `live`, `playing`, `listeners`, `where`, `party`, `requests`, `on_deck` | `public_now` in [`api.schema.json`](../contracts/schemas/api.schema.json) ([`now.schema.json`](../contracts/schemas/now.schema.json) less `play_id`, `prep`) |
| `GET /api/events` | SSE: event `now` (the same object) on connect and on every change, `ping` every 15 s | |
| `GET /api/plays.json` | play counts and heard tracks per record, changed without a publish | [`plays.schema.json`](../contracts/schemas/plays.schema.json) |
| `GET /live.mp3` | the stream (`?sid=` ties it to the player's heartbeats) | |
| `GET /recent.rss` | recently identified tracks | `needlestack.contracts.rss` |
| `POST /api/presence` | a listener heartbeat `{sid, ev, t}` | `presence_beat` |
| `POST /api/requests`, `POST /api/requests/{id}/vote` | party requests and votes | [`openapi.json`](../contracts/api/openapi.json) |
| `POST /api/visit` | one visit beacon (only with `[public] visits`) | `visit` |
| `GET /hls/<name>` | HLS, with `[public] hls_dir` ([hls.md](hls.md)) | |

A test (`tests/test_page.py`) checks that the shipped page only uses fields these schemas define; a page of your
own can use the same test as a start.

## Your own page

Put your page's files in a directory (an `index.html` at the top) and point the publisher at it:

```toml
[publisher]
page = "/srv/needlestack/page"    # every file under it is published with catalog.json and covers/
```

Or run `needlestack setup publisher` and answer the page question. Copying the shipped page is a good start. The
publisher publishes an edited page on its next run, even when the catalog didn't change, and skips hidden files
(`.git`). `page = "none"` publishes no page at all: each target keeps whatever page it already has.

On a static host with public reachable elsewhere, set the page's `needlestack-live` meta tag to public's address
(`<meta name="needlestack-live" content="https://listen.example.org/">`) and list the page's origin in
`[exposure] cors_origins`.

The site's name (`[site] title`) is in the feed (`/recent.rss`), not in `catalog.json`: the shipped page says
"Records". Edit `<title>` and `<h1>` in your copy.
