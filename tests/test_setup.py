"""needlestack setup (decision 101): the manifests' contract, the checks, and the wizard end to end (dry runs)."""
import importlib.util
import io
import json
import math
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import wave
from pathlib import Path

import pytest

import needlestack.contracts as vc
from needlestack import setup as S
from needlestack.archive import setup_checks as audio
from needlestack.catalog import setup_checks as catalog_checks
from needlestack.identifier import setup_checks as olaf
from needlestack.intake import setup_checks as reader
from needlestack.mqtt import setup_checks as mq
from needlestack.setup import checks as common
from needlestack.setup import wizard as W

ROOT = Path(__file__).resolve().parents[1]
NOT_INSTALLED = W.not_installed
MANIFESTS = S.manifests()
ASKS = [(c["name"], a) for c in MANIFESTS for a in c.get("ask", [])]
ARECORD_L = """**** List of CAPTURE Hardware Devices ****
card 0: Headphones [bcm2835 Headphones], device 0: bcm2835 Headphones [bcm2835 Headphones]
  Subdevices: 8/8
card 2: Device [USB Audio Device], device 0: USB Audio [USB Audio]
  Subdevices: 1/1
card 3: CODEC [USB AUDIO  CODEC], device 0: USB Audio [USB Audio]
"""
# What `arecord --dump-hw-params` says of a USB card that takes only 48 kHz, 24-bit (the K.O.-SIDEKICK kind).
HW_48K_24 = """HW Params of device "hw:CARD=Device,DEV=0":
--------------------
ACCESS:  MMAP_INTERLEAVED RW_INTERLEAVED
FORMAT:  S24_3LE
SUBFORMAT:  STD
SAMPLE_BITS: 24
FRAME_BITS: 48
CHANNELS: 2
RATE: 48000
PERIOD_TIME: (666 2730667)
--------------------
arecord: set_params:1343: Sample format non available
"""


def tone(path, amp, seconds=1.0, rate=44100):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<hh", v, v) for v in
                               (int(amp * 32767 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(int(rate * seconds)))))
    return path


# ---------- the manifests' contract ----------

def test_every_component_is_described_once_and_in_order():
    names = [c["name"] for c in MANIFESTS]
    assert len(names) == len(set(names))
    assert set(names) <= set(S.ORDER), "add new components to setup.ORDER"


def test_every_server_has_a_manifest():
    """A module that serves --listen (or the panel's listen key) is something setup must be able to run."""
    run = {c["run"]["module"] for c in MANIFESTS if c.get("run")}
    servers = set()
    for p in (ROOT / "src/needlestack").rglob("*.py"):
        text = p.read_text()
        if 'add_argument("--listen"' in text and "def main" in text:
            mod = ".".join(p.relative_to(ROOT / "src").with_suffix("").parts)
            servers.add(mod.removesuffix(".__main__"))
    servers.add("needlestack.panel")
    assert servers - run == set()
    assert {m for m in run if importlib.util.find_spec(m) is None} == set()


@pytest.mark.parametrize("comp,ask", ASKS, ids=[f"{c}:{a.get('key') or a['env']}" for c, a in ASKS])
def test_every_question_is_about_a_real_key_and_its_hooks_exist(comp, ask):
    if ask.get("key"):
        sch = S.key_schema(ask["key"])
        if ask["kind"] in ("choice", "ordered"):
            assert ask.get("choices") or S.enum_of(sch), "a choice needs the schema's enum or choices"
        if ask["kind"] in ("ordered", "list", "secret-list"):
            assert sch.get("type") == "array"
        if ask["kind"] == "bool":
            assert sch.get("type") == "boolean"
    for hook in ("check", "options", "suggest"):
        if ask.get(hook):
            assert callable(S.resolve(ask[hook]))
    if ask.get("when"):
        for k in S.when_keys(ask["when"]):
            S.key_schema(k)


def test_component_fields_name_real_things():
    urls = set(S.key_schema("urls")["properties"])
    names = {c["name"] for c in MANIFESTS}
    for c in MANIFESTS:
        if c.get("section"):
            S.key_schema(c["section"])
        if c.get("enable"):
            assert S.key_schema(c["enable"])["type"] == "boolean"
        assert c.get("url", "web_api") in urls and set(c.get("needs", [])) <= urls, c["name"]
        assert {a for a in (c.get("run") or {}).get("after", []) if "." not in a} <= names
        for t in c.get("test", []):
            assert callable(S.resolve(t["run"]))
        for a in (c.get("run") or {}).get("args", []):
            for m in re.findall(r"\{cfg:([a-z_.]+)\}", a):
                S.key_schema(m)


def test_ports_are_unique():
    ports = [c["run"]["port"] for c in MANIFESTS if c.get("run")]
    assert len(ports) == len(set(ports))            # compose.yml is checked against the manifests in test_compose.py


def test_manifests_ship_with_the_package():
    text = (ROOT / "pyproject.toml").read_text()
    assert '"*/setup.toml"' in text


# ---------- when ----------

@pytest.mark.parametrize("expr,want", [
    ("'discogs' in catalog.lookups", True), ("'apple' in catalog.lookups", False),
    ("identifier.recognizers", False), ("not identifier.recognizers", True),
    ("relay.format == 'mp3' and relay.target != ''", False), ("relay.format == 'ogg' or relay.retry_s > 10", True)])
def test_when(expr, want):
    cfg = vc.load_config({"catalog": {"lookups": ["musicbrainz", "discogs"]}})
    assert S.when(expr, lambda k: S.get(cfg, k)) is want


@pytest.mark.parametrize("expr", ["__import__('os')", "catalog.lookups.pop()", "[x for x in catalog.lookups]", "a if b else c"])
def test_when_refuses_anything_but_comparisons(expr):
    with pytest.raises(ValueError):
        S.parse_when(expr)


def test_when_keys():
    assert S.when_keys("'d' in catalog.lookups or outputs.events.mqtt != ''") == ["catalog.lookups", "outputs.events.mqtt"]


# ---------- checks ----------

def test_audio_devices_usb_first_with_stable_names():
    d = audio.audio_devices(ARECORD_L)
    assert [x["device"] for x in d] == ["plughw:CARD=Device,DEV=0", "plughw:CARD=CODEC,DEV=0", "plughw:CARD=Headphones,DEV=0"]
    assert d[0]["usb"] and not d[-1]["usb"] and d[0]["name"] == "USB Audio Device - USB Audio"
    assert audio.audio_devices("") == []


def test_an_alsa_alias_set_by_hand_stays_on_the_menu():
    ctx = type("C", (), {"get": lambda self, k: "turntable"})()
    opts = audio.inputs(ctx, ARECORD_L)
    assert opts[-1]["value"] == "turntable" and len(opts) == 4


@pytest.mark.parametrize("amp,verdict", [(0.0, "silent"), (0.0005, "silent"), (0.02, "quiet"), (0.3, "ok"), (1.0, "clipping")])
def test_level(tmp_path, amp, verdict):
    assert audio.level(tone(tmp_path / "t.wav", amp))["verdict"] == verdict


