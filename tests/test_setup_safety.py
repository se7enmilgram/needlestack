"""Setup's files: secrets.env / public.env read back exactly (systemd's rules, never a shell), {data} always expanded
(no relative path into the checkout), the shared input at what the card takes, and the level test before
/etc/asound.conf is installed."""
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from needlestack import cli, envfile
from needlestack import setup as S
from needlestack.archive import setup_checks as audio
from needlestack.identifier import setup_checks as olaf
from needlestack.setup import wizard as W
from test_setup import HW_48K_24, ROOT, SINGLE, _fake_build, _OlafCtx, box, tone  # noqa: F401 (box: a fixture)

# Every character a shell, systemd or Compose treats specially, alone and together.
NASTY = ["it's mine", 'say "hi"', "$HOME", "a b", "#not a comment", "back\\slash", "`id`", "$(touch pwned)",
         "tab\there", "  lead and trail  ", ";semi", "=eq=", "trailing\\", "mix 'q' \"d\" $v ${v} `b` \\ # ;",
         "plain-tok_123", "ünïcode ✓"]


# ---------- envfile: the writer and a parser by systemd's rules ----------

@pytest.mark.parametrize("value", NASTY)
def test_every_value_reads_back_exactly(value, tmp_path):
    text = envfile.dumps({"K": value})
    assert envfile.loads(text) == {"K": value}, text
    assert "\n" not in text.rstrip("\n")                          # one line each


@pytest.mark.parametrize("value", NASTY)
def test_a_posix_shell_reads_them_the_same_and_runs_nothing(value, tmp_path):
    """Not how anything reads them now (the CLI parses the file itself), but systemd's quoting is the shell's: the
    same value, and $(...) or a backtick never runs."""
    f = tmp_path / "secrets.env"
    f.write_text(envfile.dumps({"K": value}))
    r = subprocess.run(["sh", "-c", '. "$1"; printf %s "$K"', "sh", str(f)], capture_output=True, text=True,
                       cwd=tmp_path, env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "v": "EXPANDED"})
    assert r.returncode == 0 and r.stdout == value, (r.stdout, r.stderr)
    assert not (tmp_path / "pwned").exists()


def test_the_parser_follows_systemds_rules():
    """systemd.exec(5), EnvironmentFile=: written by hand, the way a person might."""
    text = ("# a comment\n"
            "; another\n"
            "\n"
            "A=  x  y  \n"                    # unquoted: outer whitespace dropped, inner kept
            "B='x'\"y\"\n"                    # quoted parts join
            'C="a\\$b\\q\\"c\\\\"\n'          # in "...": \$ \" \\ kept as the character, \q as written
            "D=a\\\nb\n"                      # backslash-newline continues the line
            "E=it's\n"                        # a quote inside an unquoted value stays
            'F="two\nlines"\n'                # a quoted value may span lines
            "G=\n"
            "H = spaced\n"
            "no equals sign here\n"
            "I='$(x) `y` \\n'\n")             # '...' verbatim
    assert envfile.loads(text) == {"A": "x  y", "B": "xy", "C": 'a$b\\q"c\\', "D": "ab", "E": "it's",
                                   "F": "two\nlines", "G": "", "H": "spaced", "I": "$(x) `y` \\n"}


def test_newlines_are_refused():
    for v in ("a\nb", "a\rb", "a\0b"):
        with pytest.raises(ValueError):
            envfile.dumps({"K": v})
    with pytest.raises(ValueError):
        envfile.dumps({"not a name": "x"})


def test_write_is_mode_600_from_the_start(tmp_path):
    f = tmp_path / "conf/secrets.env"
    envfile.write(f, {"K": "it's"})
    assert oct(f.stat().st_mode & 0o777) == "0o600" and envfile.load(f) == {"K": "it's"}
    assert not list(f.parent.glob("*.tmp"))


# ---------- the wizard writes them, the CLI reads them ----------

