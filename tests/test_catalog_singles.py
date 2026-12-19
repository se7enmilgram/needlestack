"""Decision 49: a single is filed when both its sides are heard back to back; same-title sides ask which side."""
import json

import needlestack.contracts as vc
from fakes.feed import FakeFeed
from fakes.http import FixtureTransport
from needlestack.catalog.http import Http
from needlestack.catalog.resolve import Resolver
from needlestack.catalog.service import CatalogService
from needlestack.catalog.store import CatalogStore


class Labels:
    def __init__(self):
        self.calls = []

    def __call__(self, play_id, body):
        vc.validate("api#/$defs/record_choice", body)
        self.calls.append((play_id, body))


def make(tmp_path, rule="handful"):
    cfg = vc.load_config({"catalog": {"db": str(tmp_path / "c.sqlite3"), "covers": str(tmp_path / "covers"),
                                      "commit_rule": rule}, "site": {"timezone": "UTC"}})
    store = CatalogStore(cfg["catalog"]["db"])
    http = Http("x", store, transport=FixtureTransport(overrides=[(".", 503)]), sleep=lambda s: None)   # offline
    out, labels = FakeFeed(), Labels()
    svc = CatalogService(cfg, store=store, resolver=Resolver(cfg["catalog"], http=http, store=store,
                                                              covers_dir=tmp_path / "covers"),
                         outbox_send=out.publish, label_send=labels)
    return svc, out, labels


class Evening:
    def __init__(self, svc):
        self.svc, self.seq, self.t = svc, 0, 1797200000

    def ev(self, typ, data):
        self.seq += 1
        ts = f"{__import__('datetime').datetime.fromtimestamp(self.t, __import__('datetime').timezone.utc):%Y-%m-%dT%H:%M:%SZ}"
        self.svc.on_event({"v": 1, "seq": self.seq, "ts": ts, "type": typ, "source": "identifier", "data": data})

    def play(self, pid, title, artist, secs=200, gaps=0, gap_before=40, extra_songs=()):
        self.t += gap_before
        self.ev("play.started", {"play_id": pid})
        self.ev("track.started", {"play_id": pid, "index": 0, "offset_s": 0})
        self.t += 20
        for i, (tt, aa) in enumerate([(title, artist), *extra_songs]):
            self.ev("track.identified", {"play_id": pid, "index": i, "track": {"title": tt, "artist": aa},
                                         "method": "recognizer", "recognizer": "shazam", "evidence": []})
        for g in range(gaps):
            self.ev("track.started", {"play_id": pid, "index": g + 1, "offset_s": 60 * (g + 1)})
        self.t += secs - 20
        self.ev("play.ended", {"play_id": pid, "duration_s": secs, "quality": "clean", "status": "pending"})


def emitted(svc, out, typ):
    svc.flush()                                       # events leave through the outbox
    return [e["data"] for e in out.log if e["type"] == typ]


def test_both_sides_back_to_back_make_the_single_and_label_each_side(tmp_path):
    svc, out, labels = make(tmp_path)
    ev = Evening(svc)
    ev.play(1, "Lady Love Me (One More Time)", "George Benson")
    ev.play(2, "In Search of a Dream", "George Benson")
    [r] = svc.store.list()
    assert r["kind"] == '7"' and r["id"].startswith("local:") and r["title"] == "Lady Love Me (One More Time) / In Search of a Dream"
    assert [(t["n"], t["title"]) for t in r["tracks"]] == [("A", "Lady Love Me (One More Time)"), ("B", "In Search of a Dream")]
    assert [e["rule"] for e in emitted(svc, out, "record.committed")] == ["both_sides"]
    assert any(q["kind"] == "confirm_record" for q in emitted(svc, out, "question.asked"))
    assert [(pid, b["side"]) for pid, b in labels.calls] == [(1, "A"), (2, "B")]   # sent to the identifier


def test_lp_sides_with_one_recognised_song_are_not_a_single(tmp_path):
    svc, out, _ = make(tmp_path)
    ev = Evening(svc)
    ev.play(1, "When the Music's Over", "The Doors", secs=1100)          # too long for a single's side
    ev.play(2, "Strange Days", "The Doors", secs=1000)
    ev.play(3, "Candidate", "Joy Division", secs=300, gaps=2)          # gaps between tracks: an LP side
    ev.play(4, "Insight", "Joy Division", secs=280, gaps=1)
    ev.play(5, "Song A", "Artist X")
    ev.play(6, "Song B", "Artist X", gap_before=900)                  # turned over too late
    ev.play(7, "Song C", "Artist Y")
    ev.play(8, "Song D", "Someone Else")                              # different artist
    assert svc.store.list() == [] and not emitted(svc, out, "record.committed")


