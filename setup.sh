#!/usr/bin/env bash
# Needlestack setup. This script checks the machine and installs Needlestack into a venv, then runs the wizard
# (`needlestack setup`), which asks what each component on this machine needs (docs/setup.md).
#
#   ./setup.sh                     everything for this machine; re-running keeps your answers as the defaults
#   ./setup.sh catalog relay ...   only these components (each is added to this machine if it wasn't)
#   ./setup.sh --role turntable    this machine's role again: single (everything here), turntable, or server
#   ./setup.sh --status            what runs here, whether it answers, which secrets are set
#   ./setup.sh --list              every component and its roles
#
#   --yes       accept the current/default answer to every question
#   --dry-run   change nothing outside ~/.config/needlestack and the venv: print the sudo / systemd steps instead
#   --answers FILE   answers by id, e.g. examples/minimal-offline.answers.toml (docs/minimal.md)
#   --offline   reach nothing outside this machine (apt only from its cache; pip only from --wheels; Olaf from --olaf-src)
#   --wheels DIR     pip installs from these wheels only (pip download on a connected machine, docs/minimal.md)
#   --olaf-src DIR   a copy of Olaf's git repository to build from instead of GitHub
#
# What it keeps (re-run safe): ~/.config/needlestack/{needlestack.toml, secrets.env, setup.state, units/}
# and data in ~/.local/share/needlestack. needlestack.toml is edited in place: your own edits stay.
set -euo pipefail

REPO=$(cd "$(dirname "$0")" && pwd)
CONF=${NEEDLESTACK_CONF_DIR:-$HOME/.config/needlestack}
VENV=${NEEDLESTACK_VENV:-$REPO/.venv}
YES=0
DRY=0
OFFLINE=${NEEDLESTACK_SETUP_OFFLINE:-0}
WHEELS=${NEEDLESTACK_WHEELS:-}
prev=
for arg in "$@"; do
  case $prev in
    --wheels) WHEELS=$arg ;;
  esac
  case $arg in
    --yes|-y) YES=1 ;;
    --dry-run) DRY=1 ;;
    --offline) OFFLINE=1 ;;
    --wheels=*) WHEELS=${arg#--wheels=} ;;
    -h|--help) sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  esac
  prev=$arg
done
[ -n "$WHEELS" ] && WHEELS=$(cd "$WHEELS" 2>/dev/null && pwd || echo "$WHEELS")
PIP_INDEX=()
[ -n "$WHEELS" ] && PIP_INDEX=(--no-index --find-links "$WHEELS")

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
note() { printf '  %s\n' "$*"; }
warn() { printf '  \033[33m! %s\033[0m\n' "$*"; }
run_root() {
  if [ $DRY -eq 1 ]; then note "[dry-run] sudo $*"
  elif [ "$(id -u)" -eq 0 ]; then "$@"
  else sudo "$@"; fi
}

say "Checking this machine"
missing=()
command -v python3 >/dev/null || missing+=(python3)
if command -v python3 >/dev/null; then
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { warn "Python 3.11 or newer is needed ($(python3 -V))"; exit 1; }
  python3 -c 'import venv, ensurepip' 2>/dev/null || missing+=(python3-venv)
fi
command -v git >/dev/null || missing+=(git)
note "$(uname -sm), $(. /etc/os-release 2>/dev/null && echo "$PRETTY_NAME"), $(python3 -V 2>/dev/null)"
grep -qi raspberry /proc/device-tree/model 2>/dev/null && note "$(tr -d '\0' < /proc/device-tree/model)"
if [ ${#missing[@]} -gt 0 ]; then
  note "needed: ${missing[*]}"
  [ "$OFFLINE" = 1 ] && { warn "offline: install ${missing[*]} first (docs/minimal.md lists every package)"; exit 1; }
  a=y
  if [ $YES -eq 0 ]; then printf '  Install them with apt? (y/n) [y]: '; IFS= read -r a || true; a=${a:-y}; fi
  case $a in y|Y|yes) run_root apt-get update -q; run_root apt-get install -y -q "${missing[@]}" ;;
    *) warn "can't continue without ${missing[*]}"; exit 1 ;; esac
fi
mkdir -p "$CONF"

# Install (again) when the venv is new or pyproject.toml changed since the last install.
STAMP=$VENV/.needlestack-installed
if [ "${NEEDLESTACK_SETUP_NO_INSTALL:-0}" != 1 ] && { [ ! -f "$STAMP" ] || [ "$REPO/pyproject.toml" -nt "$STAMP" ]; }; then
  say "Installing Needlestack into $VENV"
  [ -x "$VENV/bin/python" ] || python3 -m venv "$VENV"
  if [ "$OFFLINE" = 1 ] && [ -z "$WHEELS" ]; then
    # Offline with no wheelhouse pip has nothing to install from: go on only if Needlestack already runs in the venv.
    if "$VENV/bin/python" -c 'import needlestack, jsonschema, referencing, tomlkit' 2>/dev/null; then
      note "offline and no --wheels: keeping what's installed in $VENV (nothing new can be installed)"
    else
      warn "offline, and Needlestack isn't installed in $VENV: give setup a wheelhouse (--wheels DIR, docs/minimal.md)"
      exit 1
    fi
  else
    if [ -z "$WHEELS" ]; then "$VENV/bin/pip" install -q --upgrade pip >/dev/null 2>&1 || true; fi
    "$VENV/bin/pip" install -q ${PIP_INDEX[@]+"${PIP_INDEX[@]}"} -e "$REPO"
    touch "$STAMP"
  fi
fi

mkdir -p "$HOME/.local/bin"
cat > "$HOME/.local/bin/needlestack" <<W
#!/bin/sh
# needlestack CLI with this install's config and admin token (written by setup.sh). The CLI reads secrets.env
# itself (NEEDLESTACK_ENV_FILE, by systemd's rules): a shell never sources it.
NEEDLESTACK_ENV_FILE="$CONF/secrets.env" NEEDLESTACK_REPO="$REPO" NEEDLESTACK_VENV="$VENV" NEEDLESTACK_CONF_DIR="$CONF" NEEDLESTACK_CONFIG="$CONF/needlestack.toml" exec "$VENV/bin/needlestack" "\$@"
W
chmod +x "$HOME/.local/bin/needlestack"
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) warn "add ~/.local/bin to your PATH (most shells do on next login)";; esac

[ "$OFFLINE" = 1 ] && export NEEDLESTACK_SETUP_OFFLINE=1
[ -n "$WHEELS" ] && export NEEDLESTACK_WHEELS="$WHEELS"
NEEDLESTACK_REPO="$REPO" NEEDLESTACK_VENV="$VENV" NEEDLESTACK_CONF_DIR="$CONF" NEEDLESTACK_CONFIG="$CONF/needlestack.toml" \
  exec "$VENV/bin/python" -m needlestack.setup "$@"
