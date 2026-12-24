"""needlestack.identifier.matcher beyond the decision cases: config wiring and the reasons it gives."""
import needlestack.contracts as vc
from needlestack.identifier.matcher import DEFAULTS, SideMatcher

DS = {"id": "rg:x", "artist": "Das EFX", "title": "Dead Serious",
      "tracks": [{"n": str(i), "title": t} for i, t in enumerate(["Mic Checka", "Jussummen", "They Want EFX"], 1)]}
OTHER = {"id": "rg:y", "artist": "Das EFX", "title": "Straight Up Sewaside",
         "tracks": [{"n": "A1", "title": "Intro"}, {"n": "A2", "title": "Check It Out"}]}


def test_defaults_are_the_config_schema_defaults():
    ident = vc.load_config({})["identifier"]
    assert {k: ident[k] for k in DEFAULTS} == DEFAULTS


def test_config_keys_change_the_rules():
    m = SideMatcher.from_config([DS], {"recognizers": ["shazam"], "settled_fit": 1})
    assert m.heard("shazam", "Mic Checka", "Das EFX")["settled"]
    assert m.heard("shazam", "Somebody's Song", "Otis Redding")["record_id"] == "rg:x"   # settled: kept


def test_reasons():
    m = SideMatcher([DS, OTHER], recognizers=["acoustid"])
    assert "not an enabled source" in m.heard("shazam", "Mic Checka", "Das EFX")["why"]
    assert m.heard("acoustid", "Mic Checka", "Das EFX")["why"] == "1 song in order on Dead Serious"
    assert m.heard("acoustid", "Jussummen", "Das EFX")["why"] == "2 songs in order on Dead Serious"
    assert m.heard("acoustid", "Stray", "Nobody")["why"].startswith("Nobody - Stray is on none of your records: keeping")
    s = m.heard("acoustid", "Stray Two", "Nobody")
    assert (s["record_id"], s["why"]) == (None, "dropped Dead Serious (2 songs aren't on it)")
    assert m.heard("acoustid", "Check It Out", "Das EFX")["record_id"] == "rg:y"
    assert m.heard("acoustid", "They Want EFX", "Das EFX")["why"] == "on none of your records"   # not retaken


def test_local_prints_need_a_record_in_the_catalog():
    m = SideMatcher([DS])
    assert m.heard("local", "Mic Checka", record_id=None)["record_id"] is None
    assert m.heard("local", "Mic Checka", record_id="rg:gone")["record_id"] is None
    s = m.heard("local", "Mic Checka", record_id="rg:x")
    assert (s["record_id"], s["side"], s["settled"]) == ("rg:x", "?1", False)
