"""Review (decision 57): one queue, ranked record candidates with reasons, answers through the existing rules; and
choosing a record's cover from listed options only. Records here are owned ones (J.J. Cale, Massive Attack)."""
import json
import re
from pathlib import Path

import pytest

from needlestack.catalog import rank
from test_catalog_service import TOKEN, Rig  # noqa: F401  (the HTTP rig: every response checked against the contract)

NAT = "rg:a5e655a1-acd0-3d4d-982a-4ab5281db04c"
MEZ = "rg:6f9f6899-c0d3-311d-ae87-a10ae6bc53a9"
NATURALLY = {"id": NAT, "artist": "J.J. Cale", "title": "Naturally", "tracks": [
    {"n": "A1", "title": "Call Me the Breeze", "len": 159.5}, {"n": "A2", "title": "Call the Doctor", "len": 148.3},
    {"n": "A3", "title": "Don't Go to Strangers", "len": 145.4}, {"n": "A4", "title": "Woman I Love", "len": 159.4},
    {"n": "A5", "title": "Magnolia", "len": 205.1}, {"n": "A6", "title": "Clyde", "len": 153.0},
    {"n": "B1", "title": "Crazy Mama", "len": 145.2}, {"n": "B2", "title": "Nowhere to Run", "len": 147.9}]}
MEZZANINE = {"id": MEZ, "artist": "Massive Attack", "title": "Mezzanine", "tracks": [
    {"n": "A1", "title": "Angel", "len": 378.0}, {"n": "A2", "title": "Risingson", "len": 298.0},
    {"n": "A3", "title": "Teardrop", "len": 329.0}, {"n": "B1", "title": "Inertia Creeps", "len": 356.0}]}
POOL = [(NATURALLY, True), (MEZZANINE, True)]


def h(title, artist="J.J. Cale", album=None, rid=None):
    return (title, artist, album, rid)


# ---------- ranking ----------

def test_songs_on_one_side_in_order_rank_first_with_reasons():
    got = rank.rank(POOL, [h("Call Me the Breeze"), h("Call the Doctor")], secs=310)
    assert [c["record_id"] for c in got] == [NAT]                              # Mezzanine has no evidence at all
    c = got[0]
    assert c["side"] == "A" and c["owned"] and c["score"] >= 0.6
    assert c["reasons"][0] == "2 of 2 heard songs on side A, in order" and "already yours" in c["reasons"]


def test_out_of_order_and_the_wrong_artist_score_lower():
    inorder = rank.score(NATURALLY, [h("Call Me the Breeze"), h("Call the Doctor")])["score"]
    backwards = rank.score(NATURALLY, [h("Call the Doctor"), h("Call Me the Breeze")])["score"]
    other = rank.score(NATURALLY, [h("Call Me the Breeze", "Lynyrd Skynyrd"), h("Call the Doctor", "Lynyrd Skynyrd")])["score"]
    assert inorder > backwards > 0 and inorder > other


def test_fingerprints_and_the_recognizers_album_count():
    s = rank.score(MEZZANINE, [h("Angel", "Massive Attack", "Mezzanine", MEZ), h("Risingson", "Massive Attack", None, MEZ)], secs=670)
    assert "local fingerprint ×2" in s["reasons"] and "recognizer's album: Mezzanine" in s["reasons"] and s["score"] >= 0.9


def test_nothing_heard_means_only_the_identifiers_pick():
    assert rank.rank(POOL, [], secs=900) == []
    got = rank.rank(POOL, [], secs=900, suggested=[MEZ])
    assert [c["record_id"] for c in got] == [MEZ] and "the identifier's pick" in got[0]["reasons"]


def test_an_owned_record_outranks_a_not_yet_owned_one_with_the_same_songs():
    single = {"id": "single:j.j. cale|call me the breeze", "artist": "J.J. Cale", "title": "Call Me the Breeze",
              "tracks": [{"n": "A", "title": "Call Me the Breeze"}, {"n": "B", "title": "Call the Doctor"}]}
    got = rank.rank(POOL + [(single, False)], [h("Call Me the Breeze")], secs=970)   # a whole side A played
    assert got[0]["record_id"] == NAT and got[1]["owned"] is False and "not in your catalog yet" in got[1]["reasons"]


# ---------- the review queue over HTTP ----------

@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("NEEDLESTACK_ADMIN_TOKEN", TOKEN)
    r = Rig(tmp_path)
    r.svc.store.add(NATURALLY)
    r.svc.store.add(MEZZANINE)
    yield r
    r.stop()


