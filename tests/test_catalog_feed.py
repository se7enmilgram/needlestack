"""catalog follows the feed: play counts, questions, answers, label calls. Fake feed and the real web-api both."""
import json
import re
import threading

import pytest

import needlestack.contracts as vc
from fakes.feed import FakeFeed
from fakes.http import FixtureTransport
from needlestack.catalog.feed import FeedFollower, http_fetch, local_tracks, prompt_for
from needlestack.catalog.http import Http
from needlestack.catalog.plays import plays_from_events
from needlestack.catalog.resolve import Resolver
from needlestack.catalog.server import http_sender, serve
from needlestack.catalog.service import CatalogService, Retry
from needlestack.catalog.store import CatalogStore
from needlestack.testkit import scenario
from needlestack.webapi.server import WebApi, serve as wserve

TOKEN = "t"
UP = scenario.UP["record_id"]


class Labels:
    def __init__(self):
        self.calls, self.down, self.refuse = [], False, False

    def __call__(self, play_id, body):
        vc.validate("api#/$defs/record_choice", body)
        if self.down:
            raise Retry("identifier down")
        if self.refuse:
            raise RuntimeError("409")
        self.calls.append((play_id, body))


def make(tmp_path, feed=None, net=None):
    cfg = vc.load_config({"catalog": {"db": str(tmp_path / "c.sqlite3"), "covers": str(tmp_path / "covers")}})
    store = CatalogStore(cfg["catalog"]["db"])
    http = Http("x", store, transport=net or FixtureTransport(), sleep=lambda s: None)
    out = feed if feed is not None else FakeFeed()
    labels = Labels()
    svc = CatalogService(cfg, store=store, resolver=Resolver(cfg["catalog"], http=http, store=store, covers_dir=tmp_path / "covers"),
                         outbox_send=out.publish, label_send=labels)
    return svc, out, labels


def own(svc, catalog=None):
    for a in (catalog or scenario.catalog())["albums"]:
        svc.store.add_album(a)


def upstream():
    """The scaffold evening as web-api would hold it before anyone answered: without what the catalog itself said
    and without the identifier's label of play 2 (its response to the answer)."""
    f = FakeFeed()
    for e in scenario.evening():
        if e["source"] != "catalog" and not (e["type"] == "play.labelled" and e["data"]["play_id"] == 2):
            f.publish(e)
    return f


def emitted(out, typ=None):
    return [e for e in out.log if typ is None or e["type"] == typ]


# ---------- pure parts ----------

def test_prompt_matches_the_scaffold():
    asked = next(e for e in scenario.evening() if e["type"] == "question.asked")["data"]["prompt"]
    assert prompt_for("2026-12-10T19:06:40Z", 4, 191.5, "UTC") == asked
    assert prompt_for("2026-12-10T19:06:40Z", 1, 20, "America/Denver") == "What was playing at 12:06? (1 track, 1 min)"


def test_local_tracks_from_gaps():
    evs = [e for e in scenario.evening() if e["data"].get("play_id") == 2]
    t = local_tracks(evs, "B")
    assert [x["n"] for x in t] == ["B1", "B2", "B3", "B4"] and t[0]["len"] == 42.5 and t[-1]["len"] == 60.0


# ---------- following ----------

def test_plays_follow_the_feed(tmp_path):
    svc, out, _ = make(tmp_path)
    own(svc)
    src = upstream()
    assert FeedFollower(svc, src.since).step() == len(src.log)
    want = plays_from_events(src.log, scenario.catalog())
    assert svc.plays()["records"] == want["records"]
    vc.validate("plays", svc.plays())
    assert svc.catalog()["albums"][[a["id"] for a in svc.catalog()["albums"]].index(UP)]["plays"] == 1


def test_cursor_resumes_after_a_restart(tmp_path):
    svc, out, _ = make(tmp_path)
    src = upstream()
    half = FakeFeed()
    for e in src.log[:20]:
        half.publish({k: e[k] for k in ("v", "ts", "type", "source", "data")})
    FeedFollower(svc, half.since).step()
    svc2, _, _ = make(tmp_path)                       # same database
    assert svc2.store.kv_get("feed_seq") == "20"
    seen = []
    FeedFollower(svc2, lambda since: seen.append(since) or src.since(since)).step()
    assert seen[0] == 20 and len(svc2.store.feed_all()) == sum(e["type"] in __import__("needlestack.catalog.feed", fromlist=["KEEP"]).KEEP for e in src.log)


