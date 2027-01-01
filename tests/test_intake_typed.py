"""Intake with lookups off: an LP's tracks typed per side travel with the record and are filed as printed; a catalog
that says lookups are off (409) isn't asked again about the same record."""
import needlestack.contracts as vc
from test_intake import GREEN, OPS, RED, page, send, svc  # noqa: F401  (the intake rig, synthetic photos)

TYPED = [{"side": "A", "text": "Call Me the Breeze 2:39\nCall the Doctor"}, {"side": "B", "text": "Magnolia 3:24"}]


def test_typed_tracks_are_kept_shown_and_filed_as_printed(svc):  # noqa: F811
    send(svc, (GREEN, (700, 600), "lp"))
    rec = page(svc)["records"][0]
    assert rec["kind"] == "LP" and "tracks" not in rec
    code, _ = svc.fileIntake(rec["id"], {"ref": "printed"})
    assert code == 409 and not svc.proposed                              # a sleeve alone, nothing typed
    body = {"tracks": TYPED}
    assert not vc.errors(OPS["updateIntake"]["request"], body)
    code, out = svc.updateIntake(rec["id"], body)
    assert code == 200 and out["tracks"] == TYPED and not vc.errors(OPS["updateIntake"]["response"], out)
    code, out = svc.fileIntake(rec["id"], {"ref": "printed"})
    p = svc.proposed[-1]
    assert code == 200 and p["tracks"] == TYPED and p["title"] == "Naturally" and p["ref"] == "printed"
    assert not vc.errors(OPS["proposeRecord"]["request"], p)


def test_typed_tracks_can_be_cleared(svc):  # noqa: F811
    send(svc, (GREEN, (700, 600), "lp"))
    rid = page(svc)["records"][0]["id"]
    svc.updateIntake(rid, {"tracks": TYPED})
    assert "tracks" not in svc.updateIntake(rid, {"tracks": None})[1]


def test_lookups_off_is_asked_once_per_record(svc):  # noqa: F811
    asked = []
    svc.lookup = lambda body: asked.append(body) or (409, {"error": "lookups are off ([catalog] lookups = []): nothing is looked up"})
    send(svc, (RED, (250, 300), "label"))
    rid = page(svc)["records"][0]["id"]
    svc._lookup(rid)                                                     # settled again (a merge, a re-read): not asked
    assert len(asked) == 1