def test_never_keeps_the_single_as_a_candidate(tmp_path):
    svc, out, _ = make(tmp_path, rule="never")
    ev = Evening(svc)
    ev.play(1, "Galaxy", "War")
    ev.play(2, "Love Is All Around", "War")
    [c] = svc.store.list("candidate")
    assert c["evidence"][0].startswith("both sides of a single heard back to back") and svc.store.list() == []


def test_sides_of_an_owned_record_are_left_alone(tmp_path):
    svc, out, _ = make(tmp_path)
    svc.store.add({"id": "local:1", "kind": '7"', "artist": "Odyssey", "title": "Native New Yorker",
                   "tracks": [{"n": "A", "title": "Native New Yorker"}, {"n": "B", "title": "Ever Lovin' Sam"}]})
    ev = Evening(svc)
    ev.play(1, "Ever Lovin' Sam", "Odyssey")
    ev.play(2, "Native New Yorker", "Odyssey")
    assert len(svc.store.list()) == 1 and not emitted(svc, out, "record.committed")


def test_same_title_both_sides_asks_which_side_and_the_answer_labels_the_play(tmp_path):
    svc, out, labels = make(tmp_path)
    ev = Evening(svc)
    ev.play(1, "Theme from Big Time", "Smokey Robinson")
    ev.play(2, "Theme from Big Time", "Smokey Robinson")
    [r] = svc.store.list()
    assert [t["title"] for t in r["tracks"]] == ["Theme from Big Time", "Theme from Big Time (instrumental?)"]
    asks = [q for q in emitted(svc, out, "question.asked") if q["kind"] == "which_side"]
    assert [q["play_id"] for q in asks] == [1, 2] and not labels.calls          # nothing guessed
    for q in asks:
        vc.validate("event#/$defs/question_asked", q)
        assert [s["side"] for s in q["sides"]] == ["A", "B"]
    code, body = svc.answerQuestion(asks[1]["question_id"], {"answer": "record", "record": {"record_id": r["id"], "side": "B"}})
    svc.flush()
    assert code == 200 and labels.calls == [(2, {"record_id": r["id"], "side": "B"})]
    code, _ = svc.answerQuestion(asks[0]["question_id"], {"answer": "record", "record": {"record_id": r["id"], "side": "C"}})
    assert code == 409                                                 # only the sides asked about


def test_a_later_play_labelled_by_title_on_a_same_title_single_is_asked_about(tmp_path):
    svc, out, _ = make(tmp_path)
    svc.store.add({"id": "local:3", "kind": '7"', "artist": "War", "title": "Galaxy",
                   "tracks": [{"n": "A", "title": "Galaxy"}, {"n": "B", "title": "Galaxy (Instrumental)"}]})
    ev = Evening(svc)
    ev.play(9, "Galaxy", "War")
    ev.ev("play.labelled", {"play_id": 9, "record_id": "local:3", "side": "A", "how": "recognizer"})
    ev.ev("play.labelled", {"play_id": 9, "record_id": "local:3", "side": "A", "how": "recognizer"})
    asks = [q for q in emitted(svc, out, "question.asked") if q["kind"] == "which_side"]
    assert len(asks) == 1 and asks[0]["play_id"] == 9                 # asked once
    ev.play(10, "Galaxy", "War")
    ev.ev("play.labelled", {"play_id": 10, "record_id": "local:3", "side": "B", "how": "local"})   # fingerprints know
    assert len([q for q in emitted(svc, out, "question.asked") if q["kind"] == "which_side"]) == 1


def test_a_local_single_keeps_the_credited_artist_not_the_matching_form(tmp_path):
    # Kool & The Gang (owned): "&" splits the name for matching, but the record keeps the whole credit
    svc, out, labels = make(tmp_path)
    ev = Evening(svc)
    ev.play(1, "Open Sesame (Part 1)", "Kool & The Gang")
    ev.play(2, "Open Sesame (Part 2)", "Kool & The Gang")
    [r] = svc.store.list()
    assert r["id"].startswith("local:") and r["artist"] == "Kool & The Gang"