def test_paging(tmp_path):
    svc, _, _ = make(tmp_path)
    src = upstream()
    calls = []
    FeedFollower(svc, lambda since: calls.append(since) or src.since(since, limit=7)).step()
    assert len(calls) > 3 and svc.store.kv_get("feed_seq") == str(src.log[-1]["seq"])


def test_a_gap_is_counted(tmp_path, capsys):
    svc, _, _ = make(tmp_path)
    src = upstream()
    page = src.since(0)
    page = {**page, "events": page["events"][10:], "oldest_seq": 11}
    FeedFollower(svc, lambda since: page if since == 0 else src.since(since)).step()
    assert svc.store.kv_get("feed_missed") == "10" and "purged by web-api" in capsys.readouterr().out


def test_unknown_event_types_are_skipped(tmp_path):
    svc, _, _ = make(tmp_path)
    page = {"events": [{"v": 1, "seq": 1, "ts": "2026-12-10T19:00:00Z", "type": "turntable.dusted", "source": "x", "data": {}}],
            "last_seq": 1, "oldest_seq": 1}
    assert FeedFollower(svc, lambda since: page if since == 0 else {"events": [], "last_seq": 1, "oldest_seq": 1}).step() == 1
    assert svc.store.kv_get("feed_seq") == "1"


def test_catalog_updated_only_when_stats_move(tmp_path):
    svc, out, _ = make(tmp_path)
    own(svc)
    svc.catalog()
    FeedFollower(svc, upstream().since).step()
    svc.flush()
    assert len(emitted(out, "catalog.updated")) == 1


# ---------- questions ----------

def test_an_unlabelled_side_becomes_a_question(tmp_path):
    svc, out, _ = make(tmp_path)
    FeedFollower(svc, upstream().since).step()
    code, page = svc.listQuestions()
    want = next(e for e in scenario.evening() if e["type"] == "question.asked")["data"]
    assert code == 200 and page == {"questions": [want]}
    vc.validate("api#/$defs/questions_page", page)
    svc.flush()
    assert [e["data"] for e in emitted(out, "question.asked")] == [want]


def test_a_question_is_asked_once(tmp_path):
    svc, out, _ = make(tmp_path)
    src = upstream()
    f = FeedFollower(svc, src.since)
    f.step()
    ended = next(e for e in src.log if e["type"] == "play.ended" and e["data"]["status"] == "pending")
    src.publish({k: ended[k] for k in ("v", "ts", "type", "source", "data")})       # a duplicate end
    f.step()
    assert len(svc.listQuestions()[1]["questions"]) == 1


def test_a_label_from_the_identifier_answers_it(tmp_path):
    svc, out, labels = make(tmp_path)
    own(svc)
    src = upstream()
    f = FeedFollower(svc, src.since)
    f.step()
    src.publish({"v": 1, "type": "play.labelled", "source": "identifier", "data": {"play_id": 2, "record_id": UP, "side": "B", "how": "attributed"}})
    f.step()
    svc.flush()
    assert svc.listQuestions()[1]["questions"] == [] and labels.calls == []
    assert emitted(out, "question.answered")[-1]["data"]["record"]["record_id"] == UP


def test_answer_with_an_owned_record(tmp_path):
    svc, out, labels = make(tmp_path)
    own(svc)
    FeedFollower(svc, upstream().since).step()
    code, a = svc.answerQuestion("q-1", {"answer": "record", "record": {"record_id": UP, "side": "B"}})
    assert code == 200 and a["record"]["side"] == "B"
    vc.validate("event#/$defs/question_answered", a)
    svc.flush()
    assert labels.calls == [(2, {"record_id": UP, "side": "B"})]
    assert svc.answerQuestion("q-1", {"answer": "skip"})[0] == 409


def test_answer_by_name_adds_the_record(tmp_path):
    svc, out, labels = make(tmp_path)
    FeedFollower(svc, upstream().since).step()
    code, a = svc.answerQuestion("q-1", {"answer": "record", "record": {"artist": "Mountain", "title": "Twin Peaks", "side": "A"}})
    assert code == 200 and a["record"]["record_id"] == "rg:17c86f9c-f12d-4c45-a9e7-cd7331fb0602"
    svc.flush()
    assert [e["type"] for e in out.log][-3:] == ["record.added", "question.answered", "catalog.updated"]
    assert labels.calls[0][1]["record_id"] == a["record"]["record_id"]


