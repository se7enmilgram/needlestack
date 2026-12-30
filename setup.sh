#!/usr/bin/env bash
# Needlestack setup for a single Raspberry Pi (or any one Debian/Ubuntu machine).
#
#   ./setup.sh                walk through everything; re-running keeps your answers as the defaults
#   ./setup.sh audio          choose the audio input again (and test the level)
#   ./setup.sh discogs        add or replace a Discogs token
#   ./setup.sh outputs        publish events to MQTT / webhooks (e.g. Home Assistant)
#   ./setup.sh relay          relay the turntable to an external Icecast server (on / off / change)
#   ./setup.sh site | catalog | features | install | services | status
#
#   --yes       accept the current/default answer to every question
#   --dry-run   change nothing outside ~/.config/needlestack and the venv: print the sudo / systemd steps instead
#
# What it keeps (re-run safe): ~/.config/needlestack/{setup.state, needlestack.toml, secrets.env, setup.result}
# and data in ~/.local/share/needlestack. Several hosts are an advanced setup: see docs/config.md.
set -euo pipefail

REPO=$(cd "$(dirname "$0")" && pwd)
CONF=${NEEDLESTACK_CONF_DIR:-$HOME/.config/needlestack}
DATA=${NEEDLESTACK_DATA_DIR:-$HOME/.local/share/needlestack}
STATE=$CONF/setup.state
TOML=$CONF/needlestack.toml
SECRETS=$CONF/secrets.env
RESULT=$CONF/setup.result
VENV=${NEEDLESTACK_VENV:-$REPO/.venv}
YES=0
DRY=0
STEPS=()
for arg in "$@"; do
  case $arg in
    --yes|-y) YES=1 ;;
    --dry-run) DRY=1 ;;
    -h|--help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    all|site|audio|catalog|discogs|features|outputs|relay|install|services|status) STEPS+=("$arg") ;;
    *) echo "unknown option: $arg (see ./setup.sh --help)" >&2; exit 2 ;;
  esac
done
[ ${#STEPS[@]} -eq 0 ] && STEPS=(all)

helper() { PYTHONPATH="$REPO/src" python3 -m needlestack.setup "$@"; }
get() { helper state "$STATE" get "$@"; }
put() { helper state "$STATE" set "$1" "$2"; }
say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
note() { printf '  %s\n' "$*"; }
warn() { printf '  \033[33m! %s\033[0m\n' "$*"; }

# ask VAR "question" default  -> sets $VAR (keeps the default with --yes or an empty answer)
ask() {
  local __var=$1 __q=$2 __def=${3-} __ans=""
  if [ $YES -eq 1 ]; then __ans=$__def
  else
    if [ -n "$__def" ]; then printf '  %s [%s]: ' "$__q" "$__def"; else printf '  %s: ' "$__q"; fi
    IFS= read -r __ans || true
    [ -t 0 ] || echo                                   # answers piped in: keep one prompt per line
    [ -z "$__ans" ] && __ans=$__def
  fi
  printf -v "$__var" '%s' "$__ans"
}
# ask_secret VAR "question"  -> like ask, but not echoed on a terminal and never defaulted
ask_secret() {
  local __var=$1 __ans=""
  if [ $YES -eq 0 ]; then
    printf '  %s: ' "$2"
    if [ -t 0 ]; then IFS= read -rs __ans || true; echo; else IFS= read -r __ans || true; echo; fi
  fi
  printf -v "$__var" '%s' "$__ans"
}
yesno() {  # yesno "question" default(y|n) -> exit status
  local a; ask a "$1 (y/n)" "$2"
  case $a in y|Y|yes|Yes) return 0 ;; *) return 1 ;; esac
}
run_root() {  # a step that needs root: printed under --dry-run
  if [ $DRY -eq 1 ]; then note "[dry-run] sudo $*"
  elif [ "$(id -u)" -eq 0 ]; then "$@"
  else sudo "$@"; fi
}
secret_set() {  # secret_set NAME VALUE (secrets.env, mode 600)
  mkdir -p "$CONF"; touch "$SECRETS"; chmod 600 "$SECRETS"
  grep -v "^$1=" "$SECRETS" > "$SECRETS.new" || true
  [ -n "$2" ] && printf '%s=%s\n' "$1" "$2" >> "$SECRETS.new"
  mv "$SECRETS.new" "$SECRETS"; chmod 600 "$SECRETS"
}
secret_get() { [ -f "$SECRETS" ] && sed -n "s/^$1=//p" "$SECRETS" | tail -1 || true; }
ensure_token() {
  [ -n "$(secret_get NEEDLESTACK_ADMIN_TOKEN)" ] || secret_set NEEDLESTACK_ADMIN_TOKEN "$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
  note "admin token kept in $SECRETS (mode 600)"
}
done_step() { put "done_$1" "$(date -u +%Y-%m-%dT%H:%M:%SZ)"; }

