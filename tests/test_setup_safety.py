"""Setup's files: secrets.env / public.env read back exactly (systemd's rules, never a shell), {data} always expanded
(no relative path into the checkout), the shared input at what the card takes, and the level test before
/etc/asound.conf is installed."""
import io
import json
from pathlib import Path

import pytest

from needlestack import setup as S
from needlestack.identifier import setup_checks as olaf
from needlestack.setup import wizard as W
from test_setup import _fake_build, _OlafCtx, box  # noqa: F401 (box: a fixture)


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