def fake_broker(code):
    """One-connection MQTT broker: reads a CONNECT, answers CONNACK with `code` (None = not MQTT)."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    seen = {}

    def serve():
        c, _ = srv.accept()
        with c:
            seen["connect"] = c.recv(4096)
            c.sendall(b"HTTP/1.1 400 Bad\r\n\r\n" if code is None else bytes([0x20, 2, 0, code]))
            c.settimeout(2)
            try:
                seen["after"] = c.recv(4096)
            except OSError:
                seen["after"] = b""
        srv.close()
    t = threading.Thread(target=serve, daemon=True)
    t.start()
    seen["wait"] = lambda: t.join(5)
    return srv.getsockname()[1], seen


def test_mqtt_check_logs_in_and_publishes_nothing():
    port, seen = fake_broker(0)
    assert mq.mqtt_check("127.0.0.1", port, "needlestack", "pw-1") is None
    seen["wait"]()
    assert seen["connect"][0] == 0x10 and b"MQTT\x04" in seen["connect"] and b"pw-1" in seen["connect"]
    assert seen["after"] == b"\xe0\x00"                  # DISCONNECT, never a PUBLISH


@pytest.mark.parametrize("code,why", [(4, "wrong user name or password"), (5, "not authorised"), (None, "not an MQTT broker")])
def test_mqtt_login_check_says_why(code, why):
    port, _ = fake_broker(code)
    ctx = type("C", (), {"get": lambda self, k: f"mqtt://u@127.0.0.1:{port}", "secret": lambda self, n: ""})()
    with pytest.raises(S.SetupCheckFailed, match=why):
        mq.login("p", ctx)


@pytest.mark.parametrize("url,ok", [("mqtt://u@broker.lan:1883/x", True), ("", True), ("env:NEEDLESTACK_MQTT", True),
                                    ("http://broker", False), ("mqtt://u:pw@broker", False)])
def test_broker_url(url, ok):
    if ok:
        mq.broker_url(url, None)
    else:
        with pytest.raises(S.SetupCheckFailed):
            mq.broker_url(url, None)


@pytest.mark.parametrize("url,ok", [("http://ha.lan:8123/api/webhook/abc", True), ("https://x.example/h", True),
                                    ("ha.lan/api/webhook", False), ("ftp://x/y", False), ("http://", False)])
def test_webhook_url(url, ok):
    if ok:
        assert common.webhook_url(url) == "nothing was sent to it"
    else:
        with pytest.raises(S.SetupCheckFailed):
            common.webhook_url(url)


def test_discogs_identity_names_the_user_and_sends_the_contact():
    seen = {}

    class R(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout):
        seen["ua"], seen["auth"] = req.get_header("User-agent"), req.get_header("Authorization")
        return R(b'{"username": "spinner"}')
    ctx = type("C", (), {"get": lambda self, k: "me@example.org"})()
    assert "discogs spinner" in catalog_checks.discogs_identity("tok", ctx, opener)
    assert "me@example.org" in seen["ua"] and seen["auth"] == "Discogs token=tok"

    def refuse(req, timeout):
        raise OSError("401")
    with pytest.raises(S.SetupCheckFailed, match="refused"):
        catalog_checks.discogs_identity("tok", ctx, refuse)


def test_olaf_dir(tmp_path):
    assert "no Olaf yet" in olaf.olaf_dir("", None)
    with pytest.raises(S.SetupCheckFailed, match="no Olaf build"):
        olaf.olaf_dir(str(tmp_path / "nope"), None)
    (tmp_path / "libolaf.so").write_text("")
    with pytest.raises(S.SetupCheckFailed, match="no Olaf build"):          # both halves, not either
        olaf.olaf_dir(str(tmp_path), None)
    (tmp_path / "olaf_cffi.abi3.so").write_text("")
    (tmp_path / "COMMIT").write_text("0123456789abcdef\n")
    assert olaf.olaf_dir(str(tmp_path), None) == "Olaf 0123456789ab"


def test_timezone():
    common.timezone("America/Denver", None)
    with pytest.raises(S.SetupCheckFailed):
        common.timezone("Mars/Olympus", None)


# ---------- the wizard (dry runs) ----------

@pytest.fixture
def box(tmp_path, monkeypatch):
    monkeypatch.setattr(audio, "_arecord_l", lambda: ARECORD_L)
    monkeypatch.setattr(audio, "_dump_hw_params", lambda hw: HW_48K_24)       # never the real card
    monkeypatch.setattr(W, "missing_commands", lambda walk, which=None: {})
    monkeypatch.setattr(W, "not_installed", lambda names: [])     # offline with no wheelhouse: as if all installed
    home = tmp_path / "home"
    env = {"HOME": str(home), "NEEDLESTACK_SETUP_OFFLINE": "1", "NEEDLESTACK_VENV": str(tmp_path / "venv"),
           "NEEDLESTACK_ASOUND_CONF": str(tmp_path / "etc-asound.conf")}

    def root_cmd(cmd, dry, io):                                # never sudo: a run that isn't dry only says so
        io.note(f"[{'dry-run' if dry else 'would run'}] sudo {' '.join(cmd)}")
        return 0
    monkeypatch.setattr(W, "_root_cmd", root_cmd)

    def run(*args, answers=None, lines="", dry=True):
        f = tmp_path / "answers.json"
        f.write_text(json.dumps(answers or {}))
        out = io.StringIO()
        code = W.main([*(["--dry-run"] if dry else []), "--answers", str(f), *args], inp=io.StringIO(lines), out=out, env=env)
        run.out = out.getvalue()
        return code
    run.env = env
    run.conf = home / ".config/needlestack"
    run.toml = run.conf / "needlestack.toml"
    run.cfg = lambda: vc.load_config(str(run.toml))
    run.secrets = lambda: (run.conf / "secrets.env").read_text()
    return run


SINGLE = {"role": "single", "site.title": "Our Records", "site.timezone": "America/Denver", "capture.device": "1",
          "catalog.lookups": "musicbrainz, discogs", "NEEDLESTACK_DISCOGS_TOKEN": "tok-s3cret",
          "component:relay": True, "relay.target": "icecast://dj@radio.example.org:8000/autoplay",
          "NEEDLESTACK_RELAY_PASSWORD": "pw-s3cret", "test:capture.level": False}


def test_walk_through_a_one_machine_install(box):
    assert box(answers=SINGLE) == 0, box.out
    cfg = box.cfg()
    assert cfg["site"]["title"] == "Our Records" and cfg["capture"]["device"] == "turntable"      # shared (decision 108)
    conf = (box.conf / "asound.conf").read_text()
    assert 'pcm "hw:CARD=Device,DEV=0"' in conf and "type dsnoop" in conf and "rate 48000" in conf   # the card's own
    assert "format S24_3LE" in conf and "channels 2" in conf and cfg["capture"]["sample_rate"] == 48000
    assert "etc-asound.conf" in box.out and "install -m 644" in box.out           # installed with the units (dry run)
    assert cfg["catalog"]["lookups"] == ["musicbrainz", "discogs"] and cfg["urls"]["catalog"] == "http://127.0.0.1:8081"
    assert cfg["urls"]["public"] == "http://127.0.0.1:8095" and cfg["urls"]["stream"] == "http://127.0.0.1:8092/stream.mp3"
    assert cfg["catalog"]["db"].startswith(str(box.conf.parent.parent / ".local/share/needlestack"))
    assert cfg["relay"]["target"].endswith("/autoplay") and cfg["relay"]["password"] == "env:NEEDLESTACK_RELAY_PASSWORD"
    secrets = box.secrets()
    assert oct((box.conf / "secrets.env").stat().st_mode)[-3:] == "600"
    assert "NEEDLESTACK_DISCOGS_TOKEN=tok-s3cret" in secrets and "NEEDLESTACK_ADMIN_TOKEN=" in secrets
    for leak in ("tok-s3cret", "pw-s3cret"):
        assert leak not in box.toml.read_text() and leak not in (box.conf / "setup.state").read_text() and leak not in box.out
    state = json.loads((box.conf / "setup.state").read_text())
    assert state["role"] == "single" and "relay" in state["components"] and "panel" not in state["components"]
    unit = (box.conf / "units/needlestack-relay.service").read_text()
    assert f"EnvironmentFile={box.conf}/secrets.env" in unit and "-m needlestack.relay.server --listen 0.0.0.0:8098 --data" in unit
    ident = (box.conf / "units/needlestack-identifier.service").read_text()
    assert "After=network-online.target needlestack-prints.service needlestack-capture.service" in ident
    assert "Nice=5" in ident and "SyslogIdentifier=needlestack-identifier" in ident
    cap = (box.conf / "units/needlestack-capture.service").read_text()
    assert "needlestack.archive.capture --listen 0.0.0.0:8084" in cap and "After=network-online.target sound.target" in cap
    assert "CPUSchedulingPolicy=fifo" in cap                     # decision 107: the encoder never waits
    assert "[dry-run] sudo systemctl enable --now" in box.out


def test_rerun_with_yes_changes_nothing_and_keeps_hand_edits(box):
    box(answers=SINGLE)
    edited = box.toml.read_text() + '\n# my own note\n[hls]\nsegment_s = 6   # longer segments\n'
    box.toml.write_text(edited)
    secrets = box.secrets()
    assert box("--yes") == 0, box.out
    assert box.toml.read_text() == edited and box.secrets() == secrets
    box("site", answers={"site.title": "Shelf"})
    text = box.toml.read_text()
    assert 'title = "Shelf"' in text and "# my own note" in text and "segment_s = 6   # longer segments" in text


def test_one_component_later_adds_it(box):
    box(answers=SINGLE)
    assert box("mqtt", answers={"mqtt.broker": "mqtt://needlestack@broker.lan:1883", "NEEDLESTACK_MQTT_PASSWORD": "mq"}) == 0
    cfg = box.cfg()
    assert cfg["mqtt"]["enabled"] is True and cfg["mqtt"]["broker"] == "mqtt://needlestack@broker.lan:1883"
    assert "mqtt" in json.loads((box.conf / "setup.state").read_text())["components"]
    assert "not checked (offline)" in box.out and (box.conf / "units/needlestack-mqtt.service").exists()
    assert box("capture", answers={"capture.device": "plughw:CARD=CODEC,DEV=0", "capture.share": False,
                                   "test:capture.level": False}) == 0
    assert box.cfg()["capture"]["device"] == "plughw:CARD=CODEC,DEV=0"          # not shared: the card itself
    assert "catalog:" not in box.out                    # only the component asked for


def test_a_wrong_answer_keeps_the_old_value(box):
    box(answers=SINGLE)
    box("capture", answers={"capture.device": "9", "test:capture.level": False})
    assert "there's no 9" in box.out
    assert box.cfg()["capture"] == {**box.cfg()["capture"], "device": "turntable", "sample_rate": 48000}
    box("console", answers={"console.allow": "loopback, not-a-net"})
    assert "not saved" in box.out and box.cfg()["console"]["allow"] == ["loopback", "private"]
    box("catalog", answers={"catalog.lookups": "musicbrainz, myspace"})
    assert "unknown: myspace" in box.out and box.cfg()["catalog"]["lookups"] == ["musicbrainz", "discogs"]


def test_secrets_are_kept_replaced_and_removed(box):
    box(answers=SINGLE)
    box("catalog", answers={"NEEDLESTACK_DISCOGS_TOKEN": ""})              # Enter keeps it
    assert "tok-s3cret" in box.secrets() and "set (…cret)" in box.out
    box("catalog", answers={"NEEDLESTACK_DISCOGS_TOKEN": "none"})
    assert "DISCOGS" not in box.secrets()
    box("relay", answers={"NEEDLESTACK_RELAY_PASSWORD": "none"})
    assert "RELAY_PASSWORD" not in box.secrets() and box.cfg()["relay"]["password"] == "env:NEEDLESTACK_RELAY_PASSWORD"


def test_a_console_passphrase_needs_12_characters_where_it_is_set(box):
    """Checked when setup asks for it (the login's back-off alone leaves a short one guessable), never at login: a
    short one set earlier is kept by Enter and keeps working."""
    box(answers=SINGLE)
    box("console", answers={"NEEDLESTACK_CONSOLE_PASSPHRASE": "hunter2"})
    assert "not saved" in box.out and "12 or more" in box.out and "CONSOLE_PASSPHRASE" not in box.secrets()
    assert "12 characters or more" in box.out                                 # the prompt says so up front
    box("console", answers={"NEEDLESTACK_CONSOLE_PASSPHRASE": "correct horse battery"})
    assert "correct horse battery" in box.secrets()
    sec = box.secrets().replace("correct horse battery", "short")                # set by hand before the rule
    (box.conf / "secrets.env").write_text(sec)
    box("console", answers={"NEEDLESTACK_CONSOLE_PASSPHRASE": ""})             # Enter keeps it
    assert "short" in box.secrets() and "not saved" not in box.out


def test_webhooks_are_numbered_secrets_and_clear_removes_them(box):
    box(answers=SINGLE)
    box("outputs", answers={"NEEDLESTACK_WEBHOOK_": ["http://ha.lan:8123/api/webhook/hook-s3cret", "not a url"]})
    ev = box.cfg()["outputs"]["events"]
    assert ev["enabled"] is True and ev["webhooks"] == ["env:NEEDLESTACK_WEBHOOK_1"]
    assert "not added: that isn't an http(s) URL" in box.out and "hook-s3cret" not in box.toml.read_text()
    box("outputs", answers={"NEEDLESTACK_WEBHOOK_": ["https://x.example/h2"]})
    assert box.cfg()["outputs"]["events"]["webhooks"] == ["env:NEEDLESTACK_WEBHOOK_1", "env:NEEDLESTACK_WEBHOOK_2"]
    box("outputs", answers={"NEEDLESTACK_WEBHOOK_": ["clear"]})
    assert "WEBHOOK" not in box.secrets() and box.cfg()["outputs"]["events"]["webhooks"] == []


def test_typed_answers_work_too(box):
    """No answers file: one line per question, Enter keeps the default."""
    box(answers=SINGLE)
    assert box("site", lines="Typed Shelf\n\n") == 0
    assert box.cfg()["site"]["title"] == "Typed Shelf" and box.cfg()["site"]["timezone"] == "America/Denver"


def test_a_turntable_machine_asks_where_the_server_is(box):
    code = box(answers={"role": "turntable", "component:panel": False, "component:stream": False, "url:web_api": "http://server.lan:8080",
                        "url:catalog": "http://server.lan:8081", "url:stream": "http://127.0.0.1:8000/live.mp3",
                        "capture.device": "1", "test:capture.level": False})
    assert code == 0, box.out
    cfg = box.cfg()
    assert cfg["urls"]["web_api"] == "http://server.lan:8080" and cfg["urls"]["prints"] == "http://127.0.0.1:8087"
    state = json.loads((box.conf / "setup.state").read_text())
    assert set(state["components"]) == {"prints", "capture", "identifier"}
    assert not (box.conf / "units/needlestack-catalog.service").exists()


def test_a_new_role_drops_what_isnt_part_of_it(box):
    box(answers=SINGLE)
    assert box("--role", "server", "--yes") == 0
    state = json.loads((box.conf / "setup.state").read_text())
    assert "capture" not in state["components"] and "catalog" in state["components"]
    assert "systemctl disable --now needlestack-capture.service" in box.out


def test_an_invalid_config_stops_setup_untouched(box):
    box.conf.mkdir(parents=True)
    box.toml.write_text('[catalog]\nlookups = "musicbrainz"\n')
    assert box("--yes") == 2 and "isn't valid" in box.out
    assert box.toml.read_text() == '[catalog]\nlookups = "musicbrainz"\n'


def test_status_names_secrets_without_values(box, monkeypatch):
    box(answers=SINGLE)
    out = io.StringIO()
    env = {"HOME": str(box.conf.parent.parent)}
    monkeypatch.setattr(common, "health", lambda url, timeout=5: "8081" in url)
    assert W.main(["--status"], out=out, env=env) == 1
    text = out.getvalue()
    assert "catalog: up (:8081)" in text and "web-api: not answering" in text
    assert "NEEDLESTACK_DISCOGS_TOKEN set" in text and "tok-s3cret" not in text


def test_the_old_outputs_relay_key_is_gone():
    with pytest.raises(vc.ContractError):
        vc.load_config({"outputs": {"relay": {"enabled": True}}})


def test_cli_hands_setup_to_the_wizard():
    from needlestack import cli
    out = io.StringIO()
    assert cli.main(["setup", "--list"], out=out) == 0
    assert "capture" in out.getvalue() and "optional" in out.getvalue()


def test_setup_sh_bootstraps_then_runs_the_wizard(tmp_path):
    env = {**os.environ, "HOME": str(tmp_path), "NEEDLESTACK_VENV": str(Path(sys.executable).parent.parent),
           "NEEDLESTACK_SETUP_NO_INSTALL": "1", "PYTHONPATH": str(ROOT / "src")}
    r = subprocess.run(["bash", str(ROOT / "setup.sh"), "--list"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "identifier" in r.stdout and (tmp_path / ".local/bin/needlestack").exists()
    r = subprocess.run(["bash", str(ROOT / "setup.sh"), "--help"], capture_output=True, text=True)
    assert r.returncode == 0 and "./setup.sh catalog relay" in r.stdout


# ---------- tables: publisher targets, the intake reader ----------

def git_tree(path, *remotes):
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    for r in remotes:
        subprocess.run(["git", "-C", str(path), "remote", "add", r, f"https://forge.example/{r}.git"], check=True)
    return path


def test_publisher_targets_from_an_answers_file(box, tmp_path):
    box(answers=SINGLE)
    tree = git_tree(tmp_path / "pages", "origin", "mirror")
    targets = [{"kind": "dir", "path": str(tmp_path / "site")},
               {"kind": "git", "path": str(tree), "subdir": "docs", "mirrors": ["mirror"]}]
    assert box("publisher", answers={"publisher.targets": targets}) == 0, box.out
    cfg = box.cfg()
    assert cfg["publisher"]["enabled"] is True and cfg["publisher"]["targets"][1]["subdir"] == "docs"
    assert "will be made on the first publish" in box.out and "pushes to origin (never forced)" in box.out
    assert "[[publisher.targets]]" in box.toml.read_text()
    box("publisher", answers={"publisher.targets": [{"kind": "git", "path": str(tmp_path)}]})
    assert "isn't a git work tree" in box.out and len(box.cfg()["publisher"]["targets"]) == 2   # refused: kept
    box("publisher", answers={"publisher.targets": [{"kind": "ftp", "path": "x"}]})
    assert "not saved" in box.out and len(box.cfg()["publisher"]["targets"]) == 2


def test_publisher_suggests_publics_site_dir_and_purge(box, tmp_path):
    site = tmp_path / "site"
    assert box(answers={**SINGLE, "component:publisher": True, "public.site_dir": str(site)}) == 0, box.out
    cfg = box.cfg()
    assert cfg["publisher"]["targets"] == [{"kind": "dir", "path": str(site)}]
    assert cfg["publisher"]["purge"] == "http://127.0.0.1:8095"


def test_publisher_targets_typed_add_and_remove(box, tmp_path):
    box(answers=SINGLE)
    tree = git_tree(tmp_path / "pages", "origin")
    typed = "\n".join(["", "add", "git", str(tree), "docs", "", "gh-pages", "", ""]) + "\n"
    assert box("publisher", lines=typed) == 0, box.out
    t = box.cfg()["publisher"]["targets"]
    site = {"kind": "dir", "path": str(box.conf.parent.parent / ".local/share/needlestack/site")}     # the first run's
    assert t == [site, {"kind": "git", "path": str(tree), "subdir": "docs", "branch": "gh-pages"}]
    box("publisher", lines="\nremove 2\n\n\n")
    assert box.cfg()["publisher"]["targets"] == [site]


def test_the_intake_reader(box):
    box(answers=SINGLE)
    assert box("intake", answers={"intake.reader.kind": "openai_compat", "intake.reader.url": "http://127.0.0.1:8000/api/v1",
                                  "NEEDLESTACK_INTAKE_API_KEY": "", "intake.reader.model": "Qwen3-VL-8B"}) == 0, box.out
    r = box.cfg()["intake"]["reader"]
    assert r["kind"] == "openai_compat" and r["model"] == "Qwen3-VL-8B" and r["api_key_env"] == ""
    box("intake", answers={"NEEDLESTACK_INTAKE_API_KEY": "sk-s3cret"})
    assert box.cfg()["intake"]["reader"]["api_key_env"] == "NEEDLESTACK_INTAKE_API_KEY"
    assert "NEEDLESTACK_INTAKE_API_KEY=sk-s3cret" in box.secrets() and "sk-s3cret" not in box.toml.read_text()
    box("intake", answers={"intake.reader.kind": "manual"})
    assert "Vision model" not in box.out.split("intake:")[-1]


def test_the_reader_menu_lists_the_servers_models():
    class R(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    seen = {}

    def opener(req, timeout):
        seen["url"], seen["auth"] = req.full_url, req.get_header("Authorization")
        return R(b'{"data": [{"id": "qwen-vl"}, {"id": "llava"}]}')
    ctx = type("C", (), {"get": lambda self, k: {"intake.reader.url": "http://h:8000/api/v1/",
                                                   "intake.reader.api_key_env": "K"}[k],
                         "secret": lambda self, n: "key-1"})()
    assert reader.models(ctx, opener) == [{"value": "qwen-vl", "label": "qwen-vl"}, {"value": "llava", "label": "llava"}]
    assert seen == {"url": "http://h:8000/api/v1/models", "auth": "Bearer key-1"}
    assert reader.server("http://h:8000/api/v1", ctx, opener) == "2 model(s) there"


def test_old_step_names_are_not_components(box):
    with pytest.raises(SystemExit, match="unknown component"):
        box("audio")


def test_an_alsa_name_can_be_typed_for_the_input(box):
    box(answers=SINGLE)
    box("capture", answers={"capture.device": "turntable", "test:capture.level": False})
    assert box.cfg()["capture"]["device"] == "turntable"
    assert "Environment=NEEDLESTACK_CONFIG=" in (box.conf / "units/needlestack-capture.service").read_text()   # capture reads it


# ---------- a split install: a server and a turntable machine ----------

def test_a_server_asks_where_the_turntable_machine_is(box):
    code = box(answers={"role": "server", "url:prints": "http://turntable.lan:8087",
                        "url:identifier": "http://turntable.lan:8082", "url:stream": "http://turntable.lan:8000/live.mp3",
                        "NEEDLESTACK_ADMIN_TOKEN": ""})
    assert code == 0, box.out
    cfg = box.cfg()
    assert cfg["urls"]["prints"] == "http://turntable.lan:8087" and cfg["urls"]["catalog"] == "http://127.0.0.1:8081"
    assert "Where is the capture component? (e.g. http://turntable.lan:8084):" in box.out   # unanswered: asked, no default
    assert W._url_label("urls.stream", "stream") == "the MP3 stream every reader uses"
    assert "not set: [urls] capture stays http://capture:8084" in box.out           # Enter: said, not silently kept
    assert "copy its line to this install" in box.out


def test_a_turntable_machine_takes_the_servers_admin_token(box):
    tok = "f" * 48
    box(answers={"role": "turntable", "component:panel": False, "url:web_api": "http://server.lan:8080",
                 "url:catalog": "http://server.lan:8081", "url:stream": "http://127.0.0.1:8000/live.mp3",
                 "capture.device": "1", "test:capture.level": False, "NEEDLESTACK_ADMIN_TOKEN": tok})
    assert f"NEEDLESTACK_ADMIN_TOKEN={tok}" in box.secrets() and W.token_fingerprint(tok) in box.out and tok not in box.out
    assert W._example("http://web-api:8080", {"roles": ["single", "server"]}) == "http://server.lan:8080"
    out = io.StringIO()
    W.main(["--status"], out=out, env={"HOME": str(box.conf.parent.parent)})
    assert f"fingerprint {W.token_fingerprint(tok)}" in out.getvalue() and tok not in out.getvalue()


# ---------- Olaf build (decision 103) ----------

class _OlafCtx:
    def __init__(self, tmp_path, yes=True, offline=False):
        from needlestack.setup.wizard import Paths
        self.paths = Paths(env={"HOME": str(tmp_path), "NEEDLESTACK_DATA_DIR": str(tmp_path / "data")})
        self.offline, self.notes, self.asked = offline, [], []
        ctx = self

        class _IO:
            def yesno(self, key, prompt, default):
                ctx.asked.append(prompt)
                return yes
        self.io = _IO()

    def note(self, s):
        self.notes.append(s)


def _fake_build(out, src, python=None, log=None, **kw):
    out = Path(out)
    out.mkdir(parents=True)
    (out / "libolaf.so").write_text("")
    (out / "olaf_cffi.abi3.so").write_text("")
    (out / "COMMIT").write_text("f6f7cbefb50485953f71100c9d08c625f01780ba\n")


def test_olaf_dir_offers_the_build(tmp_path, monkeypatch):
    from needlestack.identifier import olaf_build as ob
    monkeypatch.setattr(ob, "missing", lambda: [])
    ctx = _OlafCtx(tmp_path)
    d = olaf.olaf_suggest(ctx)
    assert d == str(tmp_path / "data/olaf")
    assert olaf.olaf_dir(d, ctx, build=_fake_build) == "Olaf f6f7cbefb504"
    assert "f6f7cbefb504" in ctx.asked[0]
    assert olaf.olaf_dir(d, ctx, build=_fake_build) == "Olaf f6f7cbefb504" and len(ctx.asked) == 1   # built: no second offer


def test_olaf_build_refusals(tmp_path, monkeypatch):
    from needlestack.identifier import olaf_build as ob
    d = str(tmp_path / "olaf")
    with pytest.raises(S.SetupCheckFailed, match="offline"):
        olaf.olaf_dir(d, _OlafCtx(tmp_path, offline=True), build=_fake_build)
    with pytest.raises(S.SetupCheckFailed, match="answer yes"):
        olaf.olaf_dir(d, _OlafCtx(tmp_path, yes=False), build=_fake_build)
    monkeypatch.setattr(ob, "missing", lambda: ["gcc", "python3-dev"])
    with pytest.raises(S.SetupCheckFailed, match="apt-get install gcc python3-dev"):
        olaf.olaf_dir(d, _OlafCtx(tmp_path), build=_fake_build)
    monkeypatch.setattr(ob, "missing", lambda: [])

    def broken(*a, **k):
        raise ob.BuildFailed("make failed: boom")
    with pytest.raises(S.SetupCheckFailed, match="boom"):
        olaf.olaf_dir(d, _OlafCtx(tmp_path), build=broken)


def test_olaf_build_steps(tmp_path):
    """The port of the earlier build script: pinned checkout, _DEFAULT_SOURCE, $ORIGIN rpath, COMMIT, a load check."""
    from needlestack.identifier import olaf_build as ob
    src, out, cmds = tmp_path / "Olaf", tmp_path / "out", []

    def run(cmd, cwd=None, env=None):
        cmds.append((cmd, env))
        if cmd[:2] == ["git", "clone"]:
            (src / ".git").mkdir(parents=True)
            (src / "bin").mkdir()
            (src / "python-wrapper").mkdir()
            (src / "Makefile").write_text("CFLAGS=-std=c11 -O2\nX=-std=gnu11\n")
            (src / "python-wrapper/setup.py").write_text(f"ffibuilder.set_source(x, {ob.RPATH_FROM})\n")
            (src / "bin/libolaf.so").write_text("")
        if cmd[-1] == "python-wrapper/setup_needlestack.py":
            (src / "olaf_cffi.cpython-313.so").write_text("")
        if cmd[-2:] == ["rev-parse", "HEAD"]:
            return run.head + "\n"
        return "16000 128\n" if cmd[1:2] == ["-c"] else ""
    run.head = ob.OLAF_COMMIT

    ob.build(out, src, python="py", run=run, log=lambda s: None, wheels="/media/usb/wheels")
    assert ["py", "-m", "pip", "install", "-q", "--no-index", "--find-links", "/media/usb/wheels", "cffi", "setuptools"] in \
        [c for c, _ in cmds]                                   # offline: the wheelhouse only
    mk = (src / "Makefile.needlestack").read_text()
    assert "-std=c11 -D_DEFAULT_SOURCE" in mk and "-std=gnu11 -D_DEFAULT_SOURCE" in mk
    assert ob.RPATH_TO in (src / "python-wrapper/setup_needlestack.py").read_text()
    assert ["git", "-C", str(src), "checkout", "-q", ob.OLAF_COMMIT] in [c for c, _ in cmds]
    wrapper_env = [e for c, e in cmds if c[-1] == "python-wrapper/setup_needlestack.py"][0]
    assert "incompatible-pointer-types" in wrapper_env["CFLAGS"]
    assert ob.built(out) and (out / "COMMIT").read_text() == ob.OLAF_COMMIT + "\n"
    (src / "python-wrapper/setup.py").write_text("something else\n")
    with pytest.raises(ob.BuildFailed, match="rpath"):
        ob.build(out, src, python="py", run=run, log=lambda s: None)
    run.head = "f6f7cbe0000000000000000000000000000000ff"           # a commit that only starts the same
    with pytest.raises(ob.BuildFailed, match="not building it"):
        ob.build(out, src, python="py", run=run, log=lambda s: None)


def _git(*args, cwd=None):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


def test_olaf_checkout_offline_from_a_local_copy(tmp_path, monkeypatch):
    """Offline: clone a local copy of the repository (no GitHub), check out the pinned commit, verify HEAD."""
    from needlestack.identifier import olaf_build as ob
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    copy = tmp_path / "usb/Olaf"
    copy.mkdir(parents=True)
    _git("init", "-q", cwd=copy)
    (copy / "Makefile").write_text("lib:\n")
    _git("add", ".", cwd=copy)
    _git("commit", "-q", "-m", "pinned", cwd=copy)
    pinned = _git("rev-parse", "HEAD", cwd=copy)
    (copy / "later").write_text("")
    _git("add", ".", cwd=copy)
    _git("commit", "-q", "-m", "later", cwd=copy)
    src = tmp_path / "data/src/Olaf"
    with pytest.raises(ob.BuildFailed, match="isn't allowed offline"):
        ob.checkout(src, ob.OLAF_REPO, offline=True, log=lambda s: None, commit=pinned)
    ob.checkout(src, str(copy), offline=True, log=lambda s: None, commit=pinned)
    assert _git("rev-parse", "HEAD", cwd=src) == pinned
    ob.checkout(src, ob.OLAF_REPO, offline=True, log=lambda s: None, commit=pinned)      # a clone there already: as it is
    with pytest.raises(ob.BuildFailed, match="doesn't have commit"):
        ob.checkout(src, ob.OLAF_REPO, offline=True, log=lambda s: None, commit="0" * 40)


def test_olaf_build_offline_needs_a_copy(tmp_path, monkeypatch):
    from needlestack.identifier import olaf_build as ob
    monkeypatch.setattr(ob, "missing", lambda: [])
    d = str(tmp_path / "olaf")
    with pytest.raises(S.SetupCheckFailed, match="--olaf-src"):
        olaf.olaf_dir(d, _OlafCtx(tmp_path, offline=True), build=_fake_build)
    ctx = _OlafCtx(tmp_path, offline=True)
    ctx.paths.olaf_src, ctx.paths.wheels = tmp_path / "usb/Olaf", tmp_path / "usb/wheels"
    seen = {}

    def build(out, src, **kw):
        seen.update(kw)
        _fake_build(out, src)
    assert olaf.olaf_dir(d, ctx, build=build).startswith("Olaf f6f7cbefb504")
    assert seen["repo"] == tmp_path / "usb/Olaf" and seen["offline"] and seen["wheels"] == tmp_path / "usb/wheels"
    assert f"from {tmp_path / 'usb/Olaf'}" in ctx.asked[0]


def test_olaf_build_missing_tools(tmp_path):
    from needlestack.identifier import olaf_build as ob
    assert ob.missing(which=lambda c: None, include=tmp_path) == ["gcc", "git", "make", "python3-dev"]
    (tmp_path / "Python.h").write_text("")
    assert ob.missing(which=lambda c: "/usr/bin/" + c, include=tmp_path) == []


def test_olaf_pin_is_the_running_engine():
    """Changing the pin makes new prints another engine version than the store's: it must be a deliberate edit."""
    from needlestack.identifier import olaf_build as ob
    assert ob.OLAF_COMMIT == "f6f7cbefb50485953f71100c9d08c625f01780ba"     # the full id (HEAD is checked against it)


def test_share_keeps_an_existing_config_and_names_typed_by_hand(tmp_path):
    from needlestack.archive import setup_checks as A
    from needlestack.setup import Answer
    from needlestack.setup.wizard import Paths, install_system_files
    paths = Paths(env={"HOME": str(tmp_path), "NEEDLESTACK_ASOUND_CONF": str(tmp_path / "asound.conf")})

    class Ctx:
        def __init__(self, yes):
            self.paths, self.asked, self.notes, self.queued, self._yes = paths, [], [], [], yes
            ctx = self

            class IO:
                def yesno(self, key, prompt, default):
                    ctx.asked.append((prompt, default))
                    return ctx._yes
            self.io = IO()

        def get(self, key):
            return 48000

        def note(self, s):
            self.notes.append(s)

        def system_file(self, name, text, dest):
            self.queued.append((name, text, dest))
    assert A.share("turntable", Ctx(True)) is None                       # a name of yours: as it is
    c = Ctx(True)
    a = A.share("plughw:CARD=Device,DEV=0", c)
    assert isinstance(a, Answer) and a.value == "turntable" and c.asked[0][1] is True   # nothing there: yes by default
    assert c.queued[0][2] == str(tmp_path / "asound.conf") and "rate 48000" in c.queued[0][1]
    (tmp_path / "asound.conf").write_text("pcm.mine { type hw card 1 }\n")
    c = Ctx(False)
    assert A.share("plughw:CARD=Device,DEV=0", c) is None and c.asked[0][1] is False    # one of yours: no by default
    assert not c.queued and any("kept beside it" in n for n in c.notes)
    (tmp_path / "asound.conf").write_text(A.asound_conf("plughw:CARD=Device,DEV=0", 48000))
    c = Ctx(True)
    assert A.share("plughw:CARD=Device,DEV=0", c).value == "turntable" and not c.asked   # already shared: nothing asked
    src = tmp_path / "new.conf"
    src.write_text("new\n")
    (tmp_path / "asound.conf").write_text("old\n")
    lines = []

    class Out:
        def note(self, s):
            lines.append(s)
    install_system_files([(src, tmp_path / "asound.conf")], Out(), dry=True, today="2027-01-01")
    assert lines == [f"[dry-run] sudo cp -p {tmp_path}/asound.conf {tmp_path}/asound.conf.before-needlestack-2027-01-01",
                     f"[dry-run] sudo install -m 644 {src} {tmp_path}/asound.conf"]


# ---------- first run: what runs, and what waits ----------

def test_the_identifier_waits_for_olaf_and_done_says_so(box, tmp_path):
    assert box(answers=SINGLE) == 0, box.out
    assert (box.conf / "units/needlestack-identifier.service").exists()            # written, not started
    enable = next(line for line in box.out.splitlines() if "systemctl enable --now" in line)
    assert "needlestack-identifier.service" not in enable and "needlestack-catalog.service" in enable
    done = box.out.split("Done, but not everything runs yet", 1)[1]
    assert "identifier not started: it needs Olaf" in done and "needlestack setup identifier" in done
    olaf_dir = tmp_path / "olaf"
    _fake_build(olaf_dir, None)
    assert box("identifier", answers={"identifier.olaf_dir": str(olaf_dir)}) == 0, box.out
    assert "sudo systemctl enable --now needlestack-identifier.service" in box.out and "not everything" not in box.out


def test_an_identifier_started_before_olaf_went_missing_is_stopped(box, tmp_path):
    olaf_dir = tmp_path / "olaf"
    _fake_build(olaf_dir, None)
    box(answers={**SINGLE, "identifier.olaf_dir": str(olaf_dir)})
    assert "not everything" not in box.out
    for p in olaf_dir.iterdir():
        p.unlink()
    assert box("identifier", answers={}) == 0
    assert "sudo systemctl disable --now needlestack-identifier.service" in box.out       # no crash loop
    assert "enable --now needlestack-identifier" not in box.out


def test_olaf_build_tools_are_offered_through_apt_before_the_questions(box, monkeypatch):
    ident = next(c for c in MANIFESTS if c["name"] == "identifier")
    assert {"git", "make", "gcc", "python3-dev"} <= set(ident["commands"].values())
    monkeypatch.setattr(W, "missing_commands", lambda walk, which=None:
                        {"make": "make", "python3-config": "python3-dev"} if any(c["name"] == "identifier" for c in walk) else {})
    assert box(answers={**SINGLE, "apt": True}) == 0, box.out
    apt = box.out.index("sudo apt-get install -y -q make python3-dev")
    assert apt < box.out.index("identifier: Hears the turntable")                     # before Olaf's build is offered
    assert W.missing_commands([ident], which=lambda c: None)["python3-config"] == "python3-dev"


def test_shazam_installs_its_extra_when_chosen(box):
    box(answers=SINGLE)
    here = set(json.loads((box.conf / "setup.state").read_text())["components"])
    cfg = W.Config(box.toml)
    assert "shazam" not in W.extras_for(MANIFESTS, here, cfg) and "identifier" in W.extras_for(MANIFESTS, here, cfg)
    box("identifier", answers={"identifier.recognizers": ["shazam"], "catalog.commit_rule": "never"})
    line = [x for x in box.out.splitlines() if "extras " in x][-1]      # offline, nothing to install from: named only
    assert "extras identifier, shazam: already installed" in line
    assert "shazam" in W.extras_for(MANIFESTS, here, W.Config(box.toml))


def test_hls_goes_in_the_data_directory_and_public_serves_it(box):
    box(answers={**SINGLE, "component:hls": True})
    cfg = box.cfg()
    data = str(box.conf.parent.parent / ".local/share/needlestack")
    assert cfg["hls"]["dir"] == f"{data}/hls" and cfg["public"]["hls_dir"] == cfg["hls"]["dir"]
    assert vc.load_config({})["hls"]["dir"] == "/hls"                                  # Compose keeps its mount
    box2 = box("hls", answers={"hls.dir": "/run/needlestack-hls"})
    assert box2 == 0 and box.cfg()["public"]["hls_dir"] == "/run/needlestack-hls"


def test_public_serves_what_the_publisher_writes_by_default(box):
    assert box(answers=SINGLE) == 0, box.out
    cfg = box.cfg()
    site = str(box.conf.parent.parent / ".local/share/needlestack/site")
    assert cfg["public"]["site_dir"] == site
    assert cfg["publisher"]["enabled"] is True and cfg["publisher"]["targets"] == [{"kind": "dir", "path": site}]
    assert cfg["publisher"]["page"] == ""                                              # the shipped page
    assert "publisher" in json.loads((box.conf / "setup.state").read_text())["components"]


def test_the_publisher_can_still_be_left_off(box):
    assert box(answers={**SINGLE, "component:publisher": False}) == 0
    assert "publisher" not in json.loads((box.conf / "setup.state").read_text())["components"]
    assert box("--yes") == 0                                                             # a re-run keeps the answer
    assert "publisher" not in json.loads((box.conf / "setup.state").read_text())["components"]


def test_no_public_no_publisher_by_default(box):
    assert box(answers={**SINGLE, "component:public": False}) == 0
    assert "publisher" not in json.loads((box.conf / "setup.state").read_text())["components"]


def test_the_public_token_is_made_once_and_shown_by_fingerprint(box, monkeypatch):
    box(answers=SINGLE)
    tok = re.search(r"NEEDLESTACK_PUBLIC_TOKEN=(\w+)", box.secrets()).group(1)
    assert len(tok) == 48 and tok not in box.out and W.token_fingerprint(tok) in box.out
    box("--yes")
    assert f"NEEDLESTACK_PUBLIC_TOKEN={tok}" in box.secrets()                          # kept
    out = io.StringIO()
    monkeypatch.setattr(common, "health", lambda url, timeout=5: True)
    W.main(["--status"], out=out, env={"HOME": str(box.conf.parent.parent)})
    assert f"public token: set, fingerprint {W.token_fingerprint(tok)}" in out.getvalue() and tok not in out.getvalue()


def test_a_server_takes_the_public_token_from_the_first_machine(box):
    tok = "a" * 48
    box(answers={"role": "server", "url:prints": "http://turntable.lan:8087", "url:identifier": "http://turntable.lan:8082",
                 "url:stream": "http://turntable.lan:8092/stream.mp3", "url:capture": "http://turntable.lan:8084",
                 "NEEDLESTACK_ADMIN_TOKEN": "", "NEEDLESTACK_PUBLIC_TOKEN": tok})
    assert f"NEEDLESTACK_PUBLIC_TOKEN={tok}" in box.secrets() and "The public token" in box.out


def test_a_turntable_machine_has_no_public_token(box):
    box(answers={"role": "turntable", "component:panel": False, "url:web_api": "http://server.lan:8080",
                 "url:catalog": "http://server.lan:8081", "capture.device": "1", "test:capture.level": False})
    assert "NEEDLESTACK_PUBLIC_TOKEN" not in box.secrets() and "NEEDLESTACK_ADMIN_TOKEN" in box.secrets()


def test_the_purge_token_is_asked_only_for_fastly(box):
    box(answers=SINGLE)
    assert "Fastly API token" not in box.out and "PURGE" not in box.secrets()
    box("public", answers={"public.purge.kind": "fastly", "public.purge.service_id": "SVC123",
                           "NEEDLESTACK_PURGE_TOKEN": "purge-s3cret"})
    assert "Fastly API token" in box.out and "NEEDLESTACK_PURGE_TOKEN=purge-s3cret" in box.secrets()
    assert box.cfg()["public"]["purge"] == {**box.cfg()["public"]["purge"], "kind": "fastly", "service_id": "SVC123"}
    assert "purge-s3cret" not in box.toml.read_text() and "purge-s3cret" not in box.out


def test_the_publisher_page_check(tmp_path):
    from needlestack.publisher import setup_checks as pc
    assert "ships" in pc.page("", None) and "keeps its own" in pc.page("none", None)
    with pytest.raises(S.SetupCheckFailed):
        pc.page(str(tmp_path / "nope"), None)
    assert "no index.html" in pc.page(str(tmp_path), None)
    (tmp_path / "index.html").write_text("x")
    assert pc.page(str(tmp_path), None) is None


# ---------- a minimal, offline install (docs/minimal.md) ----------

MINIMAL = ROOT / "examples/minimal-offline.answers.toml"
MINIMAL_RESULT = ROOT / "examples/minimal-offline.needlestack.toml"
MINIMAL_HERE = {"web-api", "catalog", "prints", "capture", "identifier", "intake", "console"}
# What only the owner knows, answered here as a person would at the prompts.
MINIMAL_PROMPTS = {"site.title": "Our Records", "site.timezone": "America/Denver", "capture.device": "1",
                   "test:capture.level": False}


def _minimal(box, tmp_path, monkeypatch):
    from needlestack.identifier import olaf_build as ob
    import tomllib
    monkeypatch.setattr(ob, "missing", lambda: [])
    monkeypatch.setattr(ob, "build", _fake_build)
    answers = {**tomllib.loads(MINIMAL.read_text()), **MINIMAL_PROMPTS}
    return box("--olaf-src", str(tmp_path / "usb/Olaf"), "--wheels", str(tmp_path / "usb/wheels"), answers=answers,
               dry=False)                                      # not a dry run: it builds Olaf (_fake_build)


def test_the_minimal_offline_answers_make_exactly_the_minimal_install(box, tmp_path, monkeypatch):
    assert _minimal(box, tmp_path, monkeypatch) == 0, box.out
    cfg = box.cfg()
    state = json.loads((box.conf / "setup.state").read_text())
    assert set(state["components"]) == MINIMAL_HERE | {"site"}
    units = {p.name.removeprefix("needlestack-").removesuffix(".service") for p in (box.conf / "units").iterdir()}
    assert units == MINIMAL_HERE - {"capture"}                                # capture: settings only, no service
    import tomllib
    assert "needlestack-capture.service" not in box.out and "capture" not in tomllib.loads(box.toml.read_text())["urls"]
    for gone in ("stream", "public", "publisher", "hls", "relay", "recorder", "archive", "sessions", "outputs", "ha", "mqtt", "panel"):
        assert f"needlestack-{gone}.service" not in box.out
    assert cfg["capture"]["encode"] is False and cfg["capture"]["tap"] is False
    assert cfg["identifier"]["audio"] == "device" and cfg["identifier"]["recognizers"] == []
    assert cfg["identifier"]["olaf_dir"].endswith("/.local/share/needlestack/olaf")
    assert cfg["intake"]["reader"]["kind"] == "manual"
    assert cfg["catalog"]["lookups"] == [] and cfg["catalog"]["artwork"] == []
    assert set(cfg["console"]["components"]) == MINIMAL_HERE - {"console", "capture"}
    assert cfg["console"]["components"]["web-api"] == "http://127.0.0.1:8080"
    assert "stream" not in cfg["urls"] or cfg["urls"]["stream"] == vc.load_config({})["urls"]["stream"]
    assert "Where is" not in box.out                                          # nothing is needed from elsewhere
    assert "Done\n" in box.out and "not everything" not in box.out            # Olaf built from the local copy
    assert "Olaf f6f7cbefb504" in box.out




# What docs/minimal.md says setup still asks with the minimal answers: what only the owner knows.
MINIMAL_OWNER = {"site.title", "site.timezone", "capture.device", "capture.share", "test:capture.level",
                 "NEEDLESTACK_CONSOLE_PASSPHRASE"}


def test_the_minimal_answers_leave_only_what_only_you_know(box, tmp_path, monkeypatch):
    asked = []
    ask, secret = W.IO.ask, W.IO.secret

    def asking(f):
        def wrapped(self, id, *a):
            if not (self.given(id) or self.yes):
                asked.append(id)
            return f(self, id, *a)
        return wrapped
    monkeypatch.setattr(W.IO, "ask", asking(ask))
    monkeypatch.setattr(W.IO, "secret", asking(secret))
    monkeypatch.setattr(W, "missing_commands", lambda walk, which=None: {"make": "make"})   # apt is answered too
    assert _minimal(box, tmp_path, monkeypatch) == 0, box.out
    assert set(asked) | set(MINIMAL_PROMPTS) == MINIMAL_OWNER, asked
    assert "apt-get" not in box.out
    for noise in ("installs its client", "openai_compat", "Party requests", "Discogs", "guest Wi-Fi"):
        assert noise not in box.out, noise
    doc = (ROOT / "docs/minimal.md").read_text()
    for what in ("name and time zone", "which input", "share", "level test", "passphrase"):
        assert what in doc


def test_status_names_only_the_secrets_the_answers_call_for(box, tmp_path, monkeypatch):
    assert _minimal(box, tmp_path, monkeypatch) == 0, box.out
    monkeypatch.setattr(common, "health", lambda url, timeout=5: True)
    out = io.StringIO()
    assert W.main(["--status"], out=out, env={"HOME": str(box.conf.parent.parent)}) == 0
    text = out.getvalue()
    assert "NEEDLESTACK_CONSOLE_PASSPHRASE" in text                  # asked: it's named
    assert "DISCOGS" not in text and "INTAKE_API_KEY" not in text     # lookups off, the manual reader

def test_a_dry_run_builds_nothing_and_records_nothing(box, tmp_path, monkeypatch):
    from needlestack.identifier import olaf_build as ob

    def boom(*a, **k):
        raise AssertionError("a dry run ran it")
    monkeypatch.setattr(ob, "missing", lambda: [])
    monkeypatch.setattr(ob, "build", boom)
    monkeypatch.setattr(audio.subprocess, "run", boom)
    answers = {"role": "single", "component:stream": False, "component:public": False, "capture.device": "1",
               "test:capture.level": True, "identifier.olaf_dir:build": True}
    assert box("--olaf-src", str(tmp_path / "usb/Olaf"), answers=answers) == 0, box.out
    assert "[dry-run] would build Olaf f6f7cbefb504" in box.out and "[dry-run] not recording" in box.out
    assert not (box.conf.parent.parent / ".local/share/needlestack/src").exists()

def test_extras_come_from_the_wheelhouse(tmp_path):
    paths = W.Paths(env={"HOME": str(tmp_path), "NEEDLESTACK_REPO": "/opt/needlestack", "NEEDLESTACK_WHEELS": "/media/usb/wheels",
                         "NEEDLESTACK_VENV": "/opt/venv"})
    lines = []

    class Out:
        def note(self, s):
            lines.append(s)
    W.install_extras(MANIFESTS, {"intake"}, paths, Out(), dry=True)
    assert lines == ["[dry-run] /opt/venv/bin/python -m pip install -q --no-index --find-links /media/usb/wheels -e "
                     "'/opt/needlestack[intake]'"]


def test_the_minimal_example_config_is_what_setup_writes(box, tmp_path, monkeypatch):
    """examples/minimal-offline.needlestack.toml shows the result: it must stay true (paths under /home/pi)."""
    import tomllib
    assert _minimal(box, tmp_path, monkeypatch) == 0, box.out
    home = str(box.conf.parent.parent)
    made = tomllib.loads(box.toml.read_text().replace(home, "/home/pi"))
    assert tomllib.loads(MINIMAL_RESULT.read_text()) == made
    vc.load_config(tomllib.loads(MINIMAL_RESULT.read_text()))


def test_capture_encodes_only_when_a_stream_may_read_it(box):
    assert box(answers={"role": "single", "component:stream": False, "component:public": False, "capture.device": "1",
                        "test:capture.level": False}) == 0
    cfg = box.cfg()
    assert cfg["capture"]["encode"] is False and cfg["identifier"]["audio"] == "device"     # suggested, Enter took them
    assert "Where is the stream" not in box.out and "[n]: " in box.out
    assert box("stream", answers={}) == 0                                   # a stream added later: its unit waits
    assert "stream not started: capture doesn't encode" in box.out
    assert box("capture", answers={"capture.encode": True, "test:capture.level": False}) == 0
    assert box.cfg()["capture"]["encode"] is True and "stream not started" not in box.out


def test_with_a_stream_capture_encodes_and_the_identifier_listens_to_it(box):
    assert box(answers=SINGLE) == 0, box.out
    cfg = box.cfg()
    assert cfg["capture"]["encode"] is True and cfg["identifier"]["audio"] == "stream"
    assert "stream" not in cfg["console"]["components"] or cfg["console"]["components"]["stream"] == "http://127.0.0.1:8092"


def test_run_when_names_real_keys():
    for c in MANIFESTS:
        if c.get("run_when"):
            assert c.get("run"), c["name"]
            for k in S.when_keys(c["run_when"]):
                S.key_schema(k)
    cap = next(c for c in MANIFESTS if c["name"] == "capture")
    on = lambda **kv: W.runs(cap, type("C", (), {"get": lambda self, k: kv.get(k.split(".")[1])})())   # noqa: E731
    assert on(encode=True, tap=False) and on(encode=False, tap=True) and not on(encode=False, tap=False)


NO_SESSIONS = {"role": "single", "component:stream": False, "component:public": False, "capture.device": "1",
               "test:capture.level": False}


def _toml(box):
    import tomllib
    return tomllib.loads(box.toml.read_text())


def test_with_no_encoder_and_no_tap_capture_is_settings_only(box, monkeypatch):
    assert box(answers=NO_SESSIONS, dry=False) == 0, box.out
    cfg = box.cfg()
    assert cfg["capture"]["encode"] is False and cfg["capture"]["tap"] is False           # suggested: no sessions here
    assert cfg["capture"]["device"] == "turntable" and cfg["identifier"]["audio"] == "device"   # its settings stay
    assert not (box.conf / "units/needlestack-capture.service").exists()
    assert "capture: no service (capture.encode or capture.tap is false)" in box.out
    assert "capture" not in _toml(box)["urls"] and "capture" not in cfg["console"]["components"]
    assert "Where is the capture" not in box.out and "needlestack-capture.service" not in box.out
    monkeypatch.setattr(common, "health", lambda url, timeout=5: ":8084" not in url)    # nothing answers there
    out = io.StringIO()
    assert W.main(["--status"], out=out, env=box.env) == 0, out.getvalue()
    assert "capture: no service" in out.getvalue() and "not answering" not in out.getvalue()


def test_turning_the_tap_on_and_off_again_installs_then_removes_capture(box):
    assert box(answers=NO_SESSIONS, dry=False) == 0, box.out
    assert box("capture", answers={"capture.tap": True, "test:capture.level": False}, dry=False) == 0, box.out
    unit = box.conf / "units/needlestack-capture.service"
    assert unit.exists() and _toml(box)["urls"]["capture"] == "http://127.0.0.1:8084"
    assert _toml(box)["capture"]["tap"] is True                                  # said against the suggestion: kept
    assert box("--yes", dry=False) == 0, box.out
    assert box.cfg()["capture"]["tap"] is True                                  # not suggested away again
    assert box.cfg()["console"]["components"]["capture"] == "http://127.0.0.1:8084"
    assert box("capture", answers={"capture.tap": False, "test:capture.level": False}, dry=False) == 0, box.out
    assert "sudo systemctl disable --now needlestack-capture.service" in box.out       # stopped, as a dropped one is
    assert "sudo rm -f /etc/systemd/system/needlestack-capture.service" in box.out and not unit.exists()
    assert "capture" not in _toml(box)["urls"]
    assert box("--yes", dry=False) == 0, box.out
    assert "needlestack-capture.service" not in box.out                          # gone: nothing to stop again
    assert "capture" not in box.cfg()["console"]["components"]


def test_the_turntable_machine_keeps_its_tap_for_sessions_elsewhere(box):
    """The live shape: capture encodes for the stream and a sessions component on the server reads the tap."""
    base = {"role": "turntable", "component:panel": False, "component:recorder": False, "url:web_api": "http://server.lan:8080",
            "url:catalog": "http://server.lan:8081", "capture.device": "1", "test:capture.level": False}
    assert box(answers=base) == 0, box.out
    cfg = box.cfg()
    assert cfg["capture"]["encode"] is True and cfg["capture"]["tap"] is True
    assert "tap" not in _toml(box)["capture"]                                      # the default: nothing written
    assert (box.conf / "units/needlestack-capture.service").exists()
    assert _toml(box)["urls"]["capture"] == "http://127.0.0.1:8084"
    assert box("capture", answers={"capture.encode": False, "test:capture.level": False}) == 0, box.out
    assert box.cfg()["capture"]["tap"] is True and "capture: no service" not in box.out   # the tap alone keeps it


def test_sessions_wait_while_capture_here_has_no_tap(box):
    assert box(answers={**NO_SESSIONS, "component:sessions": True, "url:web_api": "", "capture.tap": False}) == 0, box.out
    assert "sessions not started: capture's session tap is off" in box.out
    assert box("capture", answers={"capture.tap": True, "test:capture.level": False}) == 0, box.out
    assert box("--yes") == 0, box.out
    assert "sessions not started" not in box.out



def test_party_requests_are_asked_only_with_public(box):
    assert box(answers={"role": "single", "component:stream": False, "component:public": False, "capture.device": "1",
                        "test:capture.level": False, "web_api.requests": True}) == 0, box.out
    assert box.cfg()["web_api"]["requests"] is False                  # not asked: the answer went unused
    assert box(answers={**SINGLE, "component:public": True, "web_api.requests": True}) == 0, box.out
    assert box.cfg()["web_api"]["requests"] is True

def test_the_identifier_asks_for_a_stream_only_when_it_listens_to_one(box):
    base = {"role": "turntable", "component:panel": False, "component:stream": False, "url:web_api": "http://server.lan:8080",
            "url:catalog": "http://server.lan:8081", "capture.device": "1", "test:capture.level": False}
    assert box(answers={**base, "identifier.audio": "device"}) == 0, box.out
    assert "Where is the stream" not in box.out
    assert box("identifier", answers={"identifier.audio": "stream", "url:stream": "http://server.lan:8092/stream.mp3"}) == 0
    assert box.cfg()["urls"]["stream"] == "http://server.lan:8092/stream.mp3"                # asked (answered)


def test_the_console_shows_this_machine_and_what_it_was_told_is_elsewhere(box):
    code = box(answers={"role": "server", "component:stream": False, "component:public": False, "component:console": True,
                        "url:prints": "http://turntable.lan:8087", "url:identifier": "http://turntable.lan:8082",
                        "url:capture": "", "url:stream": "http://turntable.lan:8000/live.mp3"})
    assert code == 0, box.out
    comps = box.cfg()["console"]["components"]
    assert comps["catalog"] == "http://127.0.0.1:8081" and comps["prints"] == "http://turntable.lan:8087"
    assert comps["identifier"] == "http://turntable.lan:8082"
    assert "capture" not in comps and "stream" not in comps and "console" not in comps   # unset; an Icecast mount
    assert box("--role", "server", "--yes") == 0 and box.cfg()["console"]["components"] == comps      # stable
    text = box.toml.read_text().replace("[urls]\n", '[urls]\npanel = "http://turntable.lan:8086"\n'
                                        'stream = "http://turntable.lan:8092/stream.mp3"\n', 1)
    box.toml.write_text(text.replace('stream = "http://turntable.lan:8000/live.mp3"\n', ""))
    assert box("--yes") == 0, box.out                                       # addresses set by hand count too
    comps = box.cfg()["console"]["components"]
    assert comps["panel"] == "http://turntable.lan:8086" and comps["stream"] == "http://turntable.lan:8092"


def test_needs_when_names_real_keys():
    urls = set(S.key_schema("urls")["properties"])
    for c in MANIFESTS:
        for n, expr in (c.get("needs_when") or {}).items():
            assert n in urls, c["name"]
            for k in S.when_keys(expr):
                S.key_schema(k)


def test_setup_sh_installs_from_a_wheelhouse(tmp_path):
    """--wheels: pip gets --no-index --find-links (and pip itself isn't upgraded from the internet)."""
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin/python").write_text(f"#!/bin/sh\nexec {sys.executable} \"$@\"\n")
    (venv / "bin/pip").write_text(f"#!/bin/sh\necho \"$@\" >> {tmp_path}/pip.log\n")
    for f in ("python", "pip"):
        (venv / "bin" / f).chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path), "NEEDLESTACK_VENV": str(venv), "PYTHONPATH": str(ROOT / "src")}
    r = subprocess.run(["bash", str(ROOT / "setup.sh"), "--wheels", str(tmp_path / "wheels"), "--list"], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    log = (tmp_path / "pip.log").read_text().splitlines()
    assert log == [f"install -q --no-index --find-links {tmp_path / 'wheels'} -e {ROOT}"]


def test_offline_pip_never_goes_to_pypi(tmp_path):
    """--offline: every pip install gets --no-index, with --find-links only when there's a wheelhouse."""
    from needlestack.identifier import olaf_build as ob
    base = {"HOME": str(tmp_path), "NEEDLESTACK_VENV": "/opt/venv"}
    off = W.Paths(env={**base, "NEEDLESTACK_SETUP_OFFLINE": "1"})
    assert W.pip_install(off, "x") == ["/opt/venv/bin/python", "-m", "pip", "install", "-q", "--no-index", "x"]
    assert "--no-index" not in W.pip_install(W.Paths(env=base), "x")
    cmds = []

    def run(cmd, cwd=None, env=None):
        cmds.append(cmd)
        if cmd[2:4] == ["pip", "install"]:
            raise ob.BuildFailed("stop here")
        return ob.OLAF_COMMIT if cmd[-2:] == ["rev-parse", "HEAD"] else ""
    src = tmp_path / "Olaf"
    (src / ".git").mkdir(parents=True)
    (src / "Makefile").write_text("")
    with pytest.raises(ob.BuildFailed, match="stop here"):
        ob.build(tmp_path / "out", src, python="py", run=run, log=lambda s: None, offline=True)
    assert cmds[-1] == ["py", "-m", "pip", "install", "-q", "--no-index", "cffi", "setuptools"]
    assert not any(c[:2] == ["git", "clone"] or "fetch" in c for c in cmds)

def _repo_with_extras(tmp_path, extras):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname = 'needlestack'\n[project.optional-dependencies]\n"
                                         + "".join(f"{k} = {json.dumps(v)}\n" for k, v in extras.items()))
    return repo


