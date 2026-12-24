"""Picking a record yourself and choosing track lengths (decision 61). Fixtures: Fleetwood Mac - Rumours (owned)."""
import json

import pytest

from test_catalog_service import TOKEN, Rig  # noqa: F401  (the HTTP rig: every response checked against the contract)

RUM = "rg:416bb5e5-c7d1-3977-8fd7-7c9daf6c2be6"
LINK = "https://musicbrainz.org/release-group/416bb5e5-c7d1-3977-8fd7-7c9daf6c2be6"


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("NEEDLESTACK_ADMIN_TOKEN", TOKEN)
    r = Rig(tmp_path)
    yield r
    r.stop()


def candidate(rig, i, title, songs):
    rig.svc.store.add({"id": f"local:{i}", "artist": "Fleetwood Mac", "title": title,
                       "tracks": [{"n": chr(65 + k), "title": s} for k, s in enumerate(songs)],
                       "heard": songs, "evidence": [f"{songs[0]} is on {title}"]}, status="candidate")


def test_search_lists_musicbrainz_matches_and_your_records_by_the_artist(rig):
    code, _, out = rig.call("GET", "/sources/search?artist=Fleetwood+Mac&title=Rumours", op="searchSources")
    assert code == 200 and out["options"][0]["ref"] == RUM and out["options"][0]["source"] == "musicbrainz"
    o = out["options"][0]
    assert o["url"] == LINK and o["thumb"].startswith("https://coverartarchive.org/release-group/") and o["record_id"] is None
    assert rig.call("GET", "/sources/search?title=Rumours", op="searchSources")[0] == 422
    assert rig.call("GET", "/sources/search?artist=Fleetwood+Mac&title=Rumours", token=None, op="searchSources")[0] == 401
    code, text = rig.cli("find", "Fleetwood Mac", "Rumours")
    assert code == 0 and LINK in text and "needlestack review ITEM LINK" in text


def test_a_candidate_answered_with_a_picked_record_adds_it_and_the_candidate_goes(rig):
    candidate(rig, 1, "Dreams", ["Dreams"])                        # heard as the single; it was the album
    candidate(rig, 2, "Go Your Own Way", ["Go Your Own Way"])
    pick = {"answer": "record", "record": {"ref": RUM}}
    code, _, out = rig.call("POST", "/review/cand-local%3A1/answer", pick, op="answerReview")
    assert code == 200 and out["record"]["record_id"] == RUM
    assert rig.svc.store.get(RUM)["status"] == "confirmed" and rig.svc.store.get("local:1")["status"] == "rejected"
    _, _, found = rig.call("GET", "/sources/search?artist=Fleetwood+Mac&title=Rumours", op="searchSources")
    assert found["options"][0]["source"] == "catalog" and found["options"][0]["record_id"] == RUM    # now yours, listed first
    link = {"answer": "record", "record": {"ref": LINK}}                                            # the second song: same album
    assert rig.call("POST", "/review/cand-local%3A2/answer", link, op="answerReview")[0] == 200
    assert rig.svc.store.get("local:2")["status"] == "rejected" and len(rig.svc.store.list()) == 1
    bad = {"answer": "record", "record": {"ref": "https://example.org/x"}}
    q = rig.svc.store.question_add("what_record", "What was it?", None)
    assert rig.call("POST", f"/review/{q['id']}/answer", bad, op="answerReview")[0] == 422


def test_a_play_question_answered_with_a_link_adds_the_record(rig):
    q = rig.svc.store.question_add("what_record", "What was it?", None)
    code, _, out = rig.call("POST", f"/review/{q['id']}/answer", {"answer": "record", "record": {"ref": LINK, "side": "A"}},
                            op="answerReview")
    assert code == 200 and rig.svc.store.get(RUM)["status"] == "confirmed"


def feed_play(rig, pid, title, secs, seq, quality="clean", artist="Fleetwood Mac"):
    evs = [("play.started", {"play_id": pid}),
           ("track.identified", {"play_id": pid, "index": 0, "track": {"artist": artist, "title": title}, "method": "recognizer", "evidence": []}),
           ("play.ended", {"play_id": pid, "duration_s": secs, "quality": quality})]
    for k, (ty, data) in enumerate(evs):
        body = {"v": 1, "seq": seq + k, "ts": "2026-12-23T23:00:00Z", "type": ty, "source": "test", "data": data}
        rig.svc.store.db.execute("INSERT INTO feed(seq, type, play_id, body) VALUES (?,?,?,?)", (seq + k, ty, pid, json.dumps(body)))


def test_lengths_from_your_plays_or_a_pressing_fill_or_replace(rig):
    assert rig.call("POST", "/review/x/answer", {"answer": "skip"})[0] in (404, 409)
    q = rig.svc.store.question_add("what_record", "What was it?", None)
    rig.call("POST", f"/review/{q['id']}/answer", {"answer": "record", "record": {"ref": RUM}}, op="answerReview")
    rec = rig.svc.store.get(RUM)
    dreams = next(t for t in rec["tracks"] if t["title"] == "Dreams")
    rig.svc.store.db.execute("UPDATE tracks SET len = NULL WHERE record_id = ? AND n = ?", (RUM, dreams["n"]))
    feed_play(rig, 901, "Dreams", 240.0, 10)
    feed_play(rig, 902, "Dreams", 246.0, 20)
    feed_play(rig, 903, "Dreams", 40.0, 30, quality="cut")                     # a cut ending: not a whole song
    code, _, out = rig.call("GET", f"/records/{RUM}/lengths", op="listLengthOptions")
    assert code == 200 and next(t for t in out["tracks"] if t["n"] == dreams["n"])["len"] is None
    plays = next(o for o in out["options"] if o["id"] == "plays")
    assert plays["kind"] == "observed" and plays["lengths"] == {dreams["n"]: 243.0} and plays["counts"] == {dreams["n"]: 2}
    pressing = next(o for o in out["options"] if o["kind"] == "public")
    assert pressing["id"].startswith("mb:") and dreams["n"] in pressing["lengths"] and pressing["url"].startswith("https://musicbrainz.org/release/")
    code, _, res = rig.call("POST", f"/records/{RUM}/lengths", {"option": "plays"}, op="setLengths")
    assert code == 200 and res["changed"] == [dreams["n"]] and res["mode"] == "fill"
    assert next(t for t in rig.svc.store.get(RUM)["tracks"] if t["n"] == dreams["n"])["len"] == 243.0
    code, _, res = rig.call("POST", f"/records/{RUM}/lengths", {"option": pressing["id"]}, op="setLengths")
    assert res["changed"] == []                                                # fill: every track has one now
    code, _, res = rig.call("POST", f"/records/{RUM}/lengths", {"option": pressing["id"], "mode": "replace"}, op="setLengths")
    assert dreams["n"] in res["changed"]
    assert rig.call("POST", f"/records/{RUM}/lengths", {"option": "nope"}, op="setLengths")[0] == 404
    assert rig.call("POST", f"/records/{RUM}/lengths", {"option": "plays", "mode": "all"}, op="setLengths")[0] == 422
    code, text = rig.cli("lengths", RUM)
    assert code == 0 and "plays  From your plays" in text
