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
    assert c["stack"]["ci"] in ("github", "forgejo", "none") and c["stack"]["registry"]


def test_example_toml_loads():
    c = vc.load_config(ROOT / "needlestack.example.toml")
    assert c["identifier"]["recognizers"] == ["shazam"] and c["catalog"]["handful"] == 3


def test_partial_section_keeps_other_defaults():
    c = vc.load_config({"web_api": {"requests": True}})
    assert c["web_api"]["retention_days"] == 14 and c["web_api"]["requests"]


@pytest.mark.parametrize("section", list(vc.schema("config")["properties"]))
def test_every_section_documented(section):
    assert f"[{section}" in (ROOT / "docs" / "config.md").read_text()