def test_offline_without_a_wheelhouse_stops_before_asking_when_extras_are_missing(box, tmp_path, monkeypatch):
    monkeypatch.setattr(W, "not_installed", NOT_INSTALLED)
    repo = _repo_with_extras(tmp_path, {"intake": ["surely-not-installed-dist>=1"], "identifier": ["jsonschema>=4"]})
    box.env["NEEDLESTACK_REPO"] = str(repo)
    assert box(answers={"role": "single", "component:intake": True}) == 2
    assert "surely-not-installed-dist" in box.out and "--wheels" in box.out
    assert "\nsite: " not in box.out and not box.toml.exists()            # nothing asked, nothing written


def test_offline_without_a_wheelhouse_keeps_extras_that_are_installed(tmp_path):
    repo = _repo_with_extras(tmp_path, {"identifier": ["jsonschema>=4", "tomlkit"]})
    paths = W.Paths(env={"HOME": str(tmp_path), "NEEDLESTACK_REPO": str(repo), "NEEDLESTACK_SETUP_OFFLINE": "1"})
    lines = []

    class Out:
        def note(self, s):
            lines.append(s)
        warn = note
    W.install_extras(MANIFESTS, {"identifier"}, paths, Out(), dry=False)
    assert lines == ["extras identifier: already installed (offline, nothing fetched)"]


