"""Helpers for setup.sh (stdlib only: they run before the venv exists).

    python3 -m needlestack.setup state  FILE get KEY [DEFAULT] | set KEY VALUE | unset KEY | dump
    python3 -m needlestack.setup audio-devices            # `arecord -l` on stdin -> JSON list of inputs
    python3 -m needlestack.setup level WAV                 # peak / RMS / verdict of a test recording
    python3 -m needlestack.setup render STATE DATA_DIR     # state -> needlestack.toml (stdout)
    python3 -m needlestack.setup discogs-check TOKEN       # the Discogs username a token belongs to
    python3 -m needlestack.setup mqtt-check HOST PORT USER  # log in to a broker (password on stdin); publishes nothing
    python3 -m needlestack.setup webhook-ok URL            # 0 if URL looks like a webhook (nothing is sent to it)
    python3 -m needlestack.setup health URL                # 0 if a component answers"""
from __future__ import annotations

import array
import json
import math
import os
import re
import socket
import struct
import sys
import urllib.parse
import tempfile
import urllib.request
import wave
from pathlib import Path

# ---------- state: a small JSON object, written atomically ----------


def state_load(path):
    p = Path(path)
    return json.loads(p.read_text()) if p.is_file() and p.stat().st_size else {}


def state_save(path, st):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".state.")
    with os.fdopen(fd, "w") as f:
        json.dump(st, f, indent=1, sort_keys=True)
    os.replace(tmp, p)


# ---------- audio inputs ----------

CARD = re.compile(r"^card (\d+): (\S+) \[(.*?)\], device (\d+): (.*?) \[(.*?)\]")


def audio_devices(arecord_l):
    """`arecord -l` -> [{"device": "plughw:CARD=Device,DEV=0", "card": "Device", "name": ..., "usb": bool}], USB first.
    plughw (not hw) so ALSA converts the rate/format for us; CARD=<id> survives cards being renumbered at boot."""
    out = []
    for line in arecord_l.splitlines():
        m = CARD.match(line.strip())
        if m:
            num, cid, cname, dev, dname, dlong = m.groups()
            out.append({"device": f"plughw:CARD={cid},DEV={dev}", "card": cid, "number": int(num),
                        "name": f"{cname} - {dlong}" if dlong and dlong != cname else cname,
                        "usb": "usb" in f"{cname} {dname} {dlong}".lower()})
    return sorted(out, key=lambda d: (not d["usb"], d["number"]))


def level(path):
    """Peak and RMS (dBFS) of a 16-bit WAV, and what they mean for a turntable input."""
    with wave.open(str(path)) as w:
        if w.getsampwidth() != 2:
            raise ValueError("expected 16-bit audio")
        a = array.array("h", w.readframes(w.getnframes()))
    if sys.byteorder == "big":
        a.byteswap()
    if not a:
        return {"peak_db": -120.0, "rms_db": -120.0, "verdict": "silent", "advice": "nothing was recorded"}
    peak = max(abs(x) for x in a) / 32768
    rms = math.sqrt(sum(x * x for x in a) / len(a)) / 32768
    db = lambda v: round(20 * math.log10(v), 1) if v > 0 else -120.0
    p, r = db(peak), db(rms)
    if p > -0.5:
        v, adv = "clipping", "too loud: turn the input gain down (alsamixer, or the interface's knob) and test again"
    elif r < -55:
        v, adv = "silent", "no signal: is a record playing, the right input chosen, the gain up (alsamixer, F4 for capture)?"
    elif r < -35:
        v, adv = "quiet", "very quiet: raise the input gain if you can; quiet passages may be taken for gaps between tracks"
    else:
        v, adv = "ok", "good level"
    return {"peak_db": p, "rms_db": r, "verdict": v, "advice": adv}


# ---------- config ----------

def _toml_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    return json.dumps(v, ensure_ascii=False)          # a JSON string is a valid TOML basic string


def to_toml(cfg, header=""):
    lines = [header.rstrip()] if header else []
    def table(name, body):
        nonlocal lines
        flat = {k: v for k, v in body.items() if not isinstance(v, dict)}
        if flat or not body:
            lines += ["", f"[{name}]"] + [f"{k} = {_toml_value(v)}" for k, v in flat.items()]
        for k, v in body.items():
            if isinstance(v, dict):
                table(f"{name}.{k}", v)
    for section, body in cfg.items():
        table(section, body)
    return "\n".join(lines).lstrip("\n") + "\n"