# ---------------------------------------------------------------- steps

step_preflight() {
  say "Checking this machine"
  local missing=()
  command -v python3 >/dev/null || missing+=(python3)
  if command -v python3 >/dev/null; then
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { warn "Python 3.11 or newer is needed ($(python3 -V))"; exit 1; }
    python3 -c 'import venv, ensurepip' 2>/dev/null || missing+=(python3-venv)
  fi
  command -v arecord >/dev/null || missing+=(alsa-utils)
  command -v git >/dev/null || missing+=(git)
  note "$(uname -sm), $(. /etc/os-release 2>/dev/null && echo "$PRETTY_NAME"), $(python3 -V 2>/dev/null)"
  grep -qi raspberry /proc/device-tree/model 2>/dev/null && note "$(tr -d '\0' < /proc/device-tree/model)"
  if [ ${#missing[@]} -gt 0 ]; then
    note "needed: ${missing[*]}"
    if yesno "Install them with apt?" y; then run_root apt-get update -q; run_root apt-get install -y -q "${missing[@]}"
    else warn "can't continue without ${missing[*]}"; exit 1; fi
  fi
  mkdir -p "$CONF" "$DATA"
}

step_install() {
  say "Installing Needlestack into $VENV"
  [ -x "$VENV/bin/python" ] || python3 -m venv "$VENV"
  "$VENV/bin/pip" install -q --upgrade pip >/dev/null 2>&1 || true
  "$VENV/bin/pip" install -q -e "$REPO"
  mkdir -p "$HOME/.local/bin"
  cat > "$HOME/.local/bin/needlestack" <<W
#!/bin/sh
# needlestack CLI with this install's config and admin token (written by setup.sh)
set -a; [ -f "$SECRETS" ] && . "$SECRETS"; set +a
NEEDLESTACK_CONFIG="$TOML" exec "$VENV/bin/needlestack" "\$@"
W
  chmod +x "$HOME/.local/bin/needlestack"
  note "the needlestack command: $HOME/.local/bin/needlestack"
  case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) warn "add ~/.local/bin to your PATH (most shells do on next login)";; esac
  ensure_token
  done_step install
}

step_site() {
  say "Your site"
  local title tz
  ask title "Name shown on the page" "$(get site_title "Now spinning")"
  put site_title "$title"
  local guess
  guess=$(get timezone "$(cat /etc/timezone 2>/dev/null || timedatectl show -p Timezone --value 2>/dev/null || echo UTC)")
  ask tz "Time zone (IANA, for 'last played' dates)" "$guess"
  python3 -c 'import sys, zoneinfo; zoneinfo.ZoneInfo(sys.argv[1])' "$tz" 2>/dev/null || { warn "unknown time zone $tz, keeping UTC"; tz=UTC; }
  put timezone "$tz"
  done_step site
}

step_audio() {
  say "Audio input (the turntable's preamp or USB interface)"
  local raw menu def choice dev rate
  raw=$(arecord -l 2>/dev/null || true)
  if ! menu=$(printf '%s' "$raw" | helper audio-menu "$(get audio_device "")" 2>"$CONF/.menu"); then
    warn "no capture devices found. Plug the USB interface in, then run: ./setup.sh audio"
    put audio_device "$(get audio_device default)"; return 0
  fi
  printf '%s\n' "$menu"
  def=$(sed -n 's/^DEFAULT=//p' "$CONF/.menu"); rm -f "$CONF/.menu"
  ask choice "Which input? (number)" "$def"
  if ! dev=$(printf '%s' "$raw" | helper audio-pick "$choice"); then
    warn "there's no input $choice; keeping $(get audio_device default). Run ./setup.sh audio to choose again"; return 0
  fi
  ask rate "Sample rate (44100 or 48000)" "$(get sample_rate 44100)"
  case $rate in 44100|48000) ;; *) warn "using 44100"; rate=44100 ;; esac
  put audio_device "$dev"; put sample_rate "$rate"
  note "input: $dev at $rate Hz"
  if yesno "Test the level now? Put a record on first" y; then
    local wav; wav=$(mktemp --suffix=.wav)
    note "recording 5 seconds ..."
    if arecord -q -D "$dev" -f S16_LE -r "$rate" -c 2 -d 5 "$wav" 2>/dev/null; then
      note "$(helper level "$wav")"
      put audio_level "$(helper level "$wav" --json)"
    else
      warn "couldn't record from $dev (busy? try: arecord -D $dev -d 3 /tmp/t.wav)"
    fi
    rm -f "$wav"
  fi
  done_step audio
}

