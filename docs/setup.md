# Setup

`./setup.sh` checks the machine and installs Needlestack into a venv. It then runs the wizard,
`needlestack setup`. The wizard asks what each component on this machine needs: a component describes its own
setup (decision 101), so a new component needs no setup code.

```sh
./setup.sh                      # everything for this machine; earlier answers are the defaults
./setup.sh catalog relay        # only these (each is added to this machine if it wasn't)
./setup.sh --role turntable     # this machine's role again
./setup.sh --status             # what runs here, whether it answers, which secrets are set (never their values)
./setup.sh --list               # every component, its roles, and whether it's optional
```

After the first run, `needlestack setup ...` does the same as `./setup.sh ...`.

- `--yes` keeps every current answer and skips the tests (the audio level test).
- `--answers FILE` answers by id, from a TOML or JSON table (see below).
- `--dry-run` changes nothing outside the config directory and runs nothing heavy: no Olaf build (nothing is cloned),
  no level test. It writes the units to `~/.config/needlestack/units/` and prints the sudo, systemd and pip steps.
- `--offline`, `--wheels DIR` and `--olaf-src DIR` install without the internet: no check calls out, pip uses only the
  wheels in DIR (offline, every pip call gets `--no-index`: never PyPI), and Olaf is built from a local copy of its
  repository ([minimal.md](minimal.md)). `--offline` without `--wheels` stops early unless what's needed is installed.

A minimal, fully offline install on one Raspberry Pi (local prints only, manual cataloguing, no stream, no archive)
is one answers file: `./setup.sh --answers examples/minimal-offline.answers.toml` ([minimal.md](minimal.md)).

## Roles

The first question is the machine's role:

| Role | Runs | Optional, on by default | Optional |
|---|---|---|---|
| `single` | everything on one machine: site, web-api, catalog, prints, capture (a service only with its encoder or session tap), identifier | stream, public, console; publisher (with public) | recorder, archive, sessions, hls, relay, outputs, ha, mqtt, intake, panel |
| `turntable` | the machine with the audio input: prints, capture, identifier (no [site]: only server-side components read it) | stream | recorder, panel |
| `server` | site, web-api, catalog | stream, public, console; publisher (with public) | archive, sessions, hls, relay, outputs, ha, mqtt, intake |

(`./setup.sh --list` prints the same from the manifests.)