def test_a_play_to_name_is_one_review_item_with_ranked_candidates_and_one_click_answers(rig):
    q = rig.svc.store.question_add("what_record", "Something played at 16:01. What was it?", 418)
    rig.svc._play_evidence = lambda pid: ([h("Call Me the Breeze"), h("Call the Doctor")], 309.0, "2026-12-21T23:01:22Z") \
        if pid == 418 else ([], None, None)
    code, _, page = rig.call("GET", "/review", token=None, op="listReview")
    it = next(i for i in page["items"] if i["id"] == q["id"])
    assert code == 200 and it["kind"] == "what_record" and it["heard"] == ["Call Me the Breeze", "Call the Doctor"]
    assert it["candidates"][0]["record_id"] == NAT and it["duration_s"] == 309.0
    assert rig.call("POST", f"/review/{q['id']}/answer", {"answer": "record", "record": {"record_id": NAT, "side": "A"}},
                    token=None)[0] == 401
    code, _, out = rig.call("POST", f"/review/{q['id']}/answer", {"answer": "record", "record": {"record_id": NAT, "side": "A"}},
                            op="answerReview")
    assert code == 200 and out["record"]["record_id"] == NAT
    assert rig.svc.store.question(q["id"])["status"] == "answered"
    assert rig.svc.store.label_peek()[-1][1:] == (418, {"record_id": NAT, "side": "A"})   # the identifier is told
    assert not any(i["id"] == q["id"] for i in rig.call("GET", "/review", token=None)[2]["items"])
    assert rig.call("POST", "/review/q-999/answer", {"answer": "skip"}, op="answerReview")[0] == 404


def test_picking_a_not_yet_owned_record_for_a_play_adds_it_first(rig):
    rig.svc.store.add({"id": "local:77", "artist": "J.J. Cale", "title": "Okie", "tracks": [{"n": "A1", "title": "Crying"}],
                       "heard": ["Crying"], "evidence": ["Crying is on Okie"]}, status="candidate")
    q = rig.svc.store.question_add("what_record", "What was it?", None)
    code, _, out = rig.call("POST", f"/review/{q['id']}/answer", {"answer": "record", "record": {"record_id": "local:77"}},
                            op="answerReview")
    assert code == 200 and rig.svc.store.get("local:77")["status"] == "confirmed"


def test_candidates_are_review_items_yours_another_record_or_not_mine(rig):
    for i, t in ((1, "Okie"), (2, "Troubadour"), (3, "Really")):
        rig.svc.store.add({"id": f"local:{i}", "artist": "J.J. Cale", "title": t, "tracks": [{"n": "A1", "title": f"Song {i}"}],
                           "heard": [f"Song {i}"], "evidence": [f"Song {i} is on {t}"]}, status="candidate")
    _, _, page = rig.call("GET", "/review", token=None, op="listReview")
    kinds = {i["id"]: i for i in page["items"] if i["kind"] == "candidate"}
    assert set(kinds) == {"cand-local:1", "cand-local:2", "cand-local:3"}
    assert kinds["cand-local:1"]["candidates"][0]["record_id"] == "local:1" and kinds["cand-local:1"]["evidence"]
    yes = {"answer": "record", "record": {"record_id": "local:1"}}
    assert rig.call("POST", "/review/cand-local%3A1/answer", yes, op="answerReview")[0] == 200
    assert rig.svc.store.get("local:1")["status"] == "confirmed"
    other = {"answer": "record", "record": {"record_id": NAT}}                  # it was Naturally all along
    assert rig.call("POST", "/review/cand-local%3A2/answer", other, op="answerReview")[0] == 200
    assert rig.svc.store.get("local:2")["status"] == "rejected"
    assert rig.call("POST", "/review/cand-local%3A3/answer", {"answer": "not_mine"}, op="answerReview")[0] == 200
    assert rig.svc.store.get("local:3")["status"] == "rejected"
    assert rig.call("POST", "/review/q-1/answer", {"answer": "not_mine"}, op="answerReview")[0] == 409


