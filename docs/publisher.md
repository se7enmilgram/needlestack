# publisher

Publishes the catalog as a site: `catalog.json`, the covers it names, and the page itself, to one or more targets
(decision 100). The page is the one Needlestack ships unless `page` names your own ([page.md](page.md)); `page =
"none"` publishes no page (each target keeps its own).

    python -m needlestack.publisher --config needlestack.toml --listen 0.0.0.0:8099
    python -m needlestack.publisher --config needlestack.toml --dry-run      # what a publish would do; writes nothing

Settings: `[publisher]` in [config.md](config.md).

## What it does

Every `every_s` (60) it asks the catalog component (`[urls] catalog`) for `catalog.json` with the version it has
(`If-None-Match`): an unchanged catalog is a 304. When the catalog changed:

- `generated` / `etag` only: nothing.
- Only play data (`plays`, `last_played`, a track's `heard`): it waits, at most `play_refresh_h` (24). The page reads
  play statistics live from public (`/api/plays.json`), so a publish per play would only churn the target.
- Anything else: it publishes. An empty catalog is refused.

## What it leaves out

`private_fields` (default `["shelf", "shelf_pos"]`) are album fields published as `null`: where each record sits in
your home is nobody's business on the internet. The keys stay in `catalog.json` (its contract requires them), so a
page never has to check for them, and a change to them alone (a record moved to another shelf) publishes nothing.
The page Needlestack ships doesn't show shelves. A page of your own that does, publish them with one line:

```toml
[publisher]
private_fields = []
```

An edited page (any file under `page` that differs from a target's copy) is published on the next run too,
even when the catalog didn't change.

A publish writes, to each target: every cover the catalog names, read again each time and written only when its
bytes changed (a cover replaced in the catalog keeps its file name; only files directly under `covers/`), the page
files (every file under `page`, hidden ones skipped), then `catalog.json`. One target failing never stops another;
the failing one is retried on the next run, and status shows it yellow. After a publish that changed something it
runs the `purge` action of the component named by `purge` (public, decision 79), so a CDN in front drops what changed.
A purge failure never fails a publish.

## Targets

| kind | does | for |
|---|---|---|
| `dir` | writes each file atomically into `path`/`subdir` | the *served* model (the default): public's `site_dir` ([public.md](public.md)) |
| `git` | the same into a work tree, then commits and pushes `branch` to `remote` (never forced), then each of `mirrors` (best effort) | optional: the *pages* model, GitHub Pages, Forgejo Pages, any git host |

Setup adds a `dir` target at public's `site_dir` and nothing else. A `git` target is never added for you: add one
under `[publisher] targets` when you want it.

### A minimal setup with a git target

A `git` target lets the collection page live on a static host while nothing at home is reachable from the internet:
run the catalog and the publisher, leave public off (or LAN-only), and give the publisher one `git` target:

```toml
[publisher]
enabled = true
# page = "/path/to/page"          # your own page (docs/page.md); unset = the page Needlestack ships

[[publisher.targets]]
kind = "git"
path = "/srv/needlestack/pages"   # a clone of the Pages repository, owned by the publisher's user
branch = "main"
remote = "origin"
```

The host serves what was pushed: `catalog.json`, `covers/` and the page. Anything live (what's playing,
`/api/plays.json`, `/live.mp3`, `/recent.rss`) comes from public, so on a static host the page shows the collection
only, or reads the live paths cross-origin from a public component you expose separately (list the page's origin
in `exposure.cors_origins`; the shipped page takes public's address from its `needlestack-live` meta tag,
[page.md](page.md)). Play counts in `catalog.json` are refreshed at most every `play_refresh_h`.

A git target uses the work tree's own remotes, identity and ssh keys: nothing secret is in config. The `publisher`
image target has git and ssh and runs, like every image target, as `NEEDLESTACK_UID` (1000): make that the owner of
the work tree, and mount the work tree and the ssh keys (with `known_hosts` filled in) into the container. A push that failed is
pushed again on the next run even when nothing new changed.

## Status and actions

Green with the record count; yellow while the catalog hasn't been read or a target is failing; red when the catalog
can't be read for 10 minutes. Details: the catalog, when it last published, each target's last result.

- **Publish now (only if something changed; done in a few seconds)**: one run, now.
- **Republish everything now**: publishes even if the catalog looks unchanged: every file (covers too) on every
  target is checked and any that differs is rewritten, then committed and pushed for git (after a target was reset or
  edited by hand). Asks first.
- **Show what would change (writes nothing)**: the dry run, as the action's message.