def test_answer_by_name_offline_makes_a_local_record_from_the_gaps(tmp_path):
    svc, out, labels = make(tmp_path, net=FixtureTransport(overrides=[(".", 503)]))
    FeedFollower(svc, upstream().since).step()
    code, a = svc.answerQuestion("q-1", {"answer": "record", "record": {"artist": "Somebody", "title": "Something", "side": "A"}})
    assert code == 200 and a["record"]["record_id"] == "local:1"
    r = svc.store.get("local:1")
    assert [t["n"] for t in r["tracks"]] == ["A1", "A2", "A3", "A4"]
    vc.validate("catalog", svc.catalog())


def test_answer_by_name_of_an_owned_record_reuses_it(tmp_path):
    svc, _, _ = make(tmp_path)
    own(svc)
    FeedFollower(svc, upstream().since).step()
    up = svc.store.get(UP)
    code, a = svc.answerQuestion("q-1", {"answer": "record", "record": {"artist": up["artist"], "title": up["title"]}})
    assert code == 200 and a["record"]["record_id"] == UP and svc.store.list("confirmed")[0]["id"] != "local:1"


@pytest.mark.parametrize("ans", ["guest", "skip"])
def test_guest_and_skip_label_nothing(tmp_path, ans):
    svc, out, labels = make(tmp_path)
    FeedFollower(svc, upstream().since).step()
    assert svc.answerQuestion("q-1", {"answer": ans}) == (200, {"question_id": "q-1", "answer": ans})
    svc.flush()
    assert labels.calls == [] and emitted(out, "question.answered")[-1]["data"]["answer"] == ans


# ---------- a guest's record, named: labelled for the archive, never part of your collection ----------

def test_a_guests_record_by_name_is_added_as_a_guests_and_labels_the_play(tmp_path):
    svc, out, labels = make(tmp_path)
    FeedFollower(svc, upstream().since).step()
    code, a = svc.answerQuestion("q-1", {"answer": "guest", "record": {"artist": "Mountain", "title": "Twin Peaks", "side": "B"}})
    assert code == 200 and a["answer"] == "guest" and a["record"]["side"] == "B"
    vc.validate("event#/$defs/question_answered", a)
    r = svc.store.get(a["record"]["record_id"])
    assert r["status"] == "confirmed" and r["visitor"]
    svc.flush()
    assert labels.calls == [(2, {"record_id": r["id"], "side": "B"})]
    assert [e["type"] for e in out.log][-3:] == ["record.added", "question.answered", "catalog.updated"]
    assert svc.listQuestions()[1]["questions"] == []
    assert next(x for x in svc.catalog()["albums"] if x["id"] == r["id"])["visitor"] is True
    vc.validate("catalog", svc.catalog())


def test_a_guests_record_offline_is_a_local_guests_record_from_the_gaps(tmp_path):
    svc, _, labels = make(tmp_path, net=FixtureTransport(overrides=[(".", 503)]))
    FeedFollower(svc, upstream().since).step()
    code, a = svc.answerQuestion("q-1", {"answer": "guest", "record": {"artist": "Somebody", "title": "Something"}})
    assert code == 200 and a["record"]["record_id"] == "local:1"
    r = svc.store.get("local:1")
    assert r["visitor"] and [t["n"] for t in r["tracks"]] == ["A1", "A2", "A3", "A4"]
    svc.flush()
    assert labels.calls == [(2, {"record_id": "local:1", "side": "A"})]


def test_a_guests_record_already_a_guests_is_reused(tmp_path):
    svc, _, labels = make(tmp_path)
    svc.store.add({"id": "local:5", "artist": "Somebody", "title": "Something", "visitor": True,
                   "tracks": [{"n": "A1", "title": "One"}]})
    FeedFollower(svc, upstream().since).step()
    assert svc.answerQuestion("q-1", {"answer": "guest", "record": {"record_id": "local:5"}})[1]["record"]["record_id"] == "local:5"
    svc.flush()
    assert labels.calls == [(2, {"record_id": "local:5", "side": "A"})]