def config_from_state(st, data_dir):
    """The single-host install: every component on this machine, data under data_dir. Only what the user chose
    (or the paths) is written; everything else keeps the documented defaults."""
    d = Path(data_dir)
    cfg = {
        "site": {"title": st.get("site_title", "Now spinning"), "timezone": st.get("timezone", "UTC")},
        "urls": {"web_api": "http://127.0.0.1:8080", "catalog": "http://127.0.0.1:8081",
                 "identifier": "http://127.0.0.1:8082", "prints": "http://127.0.0.1:8087", "stream": "http://127.0.0.1:8000/live.mp3"},
        "capture": {"device": st.get("audio_device", "default"), "sample_rate": int(st.get("sample_rate", 44100))},
        "catalog": {"db": str(d / "catalog.sqlite3"), "covers": str(d / "covers"),
                    "lookups": st.get("lookups", ["musicbrainz"]), "artwork": st.get("artwork", ["musicbrainz"]),
                    "commit_rule": st.get("commit_rule", "never")},
        "prints": {"data": str(d / "prints")},
        "web_api": {"db": str(d / "events.sqlite3"), "requests": bool(st.get("requests", False))},
        "public": {"presence": bool(st.get("presence", False)), "data": str(d / "public")},
    }
    if st.get("contact"):
        cfg["catalog"]["contact"] = st["contact"]
    if st.get("recognizers"):
        cfg["identifier"] = {"recognizers": st["recognizers"]}
    if st.get("relay_url"):                             # kept when switched off, so `./setup.sh relay` is a toggle
        cfg.setdefault("outputs", {})["relay"] = {"enabled": bool(st.get("relay")), "url": st["relay_url"],
                                                  "format": st.get("relay_format", "mp3"),
                                                  "precedence": st.get("relay_precedence", "")}
    if st.get("events"):                                # values that are credentials stay in secrets.env
        n = int(st.get("webhooks", 0))
        cfg.setdefault("outputs", {})["events"] = {"enabled": True, "mqtt": st.get("mqtt", ""),
                                 "webhooks": [f"env:NEEDLESTACK_WEBHOOK_{i}" for i in range(1, n + 1)]}
    return cfg


def render(state_path, data_dir):
    st = state_load(state_path)
    cfg = config_from_state(st, data_dir)
    try:                                                # validate when the venv's dependencies are importable
        import needlestack.contracts as vc
        vc.load_config(cfg)
    except ImportError:
        pass
    return to_toml(cfg, "# needlestack.toml - written by setup.sh from your answers (setup.state).\n"
                        "# Re-run ./setup.sh to change it; edits here are overwritten. Secrets live in secrets.env.")


# ---------- checks that reach out ----------

