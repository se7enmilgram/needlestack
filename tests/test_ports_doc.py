"""docs/ports.md: one row per runnable component, its ports as its setup manifest says and its Compose bind
variables as compose.yml publishes them."""
import re
from pathlib import Path

import pytest

from needlestack import setup as S

yaml = pytest.importorskip("yaml")
ROOT = Path(__file__).resolve().parents[1]
SERVICES = yaml.safe_load((ROOT / "compose.yml").read_text())["services"]
MANIFESTS = {c["name"]: c for c in S.manifests() if c.get("run")}


def rows():
    out = {}
    for line in (ROOT / "docs/ports.md").read_text().splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 6 and cells[1].isdigit():
            assert cells[0] not in out, f"{cells[0]} twice"
            out[cells[0]] = cells
    return out


def test_one_row_per_runnable_component():
    assert set(rows()) == set(MANIFESTS)


@pytest.mark.parametrize("name", sorted(MANIFESTS))
def test_row_matches_the_manifest_and_compose(name):
    _, port, status, bind, reach, _who = rows()[name]
    run = MANIFESTS[name]["run"]
    assert int(port) == run["port"] and int(status) == run.get("url_port", run["port"])
    if name not in SERVICES:
        assert bind == "not in Compose"
        return
    published = [re.match(r"\$\{(NEEDLESTACK_[A-Z_]+_BIND):-127\.0\.0\.1:\}", p).group(1) for p in SERVICES[name]["ports"]]
    assert re.findall(r"`(NEEDLESTACK_[A-Z_]+_BIND)`", bind) == published
    assert ("public" in reach) == (name == "public")          # one internet-facing component (decision 77)


def callers(name):
    """The components whose manifest needs this one's [urls] entry (needs, needs_when)."""
    url = MANIFESTS[name].get("url")
    return sorted(c["name"] for c in S.manifests() if c["name"] != name and url
                  and url in [*c.get("needs", []), *(c.get("needs_when") or {})])


@pytest.mark.parametrize("name", sorted(MANIFESTS))
def test_who_asks_names_every_component_that_needs_it(name):
    who = rows()[name][5]
    if who.startswith("every component"):
        return
    missing = [c for c in callers(name) if not re.search(rf"(?<![\w-]){re.escape(c)}(?![\w-])", who)]
    assert not missing, f"{name}: add {missing} to Who asks"