step_catalog() {
  say "Catalog: where record details and covers come from"
  note "Sources: musicbrainz (default), discogs (needs a token), apple, wikipedia. Earlier ones win."
  local lk aw contact
  ask lk "Details from (comma-separated, in order)" "$(helper sources-text "$(get lookups '["musicbrainz"]')")"
  ask aw "Covers from (comma-separated, in order)" "$(helper sources-text "$(get artwork '["musicbrainz"]')")"
  put lookups "$(helper sources "$lk")"
  put artwork "$(helper sources "$aw")"
  note "MusicBrainz and Discogs ask for a contact in requests (their rules). An email or a URL of yours, or leave the project URL."
  ask contact "Contact" "$(get contact "https://github.com/se7enmilgram/needlestack")"
  put contact "$contact"
  if get lookups | grep -q discogs || get artwork | grep -q discogs; then
    [ -n "$(secret_get NEEDLESTACK_DISCOGS_TOKEN)" ] || { note "Discogs is listed: it needs a token."; step_discogs; }
  fi
  done_step catalog
}

step_discogs() {
  say "Discogs token"
  note "Discogs refuses requests without one. It's free:"
  note "  1. sign in at discogs.com, open Settings -> Developers (https://www.discogs.com/settings/developers)"
  note "  2. 'Generate new token', copy it, paste it below (it isn't shown as you type)"
  note "Make one for Needlestack rather than reusing a token another program has; you can revoke it there any time."
  local have tok user
  have=$(secret_get NEEDLESTACK_DISCOGS_TOKEN)
  [ -n "$have" ] && note "a token is set (…${have: -4}); press Enter to keep it, or type 'none' to remove it"
  ask_secret tok "Token"
  if [ "$tok" = none ]; then secret_set NEEDLESTACK_DISCOGS_TOKEN ""; put discogs_user ""; note "removed"; done_step discogs; return 0; fi
  [ -z "$tok" ] && { [ -n "$have" ] && note "kept"; done_step discogs; return 0; }
  if [ "${NEEDLESTACK_SETUP_OFFLINE:-0}" = 1 ]; then user="(not checked: offline)"
  elif ! user=$(helper discogs-check "$tok" "$(get contact "")"); then warn "not saved"; return 1; fi
  secret_set NEEDLESTACK_DISCOGS_TOKEN "$tok"; put discogs_user "$user"
  note "saved: Discogs user $user. Import your collection with: needlestack import discogs $user"
  local lk; lk=$(get lookups '["musicbrainz"]')
  case $lk in *discogs*) ;; *) if yesno "Also use Discogs for record details?" y; then
      put lookups "$(helper append "$lk" discogs)"; fi ;; esac
  done_step discogs
}