@pytest.mark.parametrize("how", ["id", "name"])
def test_one_of_your_records_is_never_made_a_guests(tmp_path, how):
    svc, out, labels = make(tmp_path)
    own(svc)
    FeedFollower(svc, upstream().since).step()
    up = svc.store.get(UP)
    ch = {"record_id": UP} if how == "id" else {"artist": up["artist"], "title": up["title"]}
    code, e = svc.answerQuestion("q-1", {"answer": "guest", "record": ch})
    assert code == 409 and "one of your records" in e["error"]
    vc.validate("api#/$defs/error", e)
    assert not svc.store.get(UP)["visitor"] and len(svc.listQuestions()[1]["questions"]) == 1
    svc.flush()
    assert labels.calls == []


def test_a_heard_candidate_named_as_a_guests_record_joins_as_a_guests(tmp_path):
    svc, _, labels = make(tmp_path)
    svc.store.add({"id": "rg:cand", "artist": "Somebody", "title": "Something", "tracks": [], "heard": ["One", "Two"]},
                  status="candidate")
    FeedFollower(svc, upstream().since).step()
    code, a = svc.answerQuestion("q-1", {"answer": "guest", "record": {"record_id": "rg:cand", "side": "A"}})
    assert code == 200
    r = svc.store.get("rg:cand")
    assert r["status"] == "confirmed" and r["visitor"] and r["tracks"]
    svc.flush()
    assert labels.calls == [(2, {"record_id": "rg:cand", "side": "A"})]


def test_undo_and_unknown(tmp_path):
    svc, _, _ = make(tmp_path)
    FeedFollower(svc, upstream().since).step()
    assert svc.answerQuestion("q-1", {"answer": "undo"})[0] == 409
    assert svc.answerQuestion("q-9", {"answer": "skip"})[0] == 404
    assert svc.answerQuestion("q-1", {"answer": "record", "record": {"record_id": "rg:none"}})[0] == 404


def test_label_calls_wait_for_the_identifier(tmp_path):
    svc, _, labels = make(tmp_path)
    own(svc)
    FeedFollower(svc, upstream().since).step()
    labels.down = True
    svc.answerQuestion("q-1", {"answer": "record", "record": {"record_id": UP}})
    svc.flush()
    assert labels.calls == [] and len(svc.store.label_peek()) == 1
    labels.down = False
    svc.flush()
    assert labels.calls == [(2, {"record_id": UP, "side": "A"})] and svc.store.label_peek() == []


def test_a_waiting_label_for_a_record_that_is_gone_is_dropped(tmp_path):
    svc, _, labels = make(tmp_path)
    own(svc)
    FeedFollower(svc, upstream().since).step()
    labels.down = True
    svc.answerQuestion("q-1", {"answer": "record", "record": {"record_id": UP}})
    svc.flush()
    svc.store.delete(UP)                                  # replaced (a re-migration) while the identifier was down
    labels.down = False
    svc.flush()
    assert labels.calls == [] and svc.store.label_peek() == []


def test_a_refused_label_call_is_dropped(tmp_path):
    svc, _, labels = make(tmp_path)
    own(svc)
    FeedFollower(svc, upstream().since).step()
    labels.refuse = True
    svc.answerQuestion("q-1", {"answer": "record", "record": {"record_id": UP}})
    svc.flush()
    assert svc.store.label_peek() == []


# ---------- both components for real: catalog follows web-api over HTTP and publishes into it ----------

def test_catalog_and_web_api_together(tmp_path):
    api = WebApi(vc.load_config({"web_api": {"db": str(tmp_path / "events.sqlite3")}}), token=TOKEN)
    wsrv = wserve(api, "127.0.0.1:0")
    threading.Thread(target=wsrv.serve_forever, daemon=True).start()
    web = f"http://127.0.0.1:{wsrv.server_address[1]}"
    try:
        cfg = vc.load_config({"catalog": {"db": str(tmp_path / "c.sqlite3"), "covers": str(tmp_path / "covers")}})
        store = CatalogStore(cfg["catalog"]["db"])
        http = Http("x", store, transport=FixtureTransport(), sleep=lambda s: None)
        labels = Labels()
        svc = CatalogService(cfg, store=store, resolver=Resolver(cfg["catalog"], http=http, store=store),
                             outbox_send=http_sender(web, TOKEN), label_send=labels)
        own(svc)
        follower = FeedFollower(svc, http_fetch(web))
        for e in upstream().log:
            api.publish({k: e[k] for k in ("v", "ts", "type", "source", "data")})
        follower.step()
        svc.flush()                                                     # question.asked + catalog.updated -> web-api
        follower.step()                                                 # ... and back: the catalog reads its own events
        feed = api.log.since(0, 1000)["events"]
        asked = [e for e in feed if e["type"] == "question.asked"]
        assert len(asked) == 1 and asked[0]["source"] == "catalog"
        svc.answerQuestion("q-1", {"answer": "record", "record": {"record_id": UP}})
        svc.flush()
        types = [e["type"] for e in api.log.since(0, 1000)["events"]]
        assert types[-2:] == ["question.answered", "catalog.updated"] and labels.calls
        for e in api.log.since(0, 1000)["events"]:
            vc.validate("event", e)
        assert svc.listQuestions()[1]["questions"] == []
    finally:
        wsrv.shutdown()
        wsrv.server_close()