def discogs_check(token, contact="https://github.com/se7enmilgram/needlestack"):
    req = urllib.request.Request("https://api.discogs.com/oauth/identity",
                                 headers={"Authorization": f"Discogs token={token}",
                                          "User-Agent": f"Needlestack-setup ( {contact} )"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())["username"]


MQTT_REFUSED = {1: "the broker doesn't speak MQTT 3.1.1", 2: "client id refused", 3: "broker unavailable",
                4: "wrong user name or password", 5: "not authorised"}


def mqtt_check(host, port, user, password, timeout=10):
    """Log in with an MQTT 3.1.1 CONNECT and disconnect: proves the credentials without publishing anything.
    Returns None when accepted, else the reason."""
    def s(b):
        return struct.pack(">H", len(b)) + b
    body = s(b"MQTT") + bytes([4, 0xC2]) + struct.pack(">H", 30) + s(b"needlestack-setup") + s(user.encode()) + s(password.encode())
    pkt, n = bytearray([0x10]), len(body)
    while True:                                         # remaining-length varint
        b, n = n % 128, n // 128
        pkt.append(b | (0x80 if n else 0))
        if not n:
            break
    with socket.create_connection((host, int(port)), timeout=timeout) as c:
        c.sendall(bytes(pkt) + body)
        ack = b""
        while len(ack) < 4:
            chunk = c.recv(4 - len(ack))
            if not chunk:
                return "the connection was closed (wrong port, or not an MQTT broker?)"
            ack += chunk
        if ack[0] != 0x20:
            return "not an MQTT broker"
        if ack[3]:
            return MQTT_REFUSED.get(ack[3], f"refused (code {ack[3]})")
        c.sendall(b"\xe0\x00")                         # DISCONNECT
    return None


def webhook_ok(url):
    u = urllib.parse.urlsplit(url)
    return u.scheme in ("http", "https") and bool(u.hostname) and not any(c.isspace() for c in url)


def health(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.status == 200


def main(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    cmd = a.pop(0) if a else ""
    if cmd == "state":
        path, op = a[0], a[1]
        st = state_load(path)
        if op == "get":
            v = st.get(a[2], a[3] if len(a) > 3 else "")
            print(json.dumps(v) if isinstance(v, (list, bool)) else v)
        elif op == "set":
            k, v = a[2], a[3]
            try:
                v = json.loads(v) if v[:1] in "[{" or v in ("true", "false") else v
            except ValueError:
                pass
            st[k] = v
            state_save(path, st)
        elif op == "unset":
            st.pop(a[2], None)
            state_save(path, st)
        elif op == "dump":
            print(json.dumps(st, indent=1, sort_keys=True))
        return 0
    if cmd == "audio-devices":
        print(json.dumps(audio_devices(sys.stdin.read())))
        return 0
    if cmd == "level":
        r = level(a[0])
        print(json.dumps(r) if "--json" in a else f"peak {r['peak_db']} dBFS, average {r['rms_db']} dBFS: {r['advice']}")
        return 0
    if cmd == "audio-menu":                         # audio-menu CURRENT  (arecord -l on stdin)
        devs = audio_devices(sys.stdin.read())
        for i, d in enumerate(devs, 1):
            print(f"  {i}) {d['name']}  ({d['device']}){'  USB' if d['usb'] else ''}")
        cur = a[0] if a else ""
        print(f"DEFAULT={next((i for i, d in enumerate(devs, 1) if d['device'] == cur), 1)}", file=sys.stderr)
        return 0 if devs else 3
    if cmd == "audio-pick":                         # audio-pick N  (arecord -l on stdin) -> device or exit 1
        devs = audio_devices(sys.stdin.read())
        try:
            i = int(a[0])
        except ValueError:
            return 1
        if not 1 <= i <= len(devs):
            return 1
        print(devs[i - 1]["device"])
        return 0
    if cmd == "sources":                            # sources "musicbrainz, Apple" -> ["musicbrainz", "apple"]
        ok = ["musicbrainz", "discogs", "apple", "wikipedia"]
        xs = [x.strip().lower() for x in a[0].split(",") if x.strip()]
        print(json.dumps([x for x in dict.fromkeys(xs) if x in ok] or ["musicbrainz"]))
        return 0
    if cmd == "sources-text":                       # ["musicbrainz", "apple"] -> musicbrainz, apple
        print(", ".join(json.loads(a[0] or "[]")))
        return 0
    if cmd == "append":                             # append JSON_LIST ITEM
        xs = json.loads(a[0] or "[]")
        print(json.dumps(xs + ([a[1]] if a[1] not in xs else [])))
        return 0
    if cmd == "render":
        sys.stdout.write(render(a[0], a[1]))
        return 0
    if cmd == "discogs-check":
        try:
            print(discogs_check(a[0], *a[1:2]))
            return 0
        except Exception as e:
            print(f"Discogs refused the token ({e})", file=sys.stderr)
            return 1
    if cmd == "mqtt-check":                         # mqtt-check HOST PORT USER  (password on stdin)
        try:
            why = mqtt_check(a[0], a[1], a[2], sys.stdin.readline().rstrip("\n"))
        except (OSError, ValueError) as e:
            why = f"can't reach {a[0]}:{a[1]} ({e})"
        if why:
            print(why, file=sys.stderr)
            return 1
        return 0
    if cmd == "webhook-ok":
        return 0 if webhook_ok(a[0]) else 1
    if cmd == "health":
        try:
            return 0 if health(a[0]) else 1
        except Exception:
            return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
