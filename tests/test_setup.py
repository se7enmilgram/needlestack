"""setup.sh: the helper (pure parts) and the script end to end in --dry-run, with shims for arecord / sudo."""
import json
import math
import os
import shutil
import stat
import struct
import subprocess
import sys
import tomllib
import wave
from pathlib import Path

import pytest

import needlestack.contracts as vc
from needlestack import setup as S

ROOT = Path(__file__).resolve().parents[1]
ARECORD_L = """**** List of CAPTURE Hardware Devices ****
card 0: Headphones [bcm2835 Headphones], device 0: bcm2835 Headphones [bcm2835 Headphones]
  Subdevices: 8/8
card 2: Device [USB Audio Device], device 0: USB Audio [USB Audio]
  Subdevices: 1/1
  Subdevice #0: subdevice #0
card 3: CODEC [USB AUDIO  CODEC], device 0: USB Audio [USB Audio]
  Subdevices: 1/1
"""


def tone(path, amp, seconds=1.0, rate=44100):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = b"".join(struct.pack("<hh", v, v) for v in
                          (int(amp * 32767 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(int(rate * seconds))))
        w.writeframes(frames)
    return path


# ---------- helper ----------

def test_audio_devices_usb_first_with_stable_names():
    d = S.audio_devices(ARECORD_L)
    assert [x["device"] for x in d] == ["plughw:CARD=Device,DEV=0", "plughw:CARD=CODEC,DEV=0", "plughw:CARD=Headphones,DEV=0"]
    assert d[0]["usb"] and not d[-1]["usb"] and d[0]["name"] == "USB Audio Device - USB Audio"
    assert S.audio_devices("") == []


@pytest.mark.parametrize("amp,verdict", [(0.0, "silent"), (0.0005, "silent"), (0.02, "quiet"), (0.3, "ok"), (1.0, "clipping")])
def test_level(tmp_path, amp, verdict):
    assert S.level(tone(tmp_path / "t.wav", amp))["verdict"] == verdict


def test_small_commands(capsys):
    S.main(["sources", "Apple, musicbrainz, bogus, apple"])
    S.main(["sources", ""])
    S.main(["append", '["musicbrainz"]', "discogs"])
    S.main(["append", '["discogs"]', "discogs"])
    assert capsys.readouterr().out.splitlines() == ['["apple", "musicbrainz"]', '["musicbrainz"]', '["musicbrainz", "discogs"]', '["discogs"]']


def test_state_round_trip(tmp_path):
    p = tmp_path / "s.json"
    assert S.main(["state", str(p), "set", "lookups", '["musicbrainz", "apple"]']) == 0
    S.main(["state", str(p), "set", "requests", "true"])
    S.main(["state", str(p), "set", "site_title", "Our [Records]"])
    st = S.state_load(p)
    assert st == {"lookups": ["musicbrainz", "apple"], "requests": True, "site_title": "Our [Records]"}


def test_rendered_config_is_valid_and_round_trips(tmp_path):
    st = {"site_title": 'The "Shelf"', "timezone": "America/Denver", "audio_device": "plughw:CARD=Device,DEV=0",
          "sample_rate": "48000", "lookups": ["musicbrainz", "discogs"], "artwork": ["apple", "musicbrainz"],
          "contact": "me@example.org", "requests": True, "recognizers": ["shazam"], "commit_rule": "handful"}
    p = tmp_path / "s.json"
    S.state_save(p, st)
    text = S.render(p, tmp_path / "data")
    cfg = vc.load_config(tomllib.loads(text))
    assert cfg["capture"] == {**cfg["capture"], "device": "plughw:CARD=Device,DEV=0", "sample_rate": 48000}
    assert cfg["catalog"]["lookups"] == ["musicbrainz", "discogs"] and cfg["catalog"]["db"].endswith("data/catalog.sqlite3")
    assert cfg["site"]["title"] == 'The "Shelf"' and cfg["identifier"]["recognizers"] == ["shazam"]
    assert "token" not in text.lower()                                  # secrets never go in the config


def test_defaults_render_the_local_only_posture(tmp_path):
    cfg = vc.load_config(tomllib.loads(S.render(tmp_path / "none.json", tmp_path)))
    assert cfg["catalog"]["commit_rule"] == "never" and cfg["catalog"]["lookups"] == ["musicbrainz"]
    assert cfg["web_api"]["requests"] is False and cfg["exposure"]["kind"] == "none" and cfg["identifier"]["recognizers"] == []


# ---------- the script, end to end (dry run) ----------

@pytest.fixture
def box(tmp_path):
    """A fake home with shims: arecord lists two inputs and 'records' a tone; sudo / systemctl must not be called."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    wav = tone(tmp_path / "tone.wav", 0.3)
    (bin_ / "arecord").write_text(f"""#!/bin/sh
[ "$1" = "-l" ] && {{ cat <<'L'
{ARECORD_L}L
exit 0; }}
for last; do :; done
cp "{wav}" "$last"
""")
    for name in ("sudo", "systemctl"):
        (bin_ / name).write_text(f"#!/bin/sh\necho '{name} called in a dry run' >&2\nexit 99\n")
    for f in bin_.iterdir():
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    env = {"HOME": str(tmp_path / "home"), "PATH": f"{bin_}:{os.environ['PATH']}",
           "NEEDLESTACK_VENV": str(Path(sys.executable).parent.parent), "NEEDLESTACK_SETUP_OFFLINE": "1", "LANG": "C.UTF-8"}
    conf = tmp_path / "home/.config/needlestack"

    def run(args, answers=""):
        r = subprocess.run(["bash", str(ROOT / "setup.sh"), "--dry-run", *args], input=answers, env=env,
                           capture_output=True, text=True, timeout=120)
        assert "called in a dry run" not in r.stderr, r.stderr
        return r
    run.conf = conf
    return run


def answers(*lines):
    return "\n".join(lines) + "\n"


def test_walk_through_then_add_discogs_without_losing_anything(box):
    r = box(["site", "audio", "catalog", "features", "services", "status"], answers(
        "Our Records", "America/Denver",                       # site
        "1", "", "y",                                           # audio: USB input, 44100, test level
        "musicbrainz, apple", "musicbrainz", "me@example.org",  # catalog
        "y", "n", "n"))                                         # features: requests on, presence off, no shazam
    assert r.returncode == 0, r.stdout + r.stderr
    assert "peak" in r.stdout and "good level" in r.stdout
    conf = box.conf
    cfg = vc.load_config(str(conf / "needlestack.toml"))
    assert cfg["capture"]["device"] == "plughw:CARD=Device,DEV=0" and cfg["site"]["title"] == "Our Records"
    assert cfg["catalog"]["lookups"] == ["musicbrainz", "apple"] and cfg["web_api"]["requests"] is True
    secrets = (conf / "secrets.env").read_text()
    assert oct((conf / "secrets.env").stat().st_mode)[-3:] == "600" and "NEEDLESTACK_ADMIN_TOKEN=" in secrets
    unit = (conf / "needlestack-catalog.service").read_text()
    assert f"EnvironmentFile={conf}/secrets.env" in unit and "needlestack.catalog.server --listen 0.0.0.0:8081" in unit
    assert json.loads((conf / "setup.result").read_text())["dry_run"] is True
    before = json.loads((conf / "setup.state").read_text())

    r = box(["discogs"], answers("abcd1234token", "y"))            # later: add a Discogs token
    assert r.returncode == 0, r.stdout + r.stderr
    after = json.loads((conf / "setup.state").read_text())
    assert after["lookups"] == ["musicbrainz", "apple", "discogs"]
    assert {k: v for k, v in after.items() if not k.startswith(("done_", "discogs", "lookups"))} == \
           {k: v for k, v in before.items() if not k.startswith(("done_", "discogs", "lookups"))}
    secrets2 = (conf / "secrets.env").read_text()
    assert "NEEDLESTACK_DISCOGS_TOKEN=abcd1234token" in secrets2
    assert [l for l in secrets2.splitlines() if l.startswith("NEEDLESTACK_ADMIN")] == \
           [l for l in secrets.splitlines() if l.startswith("NEEDLESTACK_ADMIN")]         # same admin token
    assert "abcd1234token" not in (conf / "needlestack.toml").read_text()


def test_rerun_with_yes_keeps_every_answer(box):
    box(["site", "audio", "catalog", "features"], answers("Shelf", "UTC", "2", "48000", "n", "wikipedia", "apple", "", "n", "y", "n"))
    first = (box.conf / "needlestack.toml").read_text()
    r = box(["--yes", "site", "audio", "catalog", "features"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert (box.conf / "needlestack.toml").read_text() == first
    assert "plughw:CARD=CODEC,DEV=0" in first and 'lookups = ["wikipedia"]' in first


def test_a_bad_choice_keeps_the_old_input(box):
    box(["audio"], answers("1", "", "n"))
    r = box(["audio"], answers("9", "", "n"))
    assert r.returncode == 0 and "there's no input 9" in r.stdout
    assert json.loads((box.conf / "setup.state").read_text())["audio_device"] == "plughw:CARD=Device,DEV=0"


def test_no_inputs_is_a_hint_not_a_failure(box, tmp_path):
    (tmp_path / "bin" / "arecord").write_text("#!/bin/sh\nexit 0\n")
    r = box(["audio"])
    assert r.returncode == 0 and "no capture devices found" in r.stdout


def test_removing_the_discogs_token(box):
    box(["discogs"], answers("tok-1", "n"))
    box(["discogs"], answers("none"))
    assert "DISCOGS" not in (box.conf / "secrets.env").read_text()


def test_help():
    r = subprocess.run(["bash", str(ROOT / "setup.sh"), "--help"], capture_output=True, text=True)
    assert r.returncode == 0 and "./setup.sh discogs" in r.stdout