def test_a_candidate_says_which_play_it_was_heard_on(rig):
    ts = "2026-12-11T22:40:32.589Z"
    rig.svc.store.feed_put({"seq": 1, "type": "play.started", "ts": ts, "data": {"play_id": 3}})
    rig.svc.store.add({"id": "local:9", "artist": "Various", "title": "Mix", "tracks": [{"n": "A1", "title": "Song"}],
                       "heard": ["Song"], "evidence": ["Song is on Mix"], "first_heard": ts}, status="candidate")
    rig.svc.store.add({"id": "local:8", "artist": "Various", "title": "Old", "tracks": [{"n": "A1", "title": "Song"}],
                       "heard": ["Song"], "evidence": ["Song is on Old"]}, status="candidate")
    _, _, page = rig.call("GET", "/review", token=None, op="listReview")
    by = {i["id"]: i for i in page["items"]}
    assert by["cand-local:9"]["heard_on"] == 3 and "heard_on" not in by["cand-local:8"]
    assert "play_id" not in by["cand-local:9"]                              # still a record question, not a recording


# ---------- covers ----------

def caa(mbid):
    return json.dumps({"images": [
        {"image": f"https://coverartarchive.org/release/{mbid}/1.jpg", "types": ["Front"],
         "thumbnails": {"250": f"https://coverartarchive.org/release/{mbid}/1-250.jpg", "1200": f"https://coverartarchive.org/release/{mbid}/1-1200.jpg"}},
        {"image": f"https://coverartarchive.org/release/{mbid}/2.jpg", "types": ["Back"], "thumbnails": {}}]}).encode()


def test_cover_options_are_listed_then_only_a_listed_one_is_fetched(rig):
    jpg = (Path(__file__).parent / "fixtures" / "sources" / "cover.jpg").read_bytes()
    rig.net.overrides = [(re.compile(r"coverartarchive\.org/release-group/"), (200, {}, caa("x"))),
                         (re.compile(r"coverartarchive\.org/release/x/1-1200\.jpg"), (200, {}, jpg))]
    assert rig.call("POST", f"/records/{NAT}/cover", {"option": "caa-release-group-0"}, op="setCover")[0] == 409   # not listed yet
    assert rig.call("GET", f"/records/{NAT}/covers", token=None)[0] == 401
    code, _, opts = rig.call("GET", f"/records/{NAT}/covers", op="listCoverOptions")
    ids = [o["id"] for o in opts["options"]]
    assert code == 200 and ids == ["caa-release-group-0", "caa-release-group-1"] and "Front" in opts["options"][0]["label"]
    assert rig.call("POST", f"/records/{NAT}/cover", {"option": "caa-9"}, op="setCover")[0] == 404
    code, _, a = rig.call("POST", f"/records/{NAT}/cover", {"option": "caa-release-group-0"}, op="setCover")
    assert code == 200 and a["cover"].startswith("covers/") and (Path(rig.cfg["catalog"]["covers"]) / a["cover"][7:]).read_bytes() == jpg
    assert rig.call("POST", f"/records/{NAT}/cover", {"url": "http://169.254.169.254/"})[0] == 422          # never a URL
    _, _, opts = rig.call("GET", f"/records/{NAT}/covers", op="listCoverOptions")
    assert opts["options"][0]["id"] == "current"


def test_a_cover_option_that_is_not_an_image_is_refused(rig):
    rig.net.overrides = [(re.compile(r"release-group/"), (200, {}, caa("x"))),
                         (re.compile(r"1-1200\.jpg"), (200, {}, b"<html>gone</html>"))]
    rig.call("GET", f"/records/{NAT}/covers", op="listCoverOptions")
    assert rig.call("POST", f"/records/{NAT}/cover", {"option": "caa-release-group-0"}, op="setCover")[0] == 502
    assert rig.svc.store.get(NAT)["cover"] is None


def test_a_chosen_cover_is_written_whole_or_not_at_all(rig, monkeypatch):
    from needlestack import durable
    seen, real = [], durable.write_bytes
    monkeypatch.setattr(durable, "write_bytes", lambda p, d: (seen.append(Path(p).name), real(p, d))[1])
    jpg = (Path(__file__).parent / "fixtures" / "sources" / "cover.jpg").read_bytes()
    rig.net.overrides = [(re.compile(r"coverartarchive\.org/release-group/"), (200, {}, caa("x"))),
                         (re.compile(r"coverartarchive\.org/release/x/1-1200\.jpg"), (200, {}, jpg))]
    rig.call("GET", f"/records/{NAT}/covers", op="listCoverOptions")
    code, _, a = rig.call("POST", f"/records/{NAT}/cover", {"option": "caa-release-group-0"}, op="setCover")
    assert code == 200 and seen == [a["cover"][7:]]
