"""Automatic commits (opt-in): the rules, and the catalog acting on recognizer tracks from the feed."""
import pytest

import needlestack.contracts as vc
from fakes.feed import FakeFeed
from fakes.http import FixtureTransport
from needlestack.catalog import commit as rules
from needlestack.catalog.feed import FeedFollower
from needlestack.catalog.http import Http
from needlestack.catalog.resolve import Resolver
from needlestack.catalog.service import CatalogService
from needlestack.catalog.store import CatalogStore

RUMOURS = "rg:416bb5e5-c7d1-3977-8fd7-7c9daf6c2be6"
SIDE_A = ["Second Hand News", "Dreams", "Never Going Back Again", "Don't Stop", "Go Your Own Way", "Songbird"]
T = [{"n": f"A{i}", "title": t} for i, t in enumerate(SIDE_A, 1)] + [{"n": "B1", "title": "The Chain"}, {"n": "B2", "title": "You Make Loving Fun"}]


# ---------- rules ----------

def test_handful():
    assert rules.handful(T, SIDE_A[:3], ["Rumours"] * 3, "Rumours") == ["3 songs in tracklist order (A1-A3)", "album name agrees on 3/3"]
    assert rules.handful(T, SIDE_A[:2], ["Rumours"] * 2, "Rumours") is None                        # not a handful
    assert rules.handful(T, SIDE_A[:2], ["Rumours"] * 2, "Rumours", n=2)                          # the knob
    assert rules.handful(T, [SIDE_A[2], SIDE_A[0], SIDE_A[1]], ["Rumours"] * 3, "Rumours") is None  # out of order
    assert rules.handful(T, [SIDE_A[0], SIDE_A[3], SIDE_A[4]], ["Rumours"] * 3, "Rumours") is None  # two skipped
    assert rules.handful(T, [SIDE_A[0], SIDE_A[2], SIDE_A[3]], ["Rumours"] * 3, "Rumours")          # one skipped is fine
    assert rules.handful(T, SIDE_A[:3] + ["Rhiannon"], ["Rumours"] * 4, "Rumours") is None          # 3 + a stray
    assert rules.handful(T, SIDE_A[:4] + ["Rhiannon"], ["Rumours"] * 5, "Rumours")                  # 4 + a stray
    assert rules.handful(T, SIDE_A[:3], ["Greatest Hits"] * 2 + ["Rumours"], "Rumours") is None     # album disagrees
    assert rules.handful(T, SIDE_A[:3], [None, None, None], "Rumours") is None                      # no album names


def test_whole_side():
    assert rules.whole_side(T, SIDE_A) == ["all 6 tracks of side A in order"]
    assert rules.whole_side(T, SIDE_A[:5]) is None
    assert rules.whole_side(T, ["The Chain", "You Make Loving Fun"]) == ["all 2 tracks of side B in order"]
    assert rules.whole_side([{"n": "1", "title": "x"}, {"n": "2", "title": "y"}], ["x", "y"]) is None   # no sides printed


@pytest.mark.parametrize("rule,heard,want", [
    ("handful", SIDE_A[:3], "handful"), ("handful", SIDE_A, "whole_side"), ("whole_side", SIDE_A[:3], None),
    ("whole_side", SIDE_A, "whole_side"), ("never", SIDE_A, None)])
def test_decide(rule, heard, want):
    got, evidence = rules.decide(rule, {"tracks": T, "title": "Rumours"}, heard, ["Rumours"] * len(heard))
    assert got == want and evidence


def test_owned_fit():
    owned = [{"id": RUMOURS, "artist": "Fleetwood Mac", "tracks": T}]
    assert rules.owned_fit(owned, "Fleetwood Mac", SIDE_A[1:3])["id"] == RUMOURS
    assert rules.owned_fit(owned, "Fleetwood Mac", [SIDE_A[2], SIDE_A[1]]) is None
    again = [SIDE_A[1], SIDE_A[2], SIDE_A[3] + " (Remastered)", SIDE_A[3]]      # one song named twice running
    assert rules.owned_fit(owned, "Fleetwood Mac", again)["id"] == RUMOURS
    assert rules.owned_fit(owned, "Fleetwood Mac", [SIDE_A[1], SIDE_A[2], SIDE_A[1]]) is None    # back again: no
    assert rules.owned_fit(owned, "Stevie Nicks", SIDE_A[1:3]) is None


# ---------- the catalog acting on the feed ----------