Each component that runs here gets `[urls] <name> = http://127.0.0.1:<port>`. When a component needs one that
runs elsewhere (a turntable machine needs the server's web-api and catalog), the wizard asks where it is. A
changed role drops the components that aren't part of it: their units are disabled.

## Several machines

Set up each machine with its role. Where a component needs one on another machine, setup asks for its address
(e.g. `http://server.lan:8081`); Enter leaves it unset and says so. A server asks where the turntable machine's
fingerprint store, identifier, capture tap and stream are; a turntable machine asks for the server's web-api and
catalog.

Every machine of an install shares **one admin token**: components check each other's requests with it. The
first machine makes it; on the others, setup asks you to paste it (from the first one's `secrets.env`).
`--status` shows a short fingerprint of it, never the token, so you can compare machines by eye. The **public
token** (`NEEDLESTACK_PUBLIC_TOKEN`, with which web-api believes the public component, [public.md](public.md)) works
the same way: it is made where public runs, and `--status` shows its fingerprint too.

## The page and the site

Where public runs, setup wires the served model ([public.md](public.md)): `[public] site_dir` defaults to
`<data>/site`, the publisher goes with public (its "run it here?" defaults to yes), and its targets start with a `dir`
target at that directory. With `[publisher] page` empty it publishes the page Needlestack ships
([page.md](page.md)), so a first run ends with a working page at public's `/`. Say no to the publisher, or give it a
`git` target, for other deployments ([publisher.md](publisher.md)).

## When it's done

Setup says **Done** when every unit it wrote is enabled and started. A component that can't start yet is written but
not started (and stopped, if an earlier run started it), and setup lists what's left:

    Done, but not everything runs yet
      ! identifier not started: it needs Olaf. Run `needlestack setup identifier` and answer yes to the build ...

The identifier needs Olaf (`[identifier] olaf_dir`), which setup builds when you say yes; the build tools (git,
make, gcc, python3-dev) are offered through apt first. It builds the pinned commit (the full 40-character id) and
checks `git rev-parse HEAD` against it; offline, from `--olaf-src DIR` or a clone already in `<data>/src/Olaf`.

Capture's MP3 encoder (`[capture] encode`) is asked too: yes by default when the stream runs here or the install
has other machines, no on a single machine without it. The identifier's `audio` defaults to `device` there as well,
and then it isn't asked where a stream is. A stream added later with no encoder to read waits, and says so.
Its session tap (`[capture] tap`, `/capture.pcm`, what listening sessions record from) is asked the same way: yes
when sessions runs here or the install has other machines (sessions on the server reads the turntable's tap over
the LAN), no on a single machine without sessions. With neither the encoder nor the tap, nothing would read capture,
so setup runs no capture service (manifest `run_when`): no unit (one an earlier run installed is stopped and
removed), no `[urls] capture`, no Components tile, and `--status` says `capture: no service`. Its settings stay: the
identifier and the recorder open the card themselves. Sessions added later with the tap off waits, and says so.
An answer against a suggestion is written even when it's the default (`tap = true` on a single machine), so the
next run doesn't suggest it away; a suggestion only applies to a key the file doesn't set.

## First run: is it working?

1. `needlestack setup --status`: what runs on this machine, whether each one answers (`up` / `not answering`, with
   its port), which secrets are set (only those its answers call for: no Discogs token with lookups off), and the
   tokens' fingerprints. Every component here should be `up`.
2. `needlestack status`: every component of the install (this machine and the others, as `[console] components`
   lists them), each with its heartbeat and its state: **green** doing what it was told (also "off", when told to
   be off), **yellow** working but idle or partly, **red** needs you. `needlestack status NAME` shows one with its
   details and actions. What a first run usually shows:
   - **identifier not started** (setup's last lines): Olaf isn't built. `needlestack setup identifier`, answer yes to
     the build. Red "no audio": it can't read its input (the stream, or the sound card with `audio = "device"`).
   - **stream red**, "can't read the upstream": capture isn't encoding (`[capture] encode`, or capture isn't running:
     see its own state), or `[stream] upstream` names a mount that isn't there. A stream setup wrote but didn't
     start says so: "not started: capture doesn't encode".
   - **capture red**: the encoder is down (the card is busy or gone: check `arecord -l` and `[capture] device`).
   - **prints yellow**, "the catalog can't be read": `[urls] catalog` is wrong on this machine, or the catalog isn't
     up yet; plays wait as pending until it answers. "events waiting for web-api": the same for `[urls] web_api`.
   - **catalog / identifier yellow**, "waiting for web-api" or "can't read web-api's feed": web-api isn't reachable.
   - **public red**, "web-api's feed can't be read": `[urls] web_api` on public's machine.
   - **publisher red**: the catalog can't be read (10 minutes); yellow while a target is failing.
   - A component that doesn't answer at all has no state: it isn't running (see its log).
3. The console: `http://<this machine>:8090/` from a network in `[console] allow`. Log in with
   `NEEDLESTACK_CONSOLE_PASSPHRASE`, or the admin token from `secrets.env`. Its Components page shows the same as
   `needlestack status`.
4. Logs: `journalctl -u needlestack-<name>` (`-f` to follow, `-b` since boot), e.g. `journalctl -u
   needlestack-identifier -f` while a record plays. Under Compose: `docker compose logs <name>`.
5. Play a side. The identifier follows it, and when it ends, `needlestack review` (or the console's Review) shows
   what it heard and asks you to name what it couldn't. A new install knows no prints yet, so (without a recognizer)
   you name the first play of each record, and from then on it names them itself.

Ports: [ports.md](ports.md).

## What it writes

| File | What |
|---|---|
| `~/.config/needlestack/needlestack.toml` | **edited in place**: only the keys asked about change, and a value equal to its default isn't written. Your comments and edits stay. An invalid file stops setup before any question. Where the console runs, `[console] components` is written each run: what runs here, and the other machine's components at the addresses you gave (not a stream elsewhere: it may be an Icecast mount) |
| `~/.config/needlestack/public.env` | where public runs: its secrets only (mode 600), copied from `secrets.env` on every run; public's unit reads this one ([credentials.md](credentials.md)) |
| `~/.config/needlestack/secrets.env` | credentials (mode 600). The config names them as `env:NAME`. An admin token (and, where public runs, a public token) is made on the first run. |
| `~/.config/needlestack/setup.state` | the role and the components on this machine |
| `/etc/systemd/system/needlestack-<name>.service` | one unit per component, made from its manifest's `run` (`realtime`: fifo priority, for capture's encoder), sandboxed (below) |
| `/etc/asound.conf` | only when you pick a sound card for capture and say yes (decision 108): the card shared through `dsnoop` as `turntable` at the format, rate and channels the card itself takes (asked with `arecord --dump-hw-params`; `[capture] sample_rate` follows it), so capture, the recorder and a session can read it at once. Until it is installed (at the end of the run) the level test records the card directly. One that's there already is shown first, defaults to no, and is kept beside it (`.before-needlestack-<date>`) |

### The units

Each unit runs as you, with `NoNewPrivileges=yes`, `PrivateTmp=yes` and `ProtectProc=invisible`. Where the
manifest's `run.writes` names everything the component writes, the unit gets `ProtectSystem=strict` and
`ReadWritePaths=` the data directory plus those paths as configured (a database's directory, `backup_dir`, the
archive root and library, the recorder's spool and incoming share, a console's `plan_file` directory...; a path that
doesn't exist yet is skipped, `-`), and `ProtectHome=read-only` when none of them is in a home directory. public, the
internet-facing one, is kept apart the way compose.yml keeps it (its manifest's `run.own_env`): it reads its own
`public.env` (written by setup, only its secrets: [credentials.md](credentials.md)) and can't read `secrets.env`,
may write only its own `[public] data` (not the whole data directory), and gets `ProtectHome=read-only` wherever the
data lives. The publisher has no `run.writes` (a git target pushes with your own `~/.ssh` and `~/.gitconfig`), so it
gets `ProtectSystem=full`. Capture, the recorder and the identifier open the sound card: `SupplementaryGroups=audio`,
and no `PrivateDevices`. After moving data to another disk, run `needlestack setup --yes` so the units follow.

**Which address.** Units listen on every address (`--listen 0.0.0.0:PORT`), which a machine on a LAN needs. To
listen on one address only, set it in `needlestack.toml` and run setup again:

```toml
[setup]
bind = "127.0.0.1"        # a one-machine install nothing else reaches; or this machine's LAN address
```

It replaces `0.0.0.0` in every unit (public's status port too), and this machine's `[urls]`, `[console]
components` and `--status` use it in place of 127.0.0.1. An IPv4 address; empty = every address. The panel reads its
own `[panel] listen`. Compose ignores it: there, `NEEDLESTACK_<NAME>_BIND` decides ([ports.md](ports.md)).

A component's `/data/...` defaults (the Compose layout) become paths in `~/.local/share/needlestack/`, and so do the
keys its manifest `places` (hls's `/hls` becomes `<data>/hls`, and public on the same machine serves it:
`[public] hls_dir`). Missing programs (`arecord`, `ffmpeg`, `git`, Olaf's build tools) are offered through apt
before the questions, and a component's pip extras are installed (with those only some answers need: `shazam`
when it's one of the recognizers).

## A component's manifest

Each package has a `setup.toml` with one or more `[[component]]` entries
([`contracts/schemas/setup.schema.json`](../contracts/schemas/setup.schema.json)). Types, defaults, choices and
help text come from the config schema. The manifest says what to ask, when, which checks prove an answer, and how
the component runs:

```toml
[[component]]
name = "catalog"
summary = "Your records: details, covers, plays, and what Review asks you"
section = "catalog"                    # its /data paths follow the install's data directory
roles = ["single", "server"]
url = "catalog"                        # it provides [urls] catalog
needs = ["web_api"]                    # [urls] it talks to: asked unless it runs here
run = { module = "needlestack.catalog.server", port = 8081, after = ["web-api"] }

[[component.ask]]
key = "catalog.lookups"
kind = "ordered"                       # text url int number bool choice ordered list menu secret secret-list table-list

[[component.ask]]
env = "NEEDLESTACK_DISCOGS_TOKEN"      # a secret: kept in secrets.env (with a key, the key is set to env:NAME)
kind = "secret"
when = "'discogs' in catalog.lookups or 'discogs' in catalog.artwork"
check = "needlestack.catalog.setup_checks:discogs_identity"
reaches_out = true                     # skipped offline (NEEDLESTACK_SETUP_OFFLINE=1)
```

Other component fields:

- `optional`: the wizard asks "run it here?"; `default_on` gives the first answer.
- `enable`: a boolean key set to true while the component runs here.
- `follows`: another component; "run it here?" defaults to yes when that one runs here (the publisher follows
  public).
- `needs_when`: [urls] key = a `when` expression, for a need that depends on an answer; asked after the component's
  questions (the identifier needs the stream only with `identifier.audio = "stream"`).
- `extras`: pip extras the component needs; `extras_when`: extra = a `when` expression (the identifier's `shazam`).
- `commands`: programs it needs, each with its apt package (`python3-config = "python3-dev"` for Python's headers).
- `places`: keys whose default is a Compose mount outside `/data` (`/hls`): under setup, `<data>/<name>`.
- `links`: another component's key set from one of this one's when both run here (`public.hls_dir = hls.dir`).
- `shared_secrets`: tokens every machine shares, like the admin token (public's `NEEDLESTACK_PUBLIC_TOKEN`).
- `run_when`: a `when` expression; its `run` applies only when true (capture: `capture.encode or capture.tap`).
  False: no unit (an earlier run's is stopped and removed), no [urls] entry, not in `[console] components`, and
  `--status` says "no service". The component's questions are still asked.
- `ready`: `fn(ctx)` -> None, or what's left (`"not started: ..."`): the unit is written but not started until it's
  ready, and setup says so at the end (the identifier without Olaf, the stream without an encoder to read).
- `notes`: printed before the questions.
- An ask's `suggest` may return `False` (capture's encoder on a single machine without a stream); `None` or `""`
  offers nothing. A check, menu, suggestion or test sees `ctx.role` and `ctx.here` (the components on this machine).
- `run.args`: may use `{data}`, `{port}` and `{cfg:section.key}`.
- `run.url_port`: when its status port isn't its main port.
- `run.writes`: the config keys naming what it writes besides the data directory (`table.list[].field` for each
  table of a list); absent = `ProtectSystem=full`. `run.audio`: it opens the sound card.
- `run.own_env`: the secrets it reads from its own `<name>.env` (public's isolation, above): then it writes only
  its `run.writes`, not the data directory.
- `[[component.test]]`: an action offered after the questions, such as the level test.

Checks live in the component's own package (`<package>/setup_checks.py`), next to the code that knows the API.
A check is `fn(value, ctx)`. It returns a note, or raises `SetupCheckFailed` to refuse the answer, and then the
old value stays. It can also return `Answer(value, note)` to replace the answer (capture's card becomes the shared
`turntable`), and queue a file outside the config directory with `ctx.system_file(name, text, dest)`: setup writes
it to the config directory at once and installs it with sudo beside the units (shown only, with `--dry-run`). A check that reaches out logs in or asks but never acts: the MQTT check connects and
disconnects without publishing, a webhook gets no POST, and the relay is never test-connected.

Kinds that need more than one line:

- `menu`: a numbered list from `options` (`fn(ctx) -> [{value, label}]`): the capture inputs, or the intake
  reader's models. With `free = true` a typed value works too, and with no menu (offline, or nothing found) it's a
  plain question.
- `secret`: kept in secrets.env. With a `key`, the key names it: `env:NAME`, or with `ref = "name"` just `NAME`
  (`[intake.reader] api_key_env`). Enter keeps it, `none` removes it.
- `secret-list`: numbered secrets (`NEEDLESTACK_WEBHOOK_1`, `_2`...) listed in an array key.
- `table-list`: an array of tables such as `[[publisher.targets]]`. It shows the list, then takes `add` (asked
  field by field from `fields`; a field's `when` sees the table's own fields, e.g. `kind == 'git'`),
  `remove N`, `clear`, or Enter. `check` gets one table: a git target must be a work tree with the remotes it
  names, and nothing is pushed. `suggest` offers tables while the list is empty: publisher offers public's
  `site_dir`.

`when` is a small expression over config keys: literals, `and` / `or` / `not`, `==`, `!=`, `in`, `<`, `>`.
Nothing else is allowed.

The contract tests ([`tests/test_setup.py`](../tests/test_setup.py)) check that:
- every manifest validates and every `key` exists in the config schema;
- every check, menu and test imports;
- every server module has a manifest;
- ports are unique and agree with Compose.

## Answers files

[`examples/minimal-offline.answers.toml`](../examples/minimal-offline.answers.toml) is a whole install's worth
([minimal.md](minimal.md)). Ids: a config key (`site.title`; a table-list takes the whole list), a secret's env name (`NEEDLESTACK_DISCOGS_TOKEN`; a list for a secret-list
prefix such as `NEEDLESTACK_WEBHOOK_`), `role`, `component:NAME` (true/false), `url:NAME`, `test:NAME.ID`,
`apt`, and a check's own yes/no such as `identifier.olaf_dir:build` (build Olaf without asking). `{data}` in an
answer is the data directory (`"identifier.olaf_dir" = "{data}/olaf"`), in lists and tables too, and typed at a prompt. A question answered in the file is not shown
with its help lines (they are for a person at the prompt).

```toml
role = "turntable"
"component:panel" = false
"url:web_api" = "http://server.lan:8080"
"url:catalog" = "http://server.lan:8081"
"capture.device" = "plughw:CARD=Device,DEV=0"
"test:capture.level" = false

[[publisher.targets]]
kind = "dir"
path = "/srv/needlestack/site"
```

## Later

Components will serve their manifest and current values (secrets masked) at `/component/setup`, so the console
can show a Settings form for each one.
