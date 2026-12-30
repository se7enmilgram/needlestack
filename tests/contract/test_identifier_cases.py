"""Identifier decision cases (docs/identifier.md): the fixtures are well formed, the spec and the fixtures list the
same cases, and every identifier implementation that exists decides each case as the fixture says.

The cases need no audio. An implementation plugs in by providing a module with any of these functions (a kind
whose function is missing is skipped for that implementation):

    title_match(given) -> {"hit": 0|1|2}
    record_resolution(given) -> {"record_id": str|None, "side": str|None}
    segmentation(given) -> {"plays": [...]}
    take_quality(given) -> {"tracks": [...], "coverage": float|None, "verdict": str}
    side_sequence(given) -> {"steps": [{"record_id": str|None, "side": str|None, "settled": bool}, ...]}
"""
import importlib
import re
from pathlib import Path

import pytest

import needlestack.contracts as vc

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "docs" / "identifier.md"
CASES = vc.examples("identifier_case")
IMPLEMENTATIONS = ["needlestack.identifier.cases"]   # the identifier's decision core, case by case (another identifier: add its module)


def spec_index():
    """Case names in the spec's "Decision cases" table."""
    text = SPEC.read_text().split('<a id="cases"></a>', 1)[1].split("\n## ", 1)[0]
    return re.findall(r"^\| `([a-z0-9-]+)` \|", text, re.M)


def test_there_are_cases():
    assert len(CASES) >= 20


@pytest.mark.parametrize("name", sorted(CASES))
def test_case_is_named_after_its_file(name):
    assert CASES[name]["case"] == name


def test_spec_and_fixtures_list_the_same_cases():
    listed = spec_index()
    assert len(listed) == len(set(listed)), "a case is listed twice"
    assert set(listed) == set(CASES), {"in the spec only": sorted(set(listed) - set(CASES)),
                                       "fixtures only": sorted(set(CASES) - set(listed))}


@pytest.mark.parametrize("name", sorted(CASES))
def test_section_exists_in_the_spec(name):
    assert f'<a id="{CASES[name]["section"]}"></a>' in SPEC.read_text()


@pytest.mark.parametrize("name", sorted(CASES))
def test_case_is_cited_where_its_rule_is(name):
    """Cases with an incident origin are cited in the rule's prose, not only in the index."""
    c = CASES[name]
    if c["origin"] == "synthetic":
        pytest.skip("synthetic")
    body = SPEC.read_text().split('<a id="cases"></a>', 1)[0]
    assert f"`{name}`" in body


def _close(got, want, tol):
    if want is None or got is None:
        return got is want
    return abs(got - want) <= tol


def _decide(impl, c):
    fn = getattr(impl, c["kind"], None)
    if fn is None:
        pytest.skip(f"{impl.__name__} has no {c['kind']}")
    got, want = fn(c["given"]), c["expect"]
    if c["kind"] == "take_quality":
        assert got["verdict"] == want["verdict"]
        assert [(t["pos"], t["verdict"]) for t in got["tracks"]] == [(t["pos"], t["verdict"]) for t in want["tracks"]]
        assert _close(got["coverage"], want["coverage"], want["coverage_tol"])
    else:
        assert got == want


@pytest.mark.parametrize("module", IMPLEMENTATIONS)
@pytest.mark.parametrize("name", sorted(CASES))
def test_implementation_decides_the_case(module, name):
    try:
        impl = importlib.import_module(module)
    except ModuleNotFoundError:
        pytest.skip(f"{module} not built yet")
    _decide(impl, CASES[name])
