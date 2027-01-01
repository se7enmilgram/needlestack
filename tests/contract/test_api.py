"""contracts/api/openapi.json: every operation documented, typed, fixtured, and access-controlled."""
from pathlib import Path

import pytest

import needlestack.contracts as vc

ROOT = Path(__file__).resolve().parents[2]
OPS = vc.operations()
BY_ID = {o["id"]: o for o in OPS}
COMPONENTS = {"public", "web-api", "identifier", "catalog", "sessions", "capture", "intake", "prints", "archive", "stream", "any"}


def fixtures(op_id, prefix, valid=True):
    return {k: v for k, v in vc.examples(f"api/{op_id}", valid).items() if k.split(".")[0] == prefix}


def test_operation_ids_unique():
    assert len(BY_ID) == len(OPS)


@pytest.mark.parametrize("op", OPS, ids=lambda o: o["id"])
def test_operation_shape(op):
    assert op["component"] in COMPONENTS
    assert op["access"] in ("lan", "public", "admin")
    assert op["status"], "needs a 2xx response"
    assert (op["access"] == "admin") == bool(op["security"]), "admin <=> bearer security"
    if op["access"] == "admin":
        assert "401" in op["errors"]
    if op["request"]:
        assert "422" in op["errors"], "anything with a body can be invalid"


@pytest.mark.parametrize("op", OPS, ids=lambda o: o["id"])
def test_operation_is_documented(op):
    doc = (ROOT / "docs" / "api.md").read_text()
    assert f"`{op['id']}`" in doc and f"{op['method']} {op['path']}" in doc


@pytest.mark.parametrize("op", [o for o in OPS if o["request"]], ids=lambda o: o["id"])
def test_request_fixtures(op):
    good, bad = fixtures(op["id"], "request"), fixtures(op["id"], "request", valid=False)
    assert good and bad, "request bodies need valid and invalid fixtures"
    for name, body in good.items():
        assert not vc.errors(op["request"], body), name
    for name, body in bad.items():
        assert vc.errors(op["request"], body), f"{name} should be rejected"


@pytest.mark.parametrize("op", [o for o in OPS if o["response"]], ids=lambda o: o["id"])
def test_response_fixtures(op):
    good = fixtures(op["id"], "response")
    assert good, "JSON responses need a fixture"
    for name, body in good.items():
        assert not vc.errors(op["response"], body), name


def test_no_fixture_dirs_for_unknown_operations():
    d = vc.EXAMPLES / "api"
    assert {p.name for p in d.iterdir() if p.is_dir()} <= set(BY_ID)


def test_default_exposure_is_public_operations_only():
    pub = vc.load_config()["exposure"]["public_operations"]
    assert pub and all(BY_ID[i]["access"] == "public" for i in pub)


def test_only_the_public_component_faces_the_internet():
    """Decision 77: public and private live on different components."""
    shared = {"getSharedSession", "getSharedAudio"}     # session share links: token-gated, move behind public next
    assert {o["component"] for o in OPS if o["access"] == "public" and o["id"] not in shared} == {"public"}
    assert all(o["access"] == "public" for o in OPS if o["component"] == "public")
    with pytest.raises(vc.ContractError):
        vc.load_config({"exposure": {"public_operations": ["getEvents"]}})     # web-api's full log stays home


def test_admin_operation_can_never_be_exposed():
    with pytest.raises(vc.ContractError):
        vc.load_config({"exposure": {"public_operations": ["getPublicNow", "labelPlay"]}})


def test_zero_setup_path_labels_by_name():
    """The low-effort default: label or announce with just artist + title, no catalog needed."""
    def by_name(b):
        r = b.get("record", b)
        return "artist" in r and "record_id" not in r
    for op in ("labelPlay", "announce", "answerQuestion"):
        assert any(by_name(b) for b in fixtures(op, "request").values()), op
    assert not vc.errors("api#/$defs/record_choice", {"artist": "Mountain", "title": "Twin Peaks"})


def test_catalog_fills_from_links():
    ok = vc.examples("api/addRecord")
    assert not vc.errors("api#/$defs/add_record", ok["request.musicbrainz-link"])
    assert not vc.errors("api#/$defs/add_record", ok["request.discogs-link"])
    assert "importMusicbrainz" in BY_ID and "importDiscogs" in BY_ID