def test_setup_sh_offline_without_wheels_never_calls_pip(tmp_path):
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin/python").write_text(f"#!/bin/sh\n[ \"$1\" = -c ] && exit 1\nexec {sys.executable} \"$@\"\n")   # nothing installed
    (venv / "bin/pip").write_text(f"#!/bin/sh\necho \"$@\" >> {tmp_path}/pip.log\n")
    for f in ("python", "pip"):
        (venv / "bin" / f).chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path), "NEEDLESTACK_VENV": str(venv), "PYTHONPATH": str(ROOT / "src")}
    r = subprocess.run(["bash", str(ROOT / "setup.sh"), "--offline", "--list"], env=env, capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 1 and "--wheels DIR" in r.stdout, r.stdout + r.stderr
    assert not (tmp_path / "pip.log").exists()
    (venv / "bin/python").write_text(f"#!/bin/sh\nexec {sys.executable} \"$@\"\n")          # installed already
    r = subprocess.run(["bash", str(ROOT / "setup.sh"), "--offline", "--list"], env=env, capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 0 and "keeping what's installed" in r.stdout, r.stdout + r.stderr
    assert not (tmp_path / "pip.log").exists()


# ---------- unit hardening and [setup] bind ----------

FULL_ON_PURPOSE = {"publisher": "a git target pushes with the user's own ~/.ssh and ~/.gitconfig"}


def test_every_write_key_is_a_config_path_and_every_unit_says_what_it_writes():
    for c in S.manifests():
        run = c.get("run")
        if not run:
            continue
        if "writes" not in run:
            assert c["name"] in FULL_ON_PURPOSE, f"{c['name']}: run.writes says what it writes (or ProtectSystem=full, on purpose)"
            continue
        for key in run["writes"]:
            if "[]." in key:
                lst, field = key.split("[].")
                sch = S.key_schema(lst)
                assert sch["type"] == "array" and field in sch["items"]["properties"], key
            else:
                assert S.key_schema(key)["type"] == "string", key
    for name in FULL_ON_PURPOSE:
        assert "writes" not in next(c for c in S.manifests() if c["name"] == name)["run"]


def test_units_are_sandboxed_without_breaking_audio(box):
    assert box(answers=SINGLE) == 0, box.out
    data = box.conf.parent.parent / ".local/share/needlestack"
    units = {p.name.removeprefix("needlestack-").removesuffix(".service"): p.read_text()
             for p in (box.conf / "units").iterdir()}
    for name, u in units.items():
        assert "NoNewPrivileges=yes" in u and "PrivateTmp=yes" in u and "ProtectProc=invisible" in u, name
        assert "PrivateDevices" not in u and "DeviceAllow" not in u, name
        if name != "public":
            assert "ProtectHome" not in u, name               # the data directory is in home here
    cat = units["catalog"]
    assert "ProtectSystem=strict" in cat and f"ReadWritePaths=-{data}\n" in cat      # db, covers, backups: all under it
    for name in ("capture", "identifier"):
        assert "SupplementaryGroups=audio" in units[name]
    assert "SupplementaryGroups" not in cat
    if "publisher" in units:
        assert "ProtectSystem=full" in units["publisher"] and "ReadWritePaths" not in units["publisher"]


def test_public_gets_only_its_own_secrets_and_data(box):
    """Every unit had EnvironmentFile=secrets.env and the whole data directory writable, public (the internet's
    component) too: now it reads public.env (only its secrets), can't read secrets.env, writes only its own data."""
    import os
    assert box(answers=SINGLE) == 0, box.out
    data = box.conf.parent.parent / ".local/share/needlestack"
    sec = (box.conf / "secrets.env").read_text()
    (box.conf / "secrets.env").write_text(sec + "NEEDLESTACK_DISCOGS_TOKEN=discogs-secret\n"
                                          "NEEDLESTACK_ICECAST_ADMIN_PASSWORD=ice-pw\n")
    assert box("--yes", answers=SINGLE) == 0, box.out
    pub = (box.conf / "units/needlestack-public.service").read_text()
    env = box.conf / "public.env"
    assert f"EnvironmentFile={env}\n" in pub and "secrets.env\n" not in pub.split("InaccessiblePaths=")[0]
    assert f"InaccessiblePaths=-{box.conf}/secrets.env" in pub
    assert f"ReadWritePaths=-{data}/public\n" in pub and f"ReadWritePaths=-{data}\n" not in pub
    assert "ProtectSystem=strict" in pub and "ProtectHome=read-only" in pub
    names = {ln.split("=")[0] for ln in env.read_text().splitlines()}
    assert names == {"NEEDLESTACK_PUBLIC_TOKEN", "NEEDLESTACK_ICECAST_ADMIN_PASSWORD"}      # never the admin token
    assert "discogs-secret" not in env.read_text() and oct(os.stat(env).st_mode & 0o777) == "0o600"
    cat = (box.conf / "units/needlestack-catalog.service").read_text()
    assert f"EnvironmentFile={box.conf}/secrets.env\n" in cat and f"ReadWritePaths=-{data}\n" in cat


def _cfg(tmp_path, text):
    f = tmp_path / "needlestack.toml"
    f.write_text(text)
    return W.Config(f)


def test_write_paths_follow_the_config(tmp_path):
    paths = W.Paths(env={"HOME": str(tmp_path / "home"), "NEEDLESTACK_DATA_DIR": "/srv/needlestack"})
    mans = {c["name"]: c for c in S.manifests()}
    cfg = _cfg(tmp_path, '[catalog]\ndb = "/srv/needlestack/catalog.sqlite3"\ncovers = "/srv/covers"\n'
                         'backup_dir = "/mnt/backup disk/catalog"\n'
                         '[archive]\nroot = "/mnt/archive"\nlibrary = "/mnt/archive/library"\n'
                         '[sessions]\ndir = "/mnt/sessions"\n[recorder]\nincoming = "/mnt/archive/incoming"\n')
    assert W.write_paths(mans["catalog"], cfg, paths) == [Path("/srv/covers"), Path("/srv/needlestack"),
                                                          Path("/mnt/backup disk/catalog")]
    assert W.write_paths(mans["archive"], cfg, paths) == [Path("/mnt/archive"), Path("/mnt/sessions"),
                                                          Path("/srv/needlestack")]     # the library is inside the root
    assert W.write_paths(mans["publisher"], cfg, paths) is None
    h = W.hardening(mans["catalog"], cfg, paths)
    assert 'ReadWritePaths=-/srv/covers -/srv/needlestack "-/mnt/backup disk/catalog"' in h
    assert "ProtectHome=read-only" in h                       # nothing it writes is in home
    rec = W.hardening(mans["recorder"], cfg, paths)
    assert "SupplementaryGroups=audio" in rec and any(x.startswith("ReadWritePaths=") and "-/mnt/archive/incoming" in x
                                                          for x in rec)
    home = W.Paths(env={"HOME": str(tmp_path / "home")})
    assert "ProtectHome=read-only" not in W.hardening(mans["catalog"], _cfg(tmp_path, ""), home)


def test_setup_bind_replaces_every_address_in_the_units(box):
    box(answers=SINGLE)
    box.toml.write_text(box.toml.read_text() + '\n[setup]\nbind = "192.0.2.7"\n')
    assert box("--yes", answers=SINGLE) == 0, box.out
    units = [p.read_text() for p in (box.conf / "units").iterdir()]
    assert all("0.0.0.0" not in u for u in units)
    pub = (box.conf / "units/needlestack-public.service").read_text()
    assert "--listen 192.0.2.7:8094 --status-listen 192.0.2.7:8095" in pub
    cfg = box.cfg()
    assert cfg["urls"]["catalog"] == "http://192.0.2.7:8081"           # it doesn't answer on 127.0.0.1 any more
    assert cfg["console"]["components"]["catalog"] == "http://192.0.2.7:8081"


def test_setup_bind_is_an_ipv4_address_or_empty(tmp_path):
    with pytest.raises(vc.ContractError):
        vc.load_config({"setup": {"bind": "lan.example"}})
    assert vc.load_config({"setup": {"bind": "127.0.0.1"}})["setup"]["bind"] == "127.0.0.1"
    assert vc.load_config({})["setup"]["bind"] == ""
    assert W.listen_host(_cfg(tmp_path, "")) == "0.0.0.0" and W.local_host(_cfg(tmp_path, "")) == "127.0.0.1"