class Rig:
    def __init__(self, tmp_path, rule="handful"):
        self.cfg = vc.load_config({"catalog": {"db": str(tmp_path / "c.sqlite3"), "covers": str(tmp_path / "covers"), "commit_rule": rule}})
        self.store = CatalogStore(self.cfg["catalog"]["db"])
        self.net = FixtureTransport()
        http = Http("x", self.store, transport=self.net, sleep=lambda s: None)
        self.out, self.up, self.labels = FakeFeed(), FakeFeed(), []
        self.svc = CatalogService(self.cfg, store=self.store, resolver=Resolver(self.cfg["catalog"], http=http, store=self.store),
                                  outbox_send=self.out.publish, label_send=lambda p, b: self.labels.append((p, b)))
        self.follow = FeedFollower(self.svc, self.up.since)

    def play(self, play_id, titles, album="Rumours", artist="Fleetwood Mac", record_id=None):
        self.up.publish({"v": 1, "type": "play.started", "source": "identifier", "ts": "2026-12-11T20:00:00Z", "data": {"play_id": play_id}})
        for i, t in enumerate(titles):
            track = {"title": t, "artist": artist, **({"album": album} if album else {}), **({"record_id": record_id} if record_id else {})}
            self.up.publish({"v": 1, "type": "track.identified", "source": "identifier", "ts": f"2026-12-11T20:0{i + 1}:00Z",
                             "data": {"play_id": play_id, "index": i, "method": "recognizer", "recognizer": "shazam",
                                      "evidence": ["recognizer: title agrees"], "track": track}})
        self.follow.step()
        self.svc.flush()

    def types(self):
        return [e["type"] for e in self.out.log]


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_a_handful_commits(rig):
    rig.play(7, SIDE_A[:3])
    r = rig.store.get(RUMOURS)
    assert r["status"] == "confirmed" and r["committed_rule"] == "handful" and r["committed_play"] == 7
    assert rig.types() == ["record.committed", "question.asked", "catalog.updated"]
    committed, asked = rig.out.log[0]["data"], rig.out.log[1]["data"]
    assert committed["rule"] == "handful" and committed["evidence"][0].startswith("3 songs in tracklist order")
    assert asked["kind"] == "confirm_record" and asked["candidates"][0]["record_id"] == RUMOURS and asked["play_id"] == 7
    assert asked["prompt"].startswith("Added Fleetwood Mac - Rumours automatically")
    vc.validate("catalog", rig.svc.catalog())


def test_two_songs_wait_and_the_third_commits(rig):
    rig.play(7, SIDE_A[:2])
    assert rig.store.get(RUMOURS)["status"] == "candidate" and rig.svc.listCandidates()[1]["candidates"][0]["heard"] == SIDE_A[:2]
    rig.up.publish({"v": 1, "type": "track.identified", "source": "identifier", "ts": "2026-12-11T20:09:00Z",
                    "data": {"play_id": 7, "index": 2, "method": "recognizer", "evidence": ["x"],
                             "track": {"title": SIDE_A[2], "artist": "Fleetwood Mac", "album": "Rumours"}}})
    rig.follow.step()
    assert rig.store.get(RUMOURS)["status"] == "confirmed"


def test_never_only_makes_candidates(tmp_path):
    rig = Rig(tmp_path, "never")
    rig.play(7, SIDE_A)
    page = rig.svc.listCandidates()[1]
    vc.validate("api#/$defs/candidates_page", page)
    assert page["candidates"][0]["id"] == RUMOURS and "record.committed" not in rig.types()
    assert rig.svc.confirmCandidate(RUMOURS)[0] == 200 and rig.svc.catalog()["count"] == 1


def test_whole_side_rule(tmp_path):
    rig = Rig(tmp_path, "whole_side")
    rig.play(7, SIDE_A[:3])
    assert rig.store.get(RUMOURS)["status"] == "candidate"
    rig.play(8, SIDE_A)
    assert rig.store.get(RUMOURS)["committed_rule"] == "whole_side"


def test_an_owned_record_wins_and_nothing_is_looked_up(rig):
    rig.svc.store.add({"id": "local:1", "artist": "Fleetwood Mac", "title": "Rumours (my copy)", "tracks": T})
    rig.play(7, SIDE_A[:3])
    assert not any("musicbrainz" in u for u, _ in rig.net.calls)
    assert rig.svc.listCandidates()[1]["candidates"] == [] and "record.committed" not in rig.types()


def test_songs_already_naming_owned_records_are_left_alone(rig):
    rig.svc.store.add({"id": "local:1", "artist": "Someone", "title": "Else", "tracks": T})
    rig.play(7, SIDE_A[:3], record_id="local:1")
    assert rig.net.calls == []


def test_undo(rig):
    rig.play(7, SIDE_A[:3])
    code, out = rig.svc.undoRecord(RUMOURS)
    assert code == 200 and out["record_id"] == RUMOURS
    vc.validate("event#/$defs/record_ref", out)
    rig.svc.flush()
    assert rig.types()[-3:] == ["record.undone", "question.answered", "catalog.updated"]
    assert rig.svc.catalog()["count"] == 0 and rig.svc.listQuestions()[1]["questions"] == []
    rig.play(9, SIDE_A[:4])                                    # heard again: not committed again, not a candidate
    assert rig.store.get(RUMOURS)["status"] == "rejected" and rig.svc.listCandidates()[1]["candidates"] == []
    assert rig.svc.undoRecord(RUMOURS)[0] == 409


def test_undo_refuses_records_added_by_hand(rig):
    rig.svc.store.add({"id": "local:1", "artist": "X", "title": "Y", "tracks": T})
    assert rig.svc.undoRecord("local:1")[0] == 409 and rig.svc.undoRecord("rg:none")[0] == 404


