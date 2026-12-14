# Credentials

Each install gets **its own** credentials. Don't reuse a token, broker login or webhook that another program
(or an earlier install) already has: then any one of them can be revoked without breaking the others, and a leak
shows where it came from. `setup.sh` walks through each one:

- it says where to get it;
- it checks it where checking is harmless;
- it reads it without echo;
- it keeps it only in `~/.config/needlestack/secrets.env` (mode 600).

`needlestack.toml` refers to credentials by name, never by value. Run `./setup.sh status` to list which ones are set.
It doesn't print them.

| Credential | Needed for | Where to get it | setup.sh | Checked by |
|---|---|---|---|---|
| `NEEDLESTACK_ADMIN_TOKEN` | the CLI and admin API | generated on the machine | `services` (automatic) | |
| `NEEDLESTACK_CONSOLE_PASSPHRASE` | logging in to the console | your choice (long); without it the console takes the admin token | (set by hand for now) | |
| `NEEDLESTACK_DISCOGS_TOKEN` | Discogs links, imports, lookups | discogs.com → Settings → Developers → *Generate new token* | `discogs` | asking Discogs whose token it is |
| `NEEDLESTACK_MQTT_PASSWORD` (+ user in `outputs.events.mqtt`) | events → MQTT | a new broker user that may publish under one prefix (see below) | `outputs` | an MQTT login (CONNECT/DISCONNECT): nothing is published |
| `NEEDLESTACK_RELAY_PASSWORD` (+ user in `outputs.relay.url`) | relay to an external Icecast mount | the server's operator: a source user, password and mount for you | `relay` | not checked: a source connection goes on air |
| `NEEDLESTACK_WEBHOOK_<n>` | events → webhooks | e.g. a Home Assistant automation with a *Webhook* trigger | `outputs` | shape only: a test POST would fire the webhook |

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

1. Make a new credential, then run its step again (`./setup.sh discogs`, `./setup.sh outputs`).
2. Revoke the old one where it was issued.

To replace the admin token, delete its line from `secrets.env` and run `./setup.sh services`.
