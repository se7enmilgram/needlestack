# Credentials

Each install gets **its own** credentials. Don't reuse a token, broker login or webhook that another program
(or an earlier install) already has: then any one of them can be revoked without breaking the others, and a leak
shows where it came from. `setup.sh` ([setup.md](setup.md)) walks through each one:

- it says where to get it;
- it checks it where checking is harmless;
- it reads it without echo;
- it keeps it only in `~/.config/needlestack/secrets.env` (mode 600).

The internet-facing `public` component never reads `secrets.env`. It has its own `public.env` with only
`NEEDLESTACK_PUBLIC_TOKEN` (also in `secrets.env`: web-api checks it), `NEEDLESTACK_PURGE_TOKEN` when a CDN is
purged, and `NEEDLESTACK_ICECAST_ADMIN_PASSWORD` with `[public] stream_readers = "icecast"`. **Never
`NEEDLESTACK_ADMIN_TOKEN`**: its status port's actions (purge, places update, restart, the publisher's purge after a
publish) take the public token, which the console, the CLI and the publisher send from their own `secrets.env`
([public.md](public.md#trust-between-public-and-web-api)). An admin token in `public.env` is ignored.

- **Under Compose** you write `public.env` yourself (`NEEDLESTACK_PUBLIC_SECRETS` names it).
- **With `needlestack setup`**, setup writes `~/.config/needlestack/public.env` (mode 600) on every run, copying
  those names from `secrets.env`. Edit `secrets.env` and run setup again; don't edit `public.env`. public's unit
  reads `public.env`, can't read `secrets.env` at all (`InaccessiblePaths=`), may write only its own `[public] data`
  (the site and the HLS directory are read-only to it), and has home read-only. Every unit gets
  `ProtectProc=invisible`, which hides other users' processes (and so an ffmpeg's arguments) from it. All of a
  setup-built install's units run as you, though: that doesn't hide your own processes from each other. Where
  public must be kept apart from the rest, run it under Compose, or on a machine of its own.

**The file's format.** Setup writes each line so systemd's `EnvironmentFile=` reads the value back exactly: plain
values bare, anything with a space, `$`, `#`, a backslash, a backtick or a double quote in single quotes, and a value
with a single quote in double quotes with `\` before `\ " ` $`. A secret is one line: setup refuses a line break. The
`needlestack` command (`~/.local/bin/needlestack`) reads `secrets.env` itself by the same rules (`NEEDLESTACK_ENV_FILE`);
no shell ever sources it. Editing by hand, follow the same rules. Compose's `env_file` reads bare and single-quoted
values the same way, but not double-quoted ones (it expands `${...}` there): under Compose, keep single quotes out of
secrets, or check with `docker compose config`.

`needlestack.toml` refers to credentials by name, never by value. Run `./setup.sh --status` to list which ones are set.
It doesn't print them.

| Credential | Needed for | Where to get it | `./setup.sh ...` | Checked by |
|---|---|---|---|---|
| `NEEDLESTACK_ADMIN_TOKEN` | the CLI and admin API | generated on the first machine; pasted on the others | any run (automatic) | |
| `NEEDLESTACK_PUBLIC_TOKEN` | web-api believing the public component (listener addresses, listener events; not an admin token, [public.md](public.md)); public's status-port actions (the console, the CLI and the publisher send it to public) | generated where public runs; the same on public's and web-api's machine | `public` (automatic) | |
| `NEEDLESTACK_PURGE_TOKEN` | purging a CDN in front of public (`[public.purge] kind = "fastly"`) | Fastly → Account → API tokens: a token with the `purge_select` scope, limited to that one service | `public`, only with `fastly` | not checked: a test purge would purge |
| `NEEDLESTACK_INTAKE_API_KEY` | a hosted vision API reading intake photos (`[intake.reader] api_key_env`; a local server needs none) | the API's provider | `intake`, only with `openai_compat` | listing the server's models |
| `NEEDLESTACK_ICECAST_ADMIN_PASSWORD` | only with an Icecast mount instead of the stream component: stream titles (`[outputs] stream_titles` with `target = "icecast"`) and listener counts (`[public] stream_readers = "icecast"`) | your Icecast server's admin password | not asked: add it to `secrets.env` by hand | |
| `NEEDLESTACK_CONSOLE_PASSPHRASE` | logging in to the console | your choice: setup takes 12 characters or more (a few words); without it the console takes the admin token | `console` | length only (a short one set earlier still logs in) |
| `NEEDLESTACK_DISCOGS_TOKEN` | Discogs links, imports, lookups | discogs.com → Settings → Developers → *Generate new token* | `catalog` | asking Discogs whose token it is |
| `NEEDLESTACK_MQTT_PASSWORD` (+ user in `outputs.events.mqtt` or `[mqtt] broker`) | events → MQTT, the MQTT device | a new broker user that may publish under one prefix (see below) | `outputs`, `mqtt` | an MQTT login (CONNECT/DISCONNECT): nothing is published |
| `NEEDLESTACK_RELAY_PASSWORD` (+ user in `[relay] target`) | relay to an external Icecast mount | the server's operator: a source user, password and mount for you | `relay` | not checked: a source connection goes on air |
| `NEEDLESTACK_WEBHOOK_<n>` | events → webhooks | e.g. a Home Assistant automation with a *Webhook* trigger | `outputs` | shape only: a test POST would fire the webhook |
| `NEEDLESTACK_HA_<OUTPUT>` | Home Assistant webhooks (now playing, shelf light, pushes, heartbeat) | one automation with a *Webhook* trigger each | `ha` | shape only |

## The admin token's reach

There is one admin token per install, and every component accepts it for every admin operation: whoever has it can
change the catalog, the party, the archive and the recordings, run any component's actions (restart, backup) and read
the private files. There are no narrower tokens yet, so keep the blast radius small where you can:

- Give each machine only the secrets its components use. A turntable Pi (capture, identifier, prints, recorder,
  stream, panel) needs the admin token; a Discogs token, MQTT or relay password or a webhook belongs on the machine
  whose component uses it, not there as well. `./setup.sh` asks only for the components you add to a machine: don't
  copy a whole `secrets.env` between machines, copy the lines that machine needs.
- `NEEDLESTACK_PUBLIC_TOKEN` is not an admin token: what the internet-facing component sends web-api is limited to
  listener events and forwarded requests ([public.md](public.md)). public uses the admin token only to guard its
  own status actions (on `--status-listen`, never the public port).
- If the token might have leaked (a machine lost, a backup of `secrets.env` shared), rotate it (below): every
  machine needs the new line.

## An MQTT user

Give the user permission to publish only under its prefix (`needlestack/#` by default):

- **Mosquitto**: `sudo mosquitto_passwd /etc/mosquitto/passwd needlestack`, then restart Mosquitto. Add an ACL
  line for `needlestack/#` if you use ACLs.
- **EMQX**: dashboard → Access Control → Authentication → Built-in database → Users → Add. Then, under
  Authorization, allow publish on `needlestack/#`.
- **Home Assistant's Mosquitto add-on**: Settings → Add-ons → Mosquitto broker → Configuration → `logins`.

## A Home Assistant webhook

Settings → Automations → Create automation → Add trigger → *Webhook*. Copy the URL it shows
(`http://<home-assistant>:8123/api/webhook/<id>`). The id is the secret. Leave *Only accessible from the local
network* on. Each event arrives as the JSON body (`trigger.json` in the automation).

## Rotating a credential

1. Make a new credential, then run its component again (`./setup.sh catalog`, `./setup.sh outputs`).
2. Revoke the old one where it was issued.

To replace the admin token (or the public token), delete its line from `secrets.env` and run `./setup.sh --yes`, then
copy the new line to the install's other machines.
