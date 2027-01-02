"""proposeRecord (decisions 59, 97): a record read from a photo is added to your records at once, already-owned ones
aren't added twice, and your photo of it is a cover option (the cover when the source has none)."""
import io
import re
import urllib.request
from pathlib import Path

import pytest

from test_catalog_review import NAT, NATURALLY
from test_catalog_service import TOKEN, Rig  # noqa: F401

JPG = (Path(__file__).parent / "fixtures" / "sources" / "cover.jpg").read_bytes()
SINGLE = {"artist": "Ian Dury and the Blockheads", "kind": '7"', "label": "Stiff", "catno": "BUY 50 A", "shelf": "45s crate",
          "sides": [{"side": "A", "title": "Reasons to Be Cheerful, Part 3"}, {"side": "B", "title": "Common as Muck"}],
          "photo": {"file": "11-r0.jpg"}}


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("NEEDLESTACK_ADMIN_TOKEN", TOKEN)
    r = Rig(tmp_path)
    r.svc.store.add(NATURALLY)
    r.net.overrides = [(re.compile(r"musicbrainz\.org/ws/2/release-group\?"), "mb-search-empty.json")]
    r.fetched = []
    real = urllib.request.urlopen

    def urlopen(req, *a, **k):                       # the intake component, faked: it serves one crop
        url = req if isinstance(req, str) else req.full_url
        if url.startswith("http://intake:8085/"):
            r.fetched.append(url)
            return Resp(JPG)
        return real(req, *a, **k)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    yield r
    r.stop()


def test_a_single_no_source_has_is_made_from_its_labels_with_your_photo_as_cover(rig):
    code, _, out = rig.call("POST", "/proposals", SINGLE, op="proposeRecord")
    assert code == 200 and out["status"] == "confirmed" and out["matched"] is False
    r = rig.svc.store.get(out["record_id"])
    assert r["status"] == "confirmed" and r["kind"] == '7"' and r["rpm"] == 45 and r["shelf"] == "45s crate"
    assert r["title"] == "Reasons to Be Cheerful, Part 3 / Common as Muck"
    assert [(t["n"], t["title"]) for t in r["tracks"]] == [("A", "Reasons to Be Cheerful, Part 3"), ("B", "Common as Muck")]
    assert r["cover"].startswith("covers/") and rig.fetched == ["http://intake:8085/intake/crops/11-r0.jpg"]
    assert "from your photo: Ian Dury and the Blockheads – Reasons to Be Cheerful, Part 3 / Common as Muck (Stiff BUY 50 A)" in r["evidence"]
    _, _, page = rig.call("GET", "/review", token=None, op="listReview")       # filed is yours: Review doesn't ask again
    assert not any(i["id"] == "cand-" + r["id"] for i in page["items"])
    _, _, opts = rig.call("GET", f"/records/{r['id']}/covers", op="listCoverOptions")
    assert [o["id"] for o in opts["options"]] == ["current"]                  # the photo IS the cover: offered once


def test_your_photo_is_an_option_beside_a_found_cover_and_can_be_chosen(rig):
    code, _, out = rig.call("POST", "/proposals", SINGLE, op="proposeRecord")
    rid = out["record_id"]
    rig.svc.store.update(rid, cover="covers/elsewhere.jpg")                    # as if the source had one
    _, _, opts = rig.call("GET", f"/records/{rid}/covers", op="listCoverOptions")
    photo = next(o for o in opts["options"] if o["id"] == "photo")
    assert photo["source"] == "photo" and photo["label"] == "your photo of it"
    code, _, a = rig.call("POST", f"/records/{rid}/cover", {"option": "photo"}, op="setCover")
    assert code == 200 and a["cover"] == photo["url"]


def test_already_yours_is_never_added_twice(rig):
    lp = {"artist": "J.J. Cale", "kind": "LP", "title": "Naturally", "sides": []}
    assert rig.call("POST", "/proposals", lp, op="proposeRecord")[2] == {
        "record_id": NAT, "status": "owned", "artist": "J.J. Cale", "title": "Naturally", "matched": True,
        "evidence": ["from your photo: J.J. Cale – Naturally"]}
    side = {"artist": "J.J. Cale", "kind": "LP", "sides": [{"title": "Call Me the Breeze"}]}       # an LP label
    assert rig.call("POST", "/proposals", side, op="proposeRecord")[2]["status"] == "owned"
    assert not rig.fetched


def test_an_lp_no_source_knows_is_refused_with_the_way_forward(rig):
    code, _, out = rig.call("POST", "/proposals", {"artist": "Nobody Known", "kind": "LP", "title": "Nothing Here", "sides": []},
                            op="proposeRecord")
    assert code == 404 and "needlestack add" in out["error"]
    assert rig.call("POST", "/proposals", {"artist": "x", "kind": "LP", "sides": []})[0] == 422             # nothing read
    assert rig.call("POST", "/proposals", SINGLE, token=None)[0] == 401


def test_covers_are_written_whole_or_not_at_all(rig, monkeypatch):
    from needlestack import durable
    seen, real = [], durable.write_bytes
    monkeypatch.setattr(durable, "write_bytes", lambda p, d: (seen.append(Path(p).name), real(p, d))[1])
    code, _, out = rig.call("POST", "/proposals", SINGLE, op="proposeRecord")           # your photo: the cover
    assert code == 200 and len(seen) == 1 and seen[0].endswith(".jpg")
    assert not [p for p in rig.svc.covers.iterdir() if p.name.endswith(".tmp")]