step_features() {
  say "Optional features (all off by default)"
  local x
  if yesno "Party requests (listeners suggest records)?" "$( [ "$(get requests false)" = true ] && echo y || echo n)"; then put requests true; else put requests false; fi
  if yesno "Listener places (coarse location of who's listening, shown on the page)?" "$( [ "$(get presence false)" = true ] && echo y || echo n)"; then put presence true; else put presence false; fi
  note "Shazam recognition is opt-in, uses an unofficial API (personal use), and isn't built into this version yet."
  if yesno "Plan on Shazam (records it in your config for when it lands)?" "$(get recognizers '[]' | grep -q shazam && echo y || echo n)"; then
    put recognizers '["shazam"]'
    ask x "Add records automatically when Shazam names 3+ songs of an album in order? never / handful / whole_side" "$(get commit_rule never)"
    case $x in never|handful|whole_side) put commit_rule "$x" ;; *) put commit_rule never ;; esac
  else put recognizers '[]'; put commit_rule never; fi
  done_step features
}

step_outputs() {
  say "Event outputs (optional, off by default)"
  note "Needlestack needs no broker. These copy its events (now playing, plays, questions) to other systems."
  note "Setup records them in your config; the components that send them (ha, mqtt, outputs) are started by hand: docs/ha.md, docs/mqtt.md, docs/outputs.md."
  note "Give Needlestack its own credentials here: a broker user and webhooks made for it, not ones in use elsewhere."
  if ! yesno "Publish events?" "$( [ "$(get events false)" = true ] && echo y || echo n)"; then
    put events false; done_step outputs; return 0
  fi
  put events true
  local cur host port user prefix pw why
  cur=$(get mqtt "")
  if yesno "To an MQTT broker?" "$( [ -n "$cur" ] && echo y || echo n)"; then
    note "On the broker, add a user just for Needlestack that may publish under one prefix (e.g. needlestack/#):"
    note "  Mosquitto:      sudo mosquitto_passwd /etc/mosquitto/passwd needlestack   (then restart mosquitto)"
    note "  EMQX:           dashboard -> Access Control -> Authentication -> Built-in database -> Users -> Add"
    note "  Home Assistant's Mosquitto add-on: Settings -> Add-ons -> Mosquitto broker -> Configuration -> logins"
    ask host "Broker host" "$(get mqtt_host "")"
    ask port "Port" "$(get mqtt_port 1883)"
    ask user "User name" "$(get mqtt_user needlestack)"
    ask prefix "Topic prefix" "$(get mqtt_prefix needlestack)"
    [ -n "$(secret_get NEEDLESTACK_MQTT_PASSWORD)" ] && note "a password is set; press Enter to keep it"
    ask_secret pw "Password"
    [ -z "$pw" ] && pw=$(secret_get NEEDLESTACK_MQTT_PASSWORD)
    if [ -z "$host" ]; then warn "no broker host: MQTT left as it was"
    elif [ "${NEEDLESTACK_SETUP_OFFLINE:-0}" != 1 ] && ! why=$(printf '%s\n' "$pw" | helper mqtt-check "$host" "$port" "$user" 2>&1); then
      warn "the broker said: $why. Not saved."
    else
      put mqtt_host "$host"; put mqtt_port "$port"; put mqtt_user "$user"; put mqtt_prefix "$prefix"
      put mqtt "mqtt://$user@$host:$port/$prefix"; secret_set NEEDLESTACK_MQTT_PASSWORD "$pw"
      note "saved: logged in as $user (nothing was published)"
    fi
  else
    put mqtt ""; secret_set NEEDLESTACK_MQTT_PASSWORD ""
  fi
  local n i url
  n=$(get webhooks 0)
  note "Webhooks get each event as a JSON POST. Their URLs usually contain the secret, so they're kept in secrets.env."
  note "  Home Assistant: Settings -> Automations -> Create -> trigger 'Webhook' -> copy the URL it shows"
  note "                  (http://<home-assistant>:8123/api/webhook/<id>; leave 'Only accessible from the local network' on)"
  note "  Anything else that accepts a JSON POST works the same way."
  [ "$n" -gt 0 ] && note "$n webhook(s) set. Enter adds none, 'clear' removes them all."
  while :; do
    ask_secret url "Webhook URL (Enter when done)"
    [ -z "$url" ] && break
    if [ "$url" = clear ]; then
      for i in $(seq 1 "$n"); do secret_set "NEEDLESTACK_WEBHOOK_$i" ""; done; n=0; note "removed"; continue
    fi
    if helper webhook-ok "$url"; then n=$((n + 1)); secret_set "NEEDLESTACK_WEBHOOK_$n" "$url"; note "added (#$n; nothing sent to it)"
    else warn "that isn't an http(s) URL"; fi
  done
  put webhooks "$n"
  done_step outputs
}