def test_confirm_answers(tmp_path):
    for ans, check in [({"answer": "record", "record": {"record_id": RUMOURS}}, lambda r: r["status"] == "confirmed" and not r["visitor"]),
                       ({"answer": "guest"}, lambda r: r["status"] == "confirmed" and r["visitor"]),
                       ({"answer": "undo"}, lambda r: r["status"] == "rejected"),
                       ({"answer": "skip"}, lambda r: r["status"] == "confirmed")]:
        (tmp_path / ans["answer"]).mkdir()
        rig = Rig(tmp_path / ans["answer"])
        rig.play(7, SIDE_A[:3])
        code, out = rig.svc.answerQuestion("q-1", ans)
        assert code == 200 and out["answer"] == ans["answer"], (ans, out)
        vc.validate("event#/$defs/question_answered", out)
        assert check(rig.store.get(RUMOURS)), ans
        assert rig.svc.listQuestions()[1]["questions"] == []


def test_it_was_something_else(rig):
    """Answering a confirm question with another record undoes the commit and labels the play with that one."""
    rig.play(7, SIDE_A[:3])
    code, out = rig.svc.answerQuestion("q-1", {"answer": "record", "record": {"artist": "Mountain", "title": "Twin Peaks", "side": "B"}})
    assert code == 200 and out["record"]["title"] == "Twin Peaks"
    rig.svc.flush()
    assert rig.store.get(RUMOURS)["status"] == "rejected" and "record.undone" in rig.types()
    assert rig.labels == [(7, {"record_id": out["record"]["record_id"], "side": "B"})]
    assert rig.svc.listQuestions()[1]["questions"] == []


def test_a_guests_record_other_than_the_one_added(rig):
    """"A guest's record" naming another record: the commit is undone and the play labelled with the guest's record."""
    rig.play(7, SIDE_A[:3])
    code, out = rig.svc.answerQuestion("q-1", {"answer": "guest", "record": {"artist": "Mountain", "title": "Twin Peaks", "side": "B"}})
    assert code == 200 and out["answer"] == "guest" and out["record"]["title"] == "Twin Peaks"
    rig.svc.flush()
    assert rig.store.get(RUMOURS)["status"] == "rejected" and rig.store.get(out["record"]["record_id"])["visitor"]
    assert rig.labels == [(7, {"record_id": out["record"]["record_id"], "side": "B"})]
    assert rig.svc.listQuestions()[1]["questions"] == []


def test_a_guests_record_naming_the_one_added_marks_it(rig):
    rig.play(7, SIDE_A[:3])
    code, out = rig.svc.answerQuestion("q-1", {"answer": "guest", "record": {"record_id": RUMOURS}})
    assert code == 200 and out == {"question_id": "q-1", "answer": "guest"}
    assert rig.store.get(RUMOURS)["visitor"] and rig.store.get(RUMOURS)["status"] == "confirmed"


def test_a_guests_record_that_is_yours_undoes_nothing(rig):
    rig.svc.store.add({"id": "local:1", "artist": "Someone", "title": "Else", "tracks": T})
    rig.play(7, SIDE_A[:3])
    q = rig.svc.listQuestions()[1]["questions"][0]["question_id"]
    code, e = rig.svc.answerQuestion(q, {"answer": "guest", "record": {"record_id": "local:1"}})
    assert code == 409 and rig.store.get(RUMOURS)["status"] == "confirmed" and not rig.store.get("local:1")["visitor"]


def test_undo_over_http(tmp_path):
    import threading, json, urllib.request
    from needlestack.catalog.server import serve
    rig = Rig(tmp_path)
    rig.play(7, SIDE_A[:3])
    srv = serve(rig.svc, "127.0.0.1:0", "tok")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/records/{RUMOURS}/undo", method="POST",
                                     headers={"Authorization": "Bearer tok"})
        with urllib.request.urlopen(req, timeout=5) as r:
            assert r.status == 200 and json.loads(r.read())["record_id"] == RUMOURS
    finally:
        srv.shutdown()
        srv.server_close()


def test_cli_undo(tmp_path, monkeypatch):
    import io, threading
    from needlestack import cli
    from needlestack.catalog.server import serve
    rig = Rig(tmp_path)
    rig.play(7, SIDE_A[:3])
    srv = serve(rig.svc, "127.0.0.1:0", "tok")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("NEEDLESTACK_ADMIN_TOKEN", "tok")
    try:
        out = io.StringIO()
        assert cli.main(["--catalog", f"http://127.0.0.1:{srv.server_address[1]}", "undo", RUMOURS], out=out) == 0
        assert out.getvalue().startswith("undone Fleetwood Mac - Rumours")
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_candidate_stored_without_evidence_keeps_the_page_valid(rig):
    """2026-12-20: one candidate with evidence [] (an older import) made the console refuse the whole page."""
    rig.store.add({"id": "local:9", "artist": "Bill Laswell", "title": "Hindsight / Uprising", "kind": '7"',
                   "tracks": []}, status="candidate")
    page = rig.svc.listCandidates()[1]
    vc.validate("api#/$defs/candidates_page", page)
    assert next(c for c in page["candidates"] if c["id"] == "local:9")["evidence"] == ["no evidence recorded"]