@pytest.mark.parametrize("ans", [None, "skip"])
def test_a_replayed_log_changes_nothing(tmp_path, ans):
    """web-api's log changed (a new log id): the follower reads it again from its start. Events the catalog already
    holds (same seq) count once, and a question is not asked again, answered or not."""
    svc, out, _ = make(tmp_path)
    own(svc)
    src = upstream()
    FeedFollower(svc, src.since).step()
    if ans:
        svc.answerQuestion("q-1", {"answer": ans})
    svc.flush()
    plays, n_out, n_feed = svc.plays(), len(out.log), len(svc.store.feed_all())
    src.log_id = "another-log"
    f = FeedFollower(svc, src.since, log=lambda m: None)
    assert f.step() == len(src.log) and svc.store.kv_get("feed_log") == "another-log"
    svc.flush()
    assert svc.plays()["records"] == plays["records"] and len(svc.store.feed_all()) == n_feed   # (generated: now)
    assert [e["type"] for e in out.log[n_out:]] == [] and len(svc.listQuestions()[1]["questions"]) == (0 if ans else 1)


def _side(feed, pid, at):
    """One labelled side of UP on a feed: started, ended, labelled (three events)."""
    for i, (typ, data) in enumerate([("play.started", {"play_id": pid}),
                                     ("play.ended", {"play_id": pid, "duration_s": 60.0, "quality": "clean",
                                                     "status": "labelled"}),
                                     ("play.labelled", {"play_id": pid, "record_id": UP, "side": "A", "how": "local"})]):
        feed.publish({"v": 1, "ts": f"2026-12-{at}T20:00:0{i}Z", "type": typ, "source": "identifier", "data": data})


def _up_plays(svc):
    return svc.plays()["records"].get(UP, {}).get("plays", 0)


def test_a_new_log_reusing_seqs_keeps_its_plays(tmp_path):
    """web-api's database was replaced: the new log hands out seqs 1.. again, for other events. They count."""
    svc, _, _ = make(tmp_path)
    own(svc)
    old = FakeFeed()
    _side(old, 50, "11")
    FeedFollower(svc, old.since, log=lambda m: None).step()
    assert _up_plays(svc) == 1
    new = FakeFeed()                                          # another log id, seqs 1..6
    _side(new, 51, "12")
    _side(new, 52, "13")
    FeedFollower(svc, new.since, log=lambda m: None).step()
    assert _up_plays(svc) == 3 and len(svc.store.feed_all()) == 9
    assert [e["data"]["play_id"] for e in svc.store.feed_all()] == [50] * 3 + [51] * 3 + [52] * 3   # the order read


def test_an_older_copy_of_the_log_reusing_seqs_keeps_its_plays(tmp_path):
    """The same log restored without its high-water file: the follower moves back to its end, and the seqs handed
    out after that (already used for events it read before) are new events. They count."""
    svc, _, _ = make(tmp_path)
    own(svc)
    feed = FakeFeed()
    _side(feed, 50, "11")
    _side(feed, 51, "12")
    FeedFollower(svc, feed.since, log=lambda m: None).step()
    assert _up_plays(svc) == 2
    feed.log, feed._seq = feed.log[:3], 3                   # the copy ends after the first side
    f = FeedFollower(svc, feed.since, log=lambda m: None)
    f.step()
    assert svc.store.kv_get("feed_seq") == "3"
    _side(feed, 52, "13")                                     # seqs 4..6 again
    f.step()
    assert _up_plays(svc) == 3 and svc.store.kv_get("feed_seq") == "6"
