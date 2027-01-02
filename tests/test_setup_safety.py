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
from needlestack.identifier import setup_checks as olaf
from needlestack.setup import wizard as W
from test_setup import ROOT, SINGLE, _fake_build, _OlafCtx, box  # noqa: F401 (box: a fixture)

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