def test_setup_keeps_a_nasty_secret_exactly_in_secrets_env_and_public_env(box):
    pw = "it's $(touch pwned) `id` #1 \\ \"q\" $HOME"
    assert box(answers={**SINGLE, "NEEDLESTACK_RELAY_PASSWORD": pw}) == 0, box.out
    assert envfile.load(box.conf / "secrets.env")["NEEDLESTACK_RELAY_PASSWORD"] == pw
    before = box.secrets()
    assert box("--yes") == 0, box.out                               # a re-run reads it back and keeps it
    assert box.secrets() == before
    sec = envfile.load(box.conf / "secrets.env")
    sec["NEEDLESTACK_ICECAST_ADMIN_PASSWORD"] = pw                  # one public reads too
    envfile.write(box.conf / "secrets.env", sec)
    assert box("--yes") == 0, box.out
    assert envfile.load(box.conf / "public.env")["NEEDLESTACK_ICECAST_ADMIN_PASSWORD"] == pw
    assert oct((box.conf / "public.env").stat().st_mode & 0o777) == "0o600"


def test_a_secret_with_a_line_break_is_not_saved(box):
    assert box(answers={**SINGLE, "NEEDLESTACK_RELAY_PASSWORD": "one\ntwo"}) == 0, box.out
    assert "not saved: it has a line break" in box.out
    assert "NEEDLESTACK_RELAY_PASSWORD" not in envfile.load(box.conf / "secrets.env")


def test_the_cli_reads_the_env_file_itself(tmp_path, monkeypatch):
    f = tmp_path / "secrets.env"
    envfile.write(f, {"NEEDLESTACK_ADMIN_TOKEN": "it's $(x)", "NEEDLESTACK_DISCOGS_TOKEN": "d"})
    monkeypatch.delenv("NEEDLESTACK_ADMIN_TOKEN", raising=False)
    monkeypatch.setenv("NEEDLESTACK_DISCOGS_TOKEN", "given")       # set already: it wins
    monkeypatch.setenv("NEEDLESTACK_ENV_FILE", str(f))
    assert cli.main(["setup", "--list"], out=io.StringIO()) == 0
    assert os.environ["NEEDLESTACK_ADMIN_TOKEN"] == "it's $(x)" and os.environ["NEEDLESTACK_DISCOGS_TOKEN"] == "given"


