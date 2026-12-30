"""The intake scoring tool: photos whose contents are known -> how well intake finds, reads and groups them. Photos
here are synthetic (coloured discs, see test_intake)."""
import json

import needlestack.contracts as vc
from needlestack.intake import evaluate as E
from test_intake import BLUE, GREEN, RED, FakeReader, boxes, photo

TRUTH = {
    "records": {
        "dury": {"kind": '7"', "artist": "Ian Dury and the Blockheads", "songs": ["Reasons to Be Cheerful, Part 3", "Common as Muck"],
                 "catno": "BUY 50"},
        "cale": {"kind": "LP", "artist": "J.J. Cale", "songs": ["Naturally"]},
        "ghost": {"kind": '7"', "artist": "Nobody", "songs": ["Never Seen"]},
    },
    "photos": {
        "1": {"labels": [{"record": "dury", "artist": "Ian Dury and the Blockheads", "title": "Reasons to Be Cheerful, Part 3",
                          "label": "Stiff", "catno": "BUY 50 A"}],
              "sleeves": [{"record": "cale", "artist": "J.J. Cale", "title": "Naturally", "catno": None}]},
        "2": {"labels": [{"record": "dury", "artist": "Ian Dury and the Blockheads", "title": "Common as Muck",
                          "label": "Stiff Rekords", "catno": "BUY 50 B"},
                         {"record": "ghost", "artist": "Nobody", "title": "Never Seen", "label": None, "catno": None}],
              "sleeves": []},
    },
}
ONE = ((RED, (250, 300), "label"), (GREEN, (700, 600), "lp"))
TWO = ((BLUE, (250, 300), "label"),)


def setup(tmp_path):
    d = tmp_path / "photos"
    d.mkdir()
    (d / "1.jpg").write_bytes(photo(*ONE))
    (d / "2.jpg").write_bytes(photo(*TWO))
    r = FakeReader()
    r.next = [boxes(*ONE), boxes(*TWO)]
    return vc.load_config({}), r, d


def test_a_run_scores_find_read_and_records_against_the_truth(tmp_path):
    cfg, reader, d = setup(tmp_path)
    res = E.evaluate(cfg, reader, TRUTH, d, tmp_path / "cache")
    assert res["find"] == {"labels": 3, "sleeves": 1, "labels_found": 2, "sleeves_found": 1, "extra": 0}
    assert res["read"]["artist_ok"] == res["read"]["artist_n"] == 3
    assert (res["read"]["label_ok"], res["read"]["label_n"]) == (1, 2)          # "Stiff" isn't "Stiff Rekords" enough
    assert res["read_wrong"] == [{"photo": "2", "field": "label", "read": "Stiff", "truth": "Stiff Rekords"}]
    c = res["records"]
    assert c["records"] == 2 and c["truth_records"] == 2 and c["whole"] == 2 and c.get("split", 0) == 0
    assert (c["kind_ok"], c["kind_n"]) == (2, 2)
    json.dumps(res)                                                               # --json can write it


def test_a_second_run_reads_nothing_again(tmp_path):
    cfg, reader, d = setup(tmp_path)
    first = E.evaluate(cfg, reader, TRUTH, d, tmp_path / "cache")
    assert first["reader"] == {"asked": 5, "cached": 0}                         # 2 finds + 3 crops
    again = E.evaluate(cfg, FakeReader(), TRUTH, d, tmp_path / "cache")         # no boxes queued: all from the cache
    assert again["reader"] == {"asked": 0, "cached": 5}
    assert again["records"] == first["records"] and again["read"] == first["read"]


def test_a_lookup_is_right_by_its_ref_or_by_artist_and_a_song():
    t = TRUTH["records"]["dury"]
    assert E.right_option({"artist": "Ian Dury & The Blockheads", "title": "Reasons To Be Cheerful (Part 3)"}, t)
    assert not E.right_option({"artist": "Ian Dury", "title": "New Boots and Panties!!"}, t)
    assert not E.right_option({"artist": "Someone Else", "title": "Common as Muck"}, t)
    assert E.right_option({"ref": "discogs:1", "artist": "?", "title": "?"}, {**t, "ref": "discogs:1"})
    split = {"artist": "Claudia Whitten / Ned Towns", "songs": ["I Just Can't Let You Go"]}
    assert E.right_option({"artist": "Ned Towns", "title": "I Just Can't Let You Go"}, split)
