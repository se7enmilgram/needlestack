"""The contracts themselves: schemas are well-formed, fixtures say what they claim, docs keep up."""
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

import vinyl_contracts as vc

ROOT = Path(__file__).resolve().parents[2]
VALID = [(k, n) for k in vc.kinds() for n in vc.examples(k)]
INVALID = [(k, n) for k in vc.kinds() for n in vc.examples(k, valid=False)]


@pytest.mark.parametrize("kind", vc.kinds())
def test_schema_is_well_formed(kind):
    Draft202012Validator.check_schema(vc.schema(kind))


@pytest.mark.parametrize("kind", vc.kinds())
def test_every_schema_has_valid_and_invalid_examples(kind):
    assert vc.examples(kind), f"no valid examples for {kind}"
    assert vc.examples(kind, valid=False), f"no invalid examples for {kind}"


@pytest.mark.parametrize("kind,name", VALID)
def test_valid_example(kind, name):
    vc.validate(kind, vc.examples(kind)[name])


@pytest.mark.parametrize("kind,name", INVALID)
def test_invalid_example_is_rejected(kind, name):
    assert not vc.is_valid(kind, vc.examples(kind, valid=False)[name])


@pytest.mark.parametrize("etype", vc.EVENT_TYPES)
def test_every_event_type_has_an_example(etype):
    assert any(e["type"] == etype for e in vc.examples("event").values())


@pytest.mark.parametrize("etype", vc.EVENT_TYPES)
def test_every_event_type_is_documented(etype):
    assert f"`{etype}`" in (ROOT / "docs" / "events.md").read_text()


def test_every_event_type_has_a_data_schema():
    branches = {b["if"]["properties"]["type"]["const"] for b in vc.schema("event")["allOf"]}
    assert branches == set(vc.EVENT_TYPES)


def test_fixture_seqs_are_unique():
    seqs = [e["seq"] for e in vc.examples("event").values()]
    assert len(seqs) == len(set(seqs))


def test_schemas_are_canonical_json():
    for p in (ROOT / "contracts" / "schemas").glob("*.json"):
        json.loads(p.read_text())   # parse error = broken contract file
