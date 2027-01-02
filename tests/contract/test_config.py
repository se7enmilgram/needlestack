"""needlestack.toml: an empty file is a working install; every documented key exists."""
from pathlib import Path

import pytest

import needlestack.contracts as vc

ROOT = Path(__file__).resolve().parents[2]


def test_empty_config_is_the_zero_setup_default():
    c = vc.load_config()
    assert c["identifier"]["recognizers"] == []            # local + manual only
    assert c["exposure"]["cors_origins"] == []             # same-origin page, no browser calls from elsewhere
    assert c["web_api"]["retention_days"] == 14
    assert not c["web_api"]["requests"] and not c["public"]["presence"]
    assert not any(o["enabled"] for o in c["outputs"].values())


def test_example_toml_loads():
    c = vc.load_config(ROOT / "needlestack.example.toml")
    assert c["identifier"]["recognizers"] == ["shazam"] and c["catalog"]["handful"] == 3
    d = vc.load_config({})
    assert c["urls"]["stream"].endswith(":8092/stream.mp3") and c["urls"]["stream"].split(":")[-1] == d["urls"]["stream"].split(":")[-1]
    assert c["urls"]["capture"].endswith(":8084")
    assert c["capture"]["device"] == "turntable"          # the dsnoop share setup writes (decision 108)


def test_example_toml_commented_sections_load_too():
    """Every commented-out optional section is valid once uncommented, and names secrets the way setup does."""
    import re
    import tomllib
    text = (ROOT / "needlestack.example.toml").read_text()
    lines = [re.sub(r"^# ?", "", ln) for ln in text.splitlines()
             if ln.startswith("# [") or re.match(r"^# [a-z_]+ *=", ln)]
    doc = tomllib.loads("\n".join(lines))
    plain = tomllib.loads(text)
    for k, v in doc.items():                               # merge: a commented key may sit under a live section
        plain.setdefault(k, {}).update(v)
    c = vc.load_config(plain)
    assert c["ha"]["now_playing"] == "env:NEEDLESTACK_HA_NOW_PLAYING"    # ha/setup.toml's name
    assert c["intake"]["reader"]["kind"] == "openai_compat"


def test_partial_section_keeps_other_defaults():
    c = vc.load_config({"web_api": {"requests": True}})
    assert c["web_api"]["retention_days"] == 14 and c["web_api"]["requests"]


@pytest.mark.parametrize("section", list(vc.schema("config")["properties"]))
def test_every_section_documented(section):
    assert f"[{section}" in (ROOT / "docs" / "config.md").read_text()


def test_default_posture_is_local_only():
    """Decision 28: nothing in the default install talks to a recognition service or the internet at large."""
    c = vc.load_config()
    assert c["identifier"]["recognizers"] == []
    assert c["catalog"]["commit_rule"] == "never"
    assert not any(o["enabled"] for o in c["outputs"].values())
    assert c["catalog"]["lookups"] == ["musicbrainz"] and c["catalog"]["artwork"] == ["musicbrainz"]


def test_auto_commit_without_a_recognizer_is_inert_but_allowed():
    assert vc.load_config({"catalog": {"commit_rule": "handful"}})["identifier"]["recognizers"] == []


def test_sources_are_an_ordered_preference():
    c = vc.load_config({"catalog": {"lookups": ["discogs", "musicbrainz"], "artwork": ["apple", "musicbrainz"]}})
    assert c["catalog"]["lookups"][0] == "discogs" and c["catalog"]["artwork"][0] == "apple"
    assert vc.is_valid("config", {"catalog": {"lookups": [], "artwork": []}})      # offline: nothing is looked up
    assert not vc.is_valid("config", {"catalog": {"artwork": ["musicbrainz", "musicbrainz"]}})


def test_capture_tap_is_on_by_default_and_a_boolean():
    """[capture] tap: the session tap (/capture.pcm). Setup runs capture only with encode or tap."""
    assert vc.load_config()["capture"]["tap"] is True
    assert vc.load_config({"capture": {"tap": False}})["capture"]["tap"] is False
    assert vc.errors("config", {"capture": {"tap": "no"}})
    assert "`tap`" in (ROOT / "docs" / "config.md").read_text().split("| `[capture]` |")[1].split("\n")[0]
