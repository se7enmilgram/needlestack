"""Intake and lookups (decision 73): a record is looked up once it's read (and again when what it's looked up by
changes); a photo taken for a Review item is one record, looked up for that item; filing passes the pick on."""
import pytest

import needlestack.contracts as vc
from test_intake import BLUE, GREEN, OPS, RED, page, send, svc  # noqa: F401  (the intake rig, synthetic photos)


@pytest.fixture
def looks(svc):  # noqa: F811
    asked = []
    svc.lookup = lambda body: asked.append(body) or (202, {"for": body["for"], "status": "running"})

    def propose(body):
        svc.proposed.append(body)
        return 200, {"record_id": "local:41", "status": "confirmed", "artist": body.get("artist", "?"), "title": "?", "matched": True}
    svc.propose = propose
    return asked


def test_a_read_record_is_looked_up_once_and_again_when_you_change_it(svc, looks):  # noqa: F811
    send(svc, (RED, (250, 300), "label"))
    rec = page(svc)["records"][0]
    assert len(looks) == 1 and not vc.errors(OPS["lookupRecord"]["request"], looks[0])
    b = looks[0]
    assert b["for"] == f"intake:{rec['id']}" and b["intake"] == rec["id"] and b["catno"] == "BUY 50 A" and b["kind"] == '7"'
    assert b["songs"] == ["Reasons to Be Cheerful, Part 3"] and b["photo"]["file"] == rec["sides"][0]["crop"] and "item" not in b
    svc.updateIntake(rec["id"], {"shelf": "45s crate"})                  # the shelf isn't looked up by: not again
    assert len(looks) == 1
    svc.updateIntake(rec["id"], {"catno": "BUY 50"})
    assert len(looks) == 2 and looks[1]["catno"] == "BUY 50"


def test_a_photo_for_a_review_item_is_one_record_looked_up_for_that_item(svc, looks):  # noqa: F811
    svc.reader.next.append([{"box": [200, 250, 300, 350], "type": "label", "rotation": 0},
                            {"box": [500, 100, 900, 500], "type": "cover", "rotation": 0}])
    from test_intake import photo
    code, out = svc.uploadIntakePhoto(photo((RED, (250, 300), "label"), (GREEN, (700, 300), "cover")), review="q-12")
    assert code == 202
    assert page(svc)["photos"][0]["review"] == "q-12"
    svc.drain()
    recs = page(svc)["records"]
    assert len(recs) == 1 and recs[0]["review"] == "q-12" and recs[0]["kind"] == "LP" and len(recs[0]["sides"]) == 2
    b = looks[-1]
    assert b["for"] == "review:q-12" and b["item"] == "q-12" and b["intake"] == recs[0]["id"]
    assert svc.uploadIntakePhoto(photo((RED, (250, 300), "label")), review="q 12; drop")[0] == 422


def test_filing_passes_the_pick_and_the_review_item_on(svc, looks):  # noqa: F811
    svc.reader.next.append([{"box": [100, 100, 400, 500], "type": "label", "rotation": 0}])
    from test_intake import photo
    svc.uploadIntakePhoto(photo((BLUE, (250, 300), "label")), review="cand-local:77")
    svc.drain()
    rec = page(svc)["records"][0]
    code, out = svc.fileIntake(rec["id"], {"ref": "discogs:90010", "played_side": "B"})
    assert code == 200 and out["status"] == "filed"
    p = svc.proposed[-1]
    assert p["ref"] == "discogs:90010" and p["review"] == "cand-local:77" and p["side"] == "B"
    assert not vc.errors(OPS["proposeRecord"]["request"], p)
    send(svc, (RED, (250, 300), "label"))
    plain = next(r for r in page(svc)["records"] if r["status"] == "open")
    svc.updateIntake(plain["id"], {"artist": None})
    code, _ = svc.fileIntake(plain["id"], {"ref": "rg:80df0f1b-4ce7-348a-aa1b-0d31ebff111a"})   # a pick needs no artist
    assert code == 200 and "artist" not in svc.proposed[-1] and "review" not in svc.proposed[-1]


def test_a_singles_picture_sleeve_is_looked_up_by_its_title_as_a_song_and_every_number_read(svc, looks):  # noqa: F811
    send(svc, (RED, (250, 300), "label"), (GREEN, (700, 600), "cover"))    # a sleeve beside a label, its size: a 7"
    sleeve = next(b for b in looks if b.get("title") == "Naturally")
    assert sleeve["kind"] == '7"' and sleeve["songs"] == ["Naturally"] and not vc.errors(OPS["lookupRecord"]["request"], sleeve)
    label = next(b for b in looks if b.get("catno") == "BUY 50 A")
    assert label["numbers"] == ["BUY 50 A"]