def test_the_wrapper_never_sources_secrets_env(tmp_path):
    """~/.local/bin/needlestack did `set -a; . secrets.env`: a passphrase with a quote broke every call (dash) and
    $(...) ran. Now it only names the file; an old unquoted line reads the way systemd reads it."""
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin/python").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    (venv / "bin/needlestack").write_text(
        f'#!/bin/sh\nexec "{sys.executable}" -c "import io, os; from needlestack import cli; '
        "cli.main(['setup', '--list'], out=io.StringIO()); print(os.environ['NEEDLESTACK_ADMIN_TOKEN'])\"\n")
    for p in (venv / "bin").iterdir():
        p.chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path), "NEEDLESTACK_VENV": str(venv), "NEEDLESTACK_SETUP_NO_INSTALL": "1",
           "PYTHONPATH": str(ROOT / "src")}
    env.pop("NEEDLESTACK_ADMIN_TOKEN", None)
    r = subprocess.run(["bash", str(ROOT / "setup.sh"), "--list"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    wrapper = tmp_path / ".local/bin/needlestack"
    assert "secrets.env" in wrapper.read_text() and ". \"" not in wrapper.read_text()
    conf = tmp_path / ".config/needlestack"
    (conf / "secrets.env").write_text("NEEDLESTACK_ADMIN_TOKEN=it's $(touch pwned)\n")    # as the old setup wrote it
    r = subprocess.run(["sh", str(wrapper)], env=env, capture_output=True, text=True, timeout=60, cwd=tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip() == "it's $(touch pwned)" and not (tmp_path / "pwned").exists()


# ---------- {data}: always expanded, never a relative path ----------

def test_olaf_dir_expands_data_and_refuses_a_relative_path(tmp_path, monkeypatch):
    from needlestack.identifier import olaf_build as ob
    monkeypatch.setattr(ob, "missing", lambda: [])
    ctx = _OlafCtx(tmp_path)
    a = olaf.olaf_dir("{data}/olaf", ctx, build=_fake_build)
    assert isinstance(a, S.Answer) and a.value == str(tmp_path / "data/olaf") and a.note == "Olaf f6f7cbefb504"
    assert (tmp_path / "data/olaf/libolaf.so").exists()
    for rel in ("olaf", "{data", "./x/olaf"):
        with pytest.raises(S.SetupCheckFailed, match="relative path"):
            olaf.olaf_dir(rel, ctx, build=_fake_build)
    with pytest.raises(S.SetupCheckFailed, match="data directory"):
        olaf.olaf_dir("{data}/olaf", None)


def test_answers_expand_data_at_any_depth(tmp_path):
    f = tmp_path / "answers.json"
    f.write_text(json.dumps({"identifier.olaf_dir": "{data}/olaf", "n": 3, "flag": True,
                             "publisher.targets": [{"kind": "dir", "path": "{data}/site"}],
                             "deep": {"list": ["{data}/a", {"b": "{data}/b"}]}}))
    a = W._load_answers(str(f), Path("/srv/ns"))
    assert a == {"identifier.olaf_dir": "/srv/ns/olaf", "n": 3, "flag": True,
                 "publisher.targets": [{"kind": "dir", "path": "/srv/ns/site"}],
                 "deep": {"list": ["/srv/ns/a", {"b": "/srv/ns/b"}]}}
    t = tmp_path / "answers.toml"
    t.write_text('[["publisher.targets"]]\nkind = "dir"\npath = "{data}/site"\n')
    assert W._load_answers(str(t), Path("/srv/ns")) == {"publisher.targets": [{"kind": "dir", "path": "/srv/ns/site"}]}


def test_a_typed_answer_expands_data_too():
    io_ = W.IO(answers={}, inp=io.StringIO("{data}/olaf\n\n"), out=io.StringIO(), data=Path("/srv/ns"))
    assert io_.ask("identifier.olaf_dir", "Olaf's directory") == "/srv/ns/olaf"
    assert io_.ask("x", "Enter keeps", "{data}/kept") == "{data}/kept"   # a default is shown, not rewritten


def test_the_minimal_answers_build_olaf_under_the_data_dir(box, tmp_path, monkeypatch):
    from test_setup import _minimal
    assert _minimal(box, tmp_path, monkeypatch) == 0, box.out
    data = box.conf.parent.parent / ".local/share/needlestack"
    assert (data / "olaf/libolaf.so").exists() and box.cfg()["identifier"]["olaf_dir"] == str(data / "olaf")


# ---------- the shared input: what the card takes ----------

def test_hw_params_are_read():
    p = audio.hw_params(HW_48K_24)
    assert p == {"formats": ["S24_3LE"], "rates": (48000, 48000), "channels": (2, 2)}
    p = audio.hw_params("FORMAT:  S16_LE S24_3LE\nCHANNELS: [1 2]\nRATE: (44099 48001)\n")
    assert p == {"formats": ["S16_LE", "S24_3LE"], "rates": (44100, 48000), "channels": (1, 2)}


@pytest.mark.parametrize("dump,prefer,want", [
    (HW_48K_24, None, ("S24_3LE", 48000, 2)),
    (HW_48K_24, 44100, ("S24_3LE", 48000, 2)),                       # set before, but the card can't
    ("FORMAT: S16_LE S24_3LE\nCHANNELS: 2\nRATE: [44100 48000]\n", None, ("S16_LE", 48000, 2)),
    ("FORMAT: S16_LE S24_3LE\nCHANNELS: 2\nRATE: [44100 48000]\n", 44100, ("S16_LE", 44100, 2)),
    ("FORMAT: S16_LE\nCHANNELS: 2\nRATE: 44100\n", None, ("S16_LE", 44100, 2)),
    ("FORMAT: S32_LE\nCHANNELS: 4\nRATE: 96000\n", None, ("S32_LE", 96000, 4)),
    ("FORMAT: S16_LE\nCHANNELS: 1\nRATE: 48000\n", None, ("S16_LE", 48000, 1)),
])
def test_card_format(dump, prefer, want):
    assert audio.card_format("hw:CARD=X,DEV=0", prefer, dump=lambda hw: dump)[:3] == want


def test_a_busy_card_keeps_the_rate_set_and_says_so():
    fmt, rate, ch, note = audio.card_format("hw:CARD=X,DEV=0", 44100, dump=lambda hw: "arecord: Device or resource busy")
    assert (fmt, rate, ch) == ("S16_LE", 44100, 2) and "couldn't read" in note


def test_asound_conf_runs_dsnoop_at_the_cards_own_format():
    a = audio.asound_conf("plughw:CARD=Device,DEV=0", 48000, fmt="S24_3LE", channels=2)
    assert "format S24_3LE" in a and "rate 48000" in a and "channels 2" in a and 'pcm "hw:CARD=Device,DEV=0"' in a
    b = audio.asound_conf("plughw:CARD=Device,DEV=0", 44100)
    key = lambda t: next(ln.split()[1] for ln in t.splitlines() if "ipc_key" in ln)   # noqa: E731
    assert key(a) != key(b) and key(b) == key(audio.asound_conf("plughw:CARD=Device,DEV=0", 44100))


def test_a_rate_set_by_hand_stays_when_the_card_takes_it(box, monkeypatch):
    monkeypatch.setattr(audio, "_dump_hw_params", lambda hw: "FORMAT: S16_LE\nCHANNELS: 2\nRATE: [44100 48000]\n")
    box.toml.parent.mkdir(parents=True)
    box.toml.write_text("[capture]\nsample_rate = 44100\n")
    assert box(answers=SINGLE) == 0, box.out
    assert box.cfg()["capture"]["sample_rate"] == 44100 and "rate 44100" in (box.conf / "asound.conf").read_text()


def test_the_minimal_answers_pin_no_rate():
    import tomllib
    assert "capture.sample_rate" not in tomllib.loads((ROOT / "examples/minimal-offline.answers.toml").read_text())
    assert not any(a["key"] == "capture.sample_rate" for c in S.manifests() for a in c.get("ask", []) if a.get("key"))


# ---------- the level test, the first time ----------

def test_the_first_level_test_records_from_the_card_itself(box, tmp_path, monkeypatch):
    """[capture] device became "turntable" but /etc/asound.conf is installed only at the end: arecord couldn't open it,
    so a first run's level test always failed. Until then it records the card (plughw converts)."""
    from needlestack.identifier import olaf_build as ob
    monkeypatch.setattr(ob, "missing", lambda: [])
    monkeypatch.setattr(ob, "build", _fake_build)
    seen, real = [], subprocess.run

    def run(cmd, *a, **k):
        if cmd[0] != "arecord":
            return real(cmd, *a, **k)
        seen.append(cmd)
        tone(Path(cmd[-1]), 0.3)
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(audio.subprocess, "run", run)
    answers = {**SINGLE, "test:capture.level": True, "identifier.olaf_dir": "{data}/olaf", "identifier.olaf_dir:build": True}
    assert box("--olaf-src", str(tmp_path / "usb/Olaf"), answers=answers, dry=False) == 0, box.out
    assert seen and seen[0][seen[0].index("-D") + 1] == "plughw:CARD=Device,DEV=0", seen
    assert seen[0][seen[0].index("-r") + 1] == "48000" and "good level" in box.out
    assert box.cfg()["capture"]["device"] == "turntable"
    seen.clear()                                                    # installed (as the end of the run does): the name
    (Path(box.env["NEEDLESTACK_ASOUND_CONF"])).write_text((box.conf / "asound.conf").read_text())
    assert box("capture", answers={"test:capture.level": True}, dry=False) == 0, box.out
    assert seen[0][seen[0].index("-D") + 1] == "turntable"
