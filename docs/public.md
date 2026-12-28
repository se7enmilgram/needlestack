# public

The one component meant to face the internet (decision 77). Everything else (web-api, catalog, identifier,
console, ...) answers on the LAN only; this follows web-api's private event feed and gives the internet a trimmed copy,
forwards listeners' requests and votes, relays the stream, takes presence heartbeats, and (in the served model)
serves the page itself.

    python -m needlestack.public.server --config needlestack.toml --listen 0.0.0.0:8094 --status-listen 0.0.0.0:8095

Operations: [api.md](api.md#public). Settings: `[public]` in [config.md](config.md).

## Two ways to deploy the page

| model | `site_dir` | the page | the live API |
|---|---|---|---|
| **pages** | empty | published to a static host (GitHub Pages) by `site_publish` | this component, cross-origin: `exposure.cors_origins` lists the page's origin |
| **served** | the bundle | this component, at `/` | the same origin: no CORS |

The served model is the same whether a browser reaches it directly or through a caching reverse proxy (a CDN):
every site file carries `Surrogate-Key`, `Surrogate-Control` and `ETag`, which cost nothing served directly. The live
paths (`/api/*`, `/live.mp3`) always answer `Cache-Control: no-store`, so a cache passes them through and never has
to rewrite CORS; `/recent.rss` may be cached for a minute.

## Surrogate keys and purging

Each file's `Surrogate-Key` is `site <kind> f-<16 hex of sha256(path)>`, kind one of `page` (html, js, css, fonts,
svg), `data` (json, rss, txt), `covers` (under `covers/`), `asset`. CDNs keep files for `surrogate_ttl_s` (browsers
`browser_ttl_s`) unless purged.

With `[public.purge] kind = "fastly"` the component checks `site_dir` every `scan_s` seconds and, for files changed or
removed since the last check, purges just their keys (more than 256 at once: `site`) with one
`POST https://api.fastly.com/service/<service_id>/purge` per batch (`Surrogate-Key: k1 k2 ...`). The token is
`NEEDLESTACK_PURGE_TOKEN`: make an API token limited to purging that one service (Fastly's `purge_select` scope,
restricted to the service). A failed purge is retried at the next check; the manifest (`<data>/purge-manifest.json`)
survives restarts, so changes made while the component was down are purged when it comes back. The bundle itself is
only read, and dot-files in it (`.git`) are never served.

## Trust between public and web-api

`NEEDLESTACK_PUBLIC_TOKEN`, set on both, is not an admin token: with it web-api believes the forwarded listener
address on requests and votes (rate limits are per network) and accepts `listeners.changed`, and refuses every other
event. The public component has no admin token for web-api and answers no admin operation.