step_relay() {
  say "Relay to an external Icecast server (optional, off by default)"
  note "While a record plays, the turntable is also streamed to a mount on someone's Icecast server (a shared"
  note "station, a friend's radio). Ask its operator for a source user, password and mount made for you."
  note "If the server falls back from a live mount to yours, name the live one: it takes precedence."
  note "Setup saves the relay in your config; the relay component runs it (docs/relay.md), switched off until you turn it on."
  local cur host port mount user prec fmt pw
  cur=$(get relay_url "")
  if ! yesno "Relay on?" "$( [ "$(get relay false)" = true ] && echo y || echo n)"; then
    put relay false; [ -n "$cur" ] && note "off (settings kept: ./setup.sh relay turns it back on)"; done_step relay; return 0
  fi
  ask host "Server host" "$(get relay_host "")"
  ask port "Port" "$(get relay_port 8000)"
  ask mount "Mount" "$(get relay_mount /needlestack)"
  ask user "Source user" "$(get relay_user source)"
  ask prec "Mount that takes precedence over yours (Enter for none)" "$(get relay_precedence "")"
  ask fmt "Format: mp3 (as is) or ogg" "$(get relay_format mp3)"
  [ -n "$(secret_get NEEDLESTACK_RELAY_PASSWORD)" ] && note "a password is set; press Enter to keep it"
  ask_secret pw "Source password"
  [ -z "$pw" ] && pw=$(secret_get NEEDLESTACK_RELAY_PASSWORD)
  case $mount in /*) ;; *) mount="/$mount" ;; esac
  case $prec in ""|/*) ;; *) prec="/$prec" ;; esac
  case $fmt in mp3|ogg) ;; *) fmt=mp3 ;; esac
  if [ -z "$host" ] || [ -z "$pw" ]; then warn "needs a host and a password: relay left as it was"; return 0; fi
  note "not test-connected: a source connection would go on air on that mount."
  put relay_host "$host"; put relay_port "$port"; put relay_mount "$mount"; put relay_user "$user"
  put relay_precedence "$prec"; put relay_format "$fmt"; put relay_url "icecast://$user@$host:$port$mount"; put relay true
  secret_set NEEDLESTACK_RELAY_PASSWORD "$pw"
  note "saved: $user@$host:$port$mount${prec:+ ($prec takes precedence)}"
  done_step relay
}

write_config() {
  helper render "$STATE" "$DATA" > "$TOML.new"
  if [ -x "$VENV/bin/python" ]; then                       # full contract check once installed
    NEEDLESTACK_CONFIG="$TOML.new" "$VENV/bin/python" -c 'import os, needlestack.contracts as vc; vc.load_config(os.environ["NEEDLESTACK_CONFIG"])'
  fi
  mv "$TOML.new" "$TOML"
  note "config: $TOML"
}

unit() {  # unit NAME MODULE PORT
  cat <<U
[Unit]
Description=Needlestack $1
After=network-online.target
Wants=network-online.target

[Service]
User=$(id -un)
EnvironmentFile=$SECRETS
Environment=NEEDLESTACK_CONFIG=$TOML
ExecStart=$VENV/bin/python -m $2 --listen 0.0.0.0:$3
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
U
}

step_services() {
  say "Services (start at boot)"
  ensure_token
  write_config
  local name mod port
  for spec in "web-api needlestack.webapi.server 8080" "catalog needlestack.catalog.server 8081"; do
    set -- $spec; name=$1; mod=$2; port=$3
    unit "$name" "$mod" "$port" > "$CONF/needlestack-$name.service"
    if [ $DRY -eq 1 ]; then note "[dry-run] would install $CONF/needlestack-$name.service and start it"
    else
      run_root install -m 644 "$CONF/needlestack-$name.service" "/etc/systemd/system/needlestack-$name.service"
    fi
  done
  run_root systemctl daemon-reload
  run_root systemctl enable --now needlestack-web-api.service needlestack-catalog.service
  run_root systemctl restart needlestack-web-api.service needlestack-catalog.service
  note "setup installs web-api and catalog; capture, the fingerprint store and the identifier are set up by hand"
  note "(docs/identifier.md, docs/prints.md); your audio input is saved for them."
  done_step services
}

step_status() {
  say "Status"
  local ok=1 s
  for spec in "web-api http://127.0.0.1:8080/health" "catalog http://127.0.0.1:8081/catalog.json"; do
    set -- $spec
    if [ $DRY -eq 1 ]; then s="not checked (dry run)"
    else
      s=down
      for _ in 1 2 3 4 5 6 7 8 9 10; do helper health "$2" && { s=up; break; }; sleep 1; done
    fi
    [ "$s" = up ] || [ $DRY -eq 1 ] || ok=0
    note "$1: $s"
  done
  note "audio input: $(get audio_device default) at $(get sample_rate 44100) Hz"
  note "details from: $(get lookups '["musicbrainz"]'), covers from: $(get artwork '["musicbrainz"]')"
  note "credentials (all in $SECRETS, mode 600, made for this install):"
  note "  admin token: $([ -n "$(secret_get NEEDLESTACK_ADMIN_TOKEN)" ] && echo "generated here" || echo "not yet (services step)")"
  note "  Discogs:     $([ -n "$(secret_get NEEDLESTACK_DISCOGS_TOKEN)" ] && echo "token set ($(get discogs_user '?'))" || echo "none  (./setup.sh discogs)")"
  if [ "$(get events false)" = true ]; then
    note "  MQTT:        $([ -n "$(get mqtt "")" ] && echo "$(get mqtt_user) at $(get mqtt_host):$(get mqtt_port)" || echo "off")"
    note "  webhooks:    $(get webhooks 0)"
  else note "  outputs:     off  (./setup.sh outputs)"; fi
  note "  relay:       $([ "$(get relay false)" = true ] && echo "on: $(get relay_url)" || echo "off  (./setup.sh relay)")"
  python3 - "$RESULT" "$ok" "$DRY" "$TOML" <<'P'
import json, sys, datetime
path, ok, dry, toml = sys.argv[1], sys.argv[2] == "1", sys.argv[3] == "1", sys.argv[4]
json.dump({"finished": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
           "ok": ok, "dry_run": dry, "config": toml,
           "web_api": "http://127.0.0.1:8080", "catalog": "http://127.0.0.1:8081"}, open(path, "w"), indent=1)
P
  if [ $ok -eq 1 ]; then
    say "Done."
    note "Add records:   needlestack add https://musicbrainz.org/release-group/...   or   needlestack add \"Artist\" \"Album\""
    [ -n "$(get discogs_user '')" ] && note "Import:        needlestack import discogs $(get discogs_user)"
    note "Your catalog:  http://$(hostname -I 2>/dev/null | awk '{print $1}'):8081/catalog.json"
    note "Change something later: ./setup.sh audio | discogs | outputs | relay | catalog | features | site"
  else
    warn "something isn't running: journalctl -u needlestack-web-api -u needlestack-catalog -n 50"
    return 1
  fi
}

# ---------------------------------------------------------------- main

mkdir -p "$CONF"
[ -f "$STATE" ] && note "using your earlier answers from $STATE"
for s in "${STEPS[@]}"; do
  case $s in
    all) step_preflight; step_install; step_site; step_audio; step_catalog; step_features; step_outputs; step_relay; step_services; step_status ;;
    install) step_preflight; step_install ;;
    site|audio|catalog|discogs|features|outputs|relay)
      "step_$s"
      if [ -n "$(get done_services "")" ]; then step_services; step_status; else write_config; fi ;;
    services) step_services; step_status ;;
    status) step_status ;;
  esac
done
