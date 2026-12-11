"""needlestack.toml: an empty file is a working install; every documented key exists."""
from pathlib import Path

import pytest

import needlestack.contracts as vc

ROOT = Path(__file__).resolve().parents[2]


def test_empty_config_is_the_zero_setup_default():
    c = vc.load_config()
    assert c["identifier"]["recognizers"] == []            # local + manual only
    assert c["exposure"]["kind"] == "none"                 # LAN page, nothing exposed
    assert c["web_api"]["retention_days"] == 14
    assert not c["web_api"]["requests"] and not c["web_api"]["presence"]
    assert not any(o["enabled"] for o in c["outputs"].values())
    assert c["stack"]["ci"] in ("github", "forgejo", "none") and isinstance(c["stack"]["registry"], str)


def test_example_toml_loads():
    c = vc.load_config(ROOT / "needlestack.example.toml")
    assert c["identifier"]["recognizers"] == ["shazam"] and c["catalog"]["handful"] == 3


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
    assert c["exposure"]["kind"] == "none"
    assert c["stack"]["registry"] == "" and c["stack"]["ci"] == "none"
    assert not any(o["enabled"] for o in c["outputs"].values())
    assert c["catalog"]["lookups"] == ["musicbrainz"] and c["catalog"]["artwork"] == ["musicbrainz"]


def test_auto_commit_without_a_recognizer_is_inert_but_allowed():
    assert vc.load_config({"catalog": {"commit_rule": "handful"}})["identifier"]["recognizers"] == []


def test_sources_are_an_ordered_preference():
    c = vc.load_config({"catalog": {"lookups": ["discogs", "musicbrainz"], "artwork": ["apple", "musicbrainz"]}})
    assert c["catalog"]["lookups"][0] == "discogs" and c["catalog"]["artwork"][0] == "apple"
    assert not vc.is_valid("config", {"catalog": {"lookups": []}})
    assert not vc.is_valid("config", {"catalog": {"artwork": ["musicbrainz", "musicbrainz"]}})
