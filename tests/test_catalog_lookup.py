"""Looking a record up (decision 73): from a review item's songs (and the other side's, when the record was turned over),
and from what's printed (catalog number, title, artist). Fixtures: Elton John - Goodbye Yellow Brick Road (owned)."""
import json
import re

import pytest

from needlestack.catalog import lookup as L
from test_catalog_service import TOKEN, Rig  # noqa: F401  (the HTTP rig: every response checked against the contract)

GYBR = "rg:80df0f1b-4ce7-348a-aa1b-0d31ebff111a"
GYBR_1973 = "mb:00c29cb4-7411-3932-ae77-10db473c9de9"
ALBUMS = json.dumps({"release-groups": [{"id": "80df0f1b-4ce7-348a-aa1b-0d31ebff111a", "title": "Goodbye Yellow Brick Road",
                                         "primary-type": "Album", "first-release-date": "1973-10-05",
                                         "artist-credit": [{"name": "Elton John", "joinphrase": ""}]}]}).encode()


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("NEEDLESTACK_ADMIN_TOKEN", TOKEN)
    r = Rig(tmp_path)
    r.net.overrides = [(re.compile(r"musicbrainz\.org/ws/2/release-group\?query=artist"), (200, {}, ALBUMS))]
    yield r
    r.stop()


def play(rig, pid, songs, start, end, secs, album=None):
    evs = [("play.started", {"play_id": pid}, start)]
    evs += [("track.identified", {"play_id": pid, "index": i, "track": {"artist": "Elton John", "title": t, **({"album": album} if album else {})},
                                  "method": "recognizer", "evidence": []}, start) for i, t in enumerate(songs)]
    evs.append(("play.ended", {"play_id": pid, "duration_s": secs, "quality": "clean"}, end))
    for k, (ty, data, ts) in enumerate(evs):
        seq = pid * 100 + k
        body = {"v": 1, "seq": seq, "ts": ts, "type": ty, "source": "test", "data": data}
        rig.svc.store.feed_put(body)


def looked(rig, key):
    rig.svc.lookups_wait()
    code, _, page = rig.call("GET", "/lookups", op="listLookups")
    assert code == 200
    return next(d for d in page["lookups"] if d["for"] == key)


def test_a_play_is_looked_up_by_its_songs_ranked_with_reasons_and_picking_one_answers_it(rig):
    play(rig, 7, ["Candle in the Wind", "Bennie and the Jets"], "2026-12-26T20:00:00Z", "2026-12-26T20:19:00Z", 1140.0, album="Diamonds")
    q = rig.svc.store.question_add("what_record", "Something played at 13:00. What was it?", 7)
    code, _, doc = rig.call("POST", "/lookups", {"for": f"review:{q['id']}", "item": q["id"]}, op="lookupRecord")
    assert code == 202 and doc["status"] == "running" and doc["evidence"]["songs"] == ["Candle in the Wind", "Bennie and the Jets"]
    lk = looked(rig, f"review:{q['id']}")
    assert lk["status"] == "done" and lk["options"][0]["ref"] == GYBR and lk["best"] == GYBR
    top = lk["options"][0]
    assert any(r.startswith("2 of 2 heard songs") and r.endswith("in order") for r in top["reasons"]) and "record_id" not in top
    _, _, rev = rig.call("GET", "/review", op="listReview")
    assert rev["items"][0]["lookup"]["best"] == GYBR                       # the card shows it
    code, _, out = rig.call("POST", f"/review/{q['id']}/answer", {"answer": "record", "record": {"ref": top["ref"]}}, op="answerReview")
    assert code == 200 and rig.svc.store.get(GYBR)["status"] == "confirmed"
    _, _, page = rig.call("GET", "/lookups", op="listLookups")
    assert page["lookups"] == []                                          # answered: its lookup is gone


def test_the_other_side_counts_when_the_record_was_turned_over(rig):
    play(rig, 7, ["Funeral for a Friend / Love Lies Bleeding", "Candle in the Wind"], "2026-12-26T20:00:00Z", "2026-12-26T20:19:00Z", 1140.0)
    play(rig, 8, ["Bennie and the Jets"], "2026-12-26T20:21:30Z", "2026-12-26T20:40:00Z", 1110.0)
    play(rig, 9, ["Bennie and the Jets"], "2026-12-26T23:00:00Z", "2026-12-26T23:18:00Z", 1080.0)   # hours later: not a flip
    q = rig.svc.store.question_add("what_record", "What was it?", 8)
    rig.call("POST", "/lookups", {"for": f"review:{q['id']}"}, op="lookupRecord")                   # item defaults to the for
    lk = looked(rig, f"review:{q['id']}")
    assert lk["evidence"]["flip"] == ["Funeral for a Friend / Love Lies Bleeding", "Candle in the Wind"]
    assert "2 of 2 songs from the other side too" in lk["options"][0]["reasons"]
    assert rig.svc._flip(9, rig.svc.store.recognized(9)) == ([], False)


def test_whats_printed_finds_the_pressing_by_its_catalog_number(tmp_path):
    rig = Rig(tmp_path, lookups=["musicbrainz", "discogs"])
    body = {"for": "intake:5", "intake": 5, "artist": "Elton John", "catno": "DJLPD 1001-A", "kind": "LP", "photo": {"file": "9-r0.jpg"}}
    assert rig.call("POST", "/lookups", body, op="lookupRecord")[0] == 202
    lk = looked(rig, "intake:5")
    refs = {o["ref"]: o for o in lk["options"]}
    assert GYBR_1973 in refs and "discogs:90010" in refs                  # both sources' pressing; the label's side letter dropped
    assert all("catalog number DJLPD 1001" in o["reasons"] and "artist as printed" in o["reasons"] for o in refs.values())
    assert lk["intake"] == 5 and lk["photo"] == {"file": "9-r0.jpg"}
    assert any("catno=DJLPD+1001" in u for u, _ in rig.net.calls)
    rig.stop()


def test_a_photo_with_no_catalog_number_hit_is_searched_by_its_artist_and_songs(tmp_path):
    """From real intake photos: ABBA, the Everly Brothers... found nothing, "no artist to search for", because the
    artist printed on the label wasn't read from the lookup's printed fields."""
    rig = Rig(tmp_path, lookups=["musicbrainz", "discogs"])
    body = {"for": "intake:6", "intake": 6, "artist": "Elton John", "catno": "ZZ-0000", "kind": '7"',
            "songs": ["Candle in the Wind", "Bennie and the Jets"]}
    assert rig.call("POST", "/lookups", body, op="lookupRecord")[0] == 202
    lk = looked(rig, "intake:6")
    assert not any("no artist to search for" in n for n in lk["notes"])
    assert any("Elton" in u and "catno" not in u for u, _ in rig.net.calls)         # searched by who it is, not just the number
    assert L.artist_of({"printed": {"artist": "ABBA"}, "heard": []}) == "ABBA"
    rig.stop()


def test_songs_on_the_labels_count_and_a_kind_that_doesnt_fit_is_marked_down():
    d = {"id": GYBR, "artist": "Elton John", "title": "Goodbye Yellow Brick Road", "kind": "LP", "vinyl": True,
         "tracks": [{"n": "A1", "title": "Candle in the Wind"}, {"n": "A2", "title": "Bennie and the Jets"}]}
    ev = {"heard": [], "printed": {"artist": "Elton John", "kind": '7"'}, "songs": ["Candle in the Wind"]}
    score, _, reasons, _ = L._score(d, ev, {"title"}, {})
    assert "1 of 1 song on the label" in reasons and 'an LP; what you photographed is a 7"' in reasons and score == pytest.approx(0.3)
    assert L.catno_core("BUY 50 A") == "BUY 50" and L.catno_core("DJLPD-1001-B") == "DJLPD-1001" and L.catno_core("PB 6000") == "PB 6000"


def test_lookups_say_why_not(rig):
    q = rig.svc.store.question_add("what_record", "What was it?", 99)                        # nothing heard
    assert rig.call("POST", "/lookups", {"for": f"review:{q['id']}"}, op="lookupRecord")[0] == 409
    assert rig.call("POST", "/lookups", {"for": "review:q-404"}, op="lookupRecord")[0] == 404
    assert rig.call("POST", "/lookups", {"for": f"review:{q['id']}", "item": "q-other"}, op="lookupRecord")[0] == 422
    s = rig.svc.store.question_add("which_side", "Which side?", 99)
    assert rig.call("POST", "/lookups", {"for": f"review:{s['id']}"}, op="lookupRecord")[0] == 409
    assert rig.call("POST", "/lookups", {"for": "intake:1", "artist": "Elton John"}, token=None, op="lookupRecord")[0] == 401
    assert rig.call("POST", "/lookups", {"for": "elsewhere:1"}, op="lookupRecord")[0] == 422


def test_a_lookup_running_when_the_catalog_stopped_is_marked_failed(rig):
    rig.svc.store.kv_set("lookup:intake:3", json.dumps({"for": "intake:3", "status": "running", "started": "2026-12-27T10:00:00Z",
                                                        "evidence": {"artist": "Elton John"}, "options": [], "notes": []}))
    rig.stop()
    rig.start()
    lk = looked(rig, "intake:3")
    assert lk["status"] == "failed" and "restarted" in lk["error"]


def test_a_photo_for_a_review_item_files_the_pick_and_answers_the_item(rig):
    play(rig, 7, ["Candle in the Wind"], "2026-12-26T20:00:00Z", "2026-12-26T20:19:00Z", 1140.0)
    q = rig.svc.store.question_add("what_record", "What was it?", 7)
    body = {"kind": '7"', "sides": [{"side": "A", "title": "Candle in the Wind"}], "artist": "Elton John", "ref": GYBR,
            "review": q["id"], "side": "A"}
    code, _, out = rig.call("POST", "/proposals", body, op="proposeRecord")
    assert code == 200 and out["status"] == "confirmed" and out["review"] == q["id"] and out["record_id"] == GYBR
    r = rig.svc.store.get(GYBR)
    assert r["kind"] == "LP"                                               # the picked record says what it is, not the photo's guess
    assert rig.svc.store.question(q["id"])["status"] == "answered"
    code, _, out = rig.call("POST", "/proposals", {"kind": '7"', "sides": [{"side": "A", "title": "Saturday Night's Alright"}],
                                                   "artist": "Elton John", "ref": "printed"}, op="proposeRecord")
    assert code == 200 and out["status"] == "confirmed" and out["record_id"].startswith("local:") and not out["matched"]
    lp = {"kind": "LP", "sides": [], "artist": "Elton John", "title": "Caribou", "ref": "printed"}
    assert rig.call("POST", "/proposals", lp, op="proposeRecord")[0] == 409
    assert rig.call("POST", "/proposals", {"kind": "LP", "sides": [], "ref": "not a link"}, op="proposeRecord")[0] == 422


def test_the_cli_looks_an_item_up_and_says_how_to_answer(rig):
    play(rig, 7, ["Candle in the Wind", "Bennie and the Jets"], "2026-12-26T20:00:00Z", "2026-12-26T20:19:00Z", 1140.0)
    q = rig.svc.store.question_add("what_record", "What was it?", 7)
    code, text = rig.cli("lookup", q["id"])
    link = "https://musicbrainz.org/release-group/80df0f1b-4ce7-348a-aa1b-0d31ebff111a"
    assert code == 0 and "Elton John - Goodbye Yellow Brick Road" in text and "<- best" in text and link in text
    assert f"needlestack review {q['id']} LINK" in text
    code, text = rig.cli("review", q["id"], link)
    assert code == 0 and rig.svc.store.get(GYBR)["status"] == "confirmed"


class _Discogs:
    def __init__(self, by_number):
        self.by_number, self.asked = by_number, []

    def by_catno(self, catno, artist=""):
        return [{"ref": "discogs:1", "artist": self.by_number, "title": "Whatever"}]

    def search(self, artist, title):
        return []

    def release_with(self, artist, songs, single=False):
        self.asked.append(songs)
        return "discogs:2", False


class _Resolver:
    def __init__(self, src):
        self.sources, self.lookups = {"discogs": src}, ["discogs"]


@pytest.mark.parametrize("by_number", ["Burl Ives", "Sam Cooke"])
def test_a_number_finding_a_record_still_searches_by_song(by_number):
    """From real intake photos: a misread catalog number found another record (someone else's, or another of the
    artist's: Discogs matches numbers loosely), and that stopped the search by song that would have found the single."""
    searched = True
    src = _Discogs(by_number)
    ev = {"heard": [], "printed": {"artist": "Sam Cooke", "catno": "3-106", "kind": '7"'}, "songs": ["Win Your Love for Me"]}
    found = L.gather(_Resolver(src), ev, [])
    assert bool(src.asked) == searched and ("discogs:2" in found) == searched and "discogs:1" in found


def test_the_pressing_whose_numbers_and_label_are_on_the_photo_is_ahead_of_other_pressings():
    """From real intake photos: pressings of one single scored the same, so none was best (decision 95)."""
    track = [{"n": "A", "title": "Dancing Queen"}, {"n": "B", "title": "That's Me"}]
    us = {"id": "discogs:1", "artist": "ABBA", "title": "Dancing Queen", "kind": '7"', "vinyl": True, "tracks": track,
          "pressing": {"labels": ["Atlantic"], "catnos": ["45-3372"], "matrix": ["ST-A-32899 SP", "ST-A-32904 SP"]}}
    uk = {**us, "id": "discogs:2", "pressing": {"labels": ["Epic"], "catnos": ["EPC 4499"], "matrix": ["EPC-4499-A1"]}}
    ev = {"heard": [], "printed": {"artist": "ABBA", "label": "ATLANTIC RECORDS", "kind": '7"'},
          "songs": ["Dancing Queen", "That's Me"], "numbers": ["45-3372", "ST-A-32899"]}
    a, _, why, _ = L._score(us, ev, {"songs"}, {})
    b, _, _, _ = L._score(uk, ev, {"songs"}, {})
    assert a - b >= L.BEST_GAP
    assert "catalog number 45-3372 on this pressing" in why and "matrix ST-A-32899 as on this pressing" in why
    assert "label ATLANTIC RECORDS as on this pressing" in why
    found = L._score(us, ev, {"catno"}, {})[2]                       # found by its number already: counted once
    assert not any("on this pressing" in r and r.startswith("catalog number") for r in found)


class _Pressings(_Discogs):
    def __init__(self, drafts):
        super().__init__("Kool & the Gang")
        self.drafts = drafts

    def by_catno(self, catno, artist=""):
        return [{"ref": f"discogs:{i}", "artist": d["artist"], "title": d["title"]} for i, d in self.drafts.items()]

    def release_with(self, artist, songs, single=False):
        return None, False

    def draft(self, ref, songs=()):
        d = self.drafts[int(ref.split(":")[1])]
        return {"id": ref, "kind": '7"', "vinyl": True, **d}


def _single(title, *songs):
    return {"artist": "Kool & the Gang", "title": title, "tracks": [{"n": n, "title": t} for n, t in zip("ABCD", songs)]}


@pytest.mark.parametrize("second, best", [(_single("Joanna / Place for Us", "Joanna", "Place for Us"), True),
                                          (_single("Joanna EP", "Joanna", "Place for Us", "Tonight"), False)])
def test_pressings_of_one_record_dont_keep_it_from_being_best(second, best):
    """From real intake photos: three pressings of one single tied, titled differently, so none was best."""
    src = _Pressings({1: _single("Joanna", "Joanna", "Place for Us"), 2: second})
    ev = {"heard": [], "printed": {"artist": "Kool & the Gang", "catno": "DE 829", "kind": '7"'},
          "songs": ["Joanna", "Place for Us"]}
    opts, got, _ = L.run(_Resolver(src), ev)
    assert len(opts) == 2 and abs(opts[0]["score"] - opts[1]["score"]) < 0.01 and bool(got) == best


def test_a_loose_number_match_counts_half_and_a_singles_two_sides_count_extra():
    """From real intake photos: a misread "3-106" found an LP whose number only looks like it, scoring as much as the
    single both of whose sides were on the labels (decision 95)."""
    lp = {"id": "discogs:1", "artist": "Sam Cooke", "title": "Around the World", "kind": "LP", "vinyl": True,
          "tracks": [{"n": "A1", "title": "Win Your Love for Me"}], "pressing": {"labels": ["Keen"], "catnos": ["A-2006"]}}
    single = {"id": "discogs:2", "artist": "Sam Cooke", "title": "Win Your Love for Me", "kind": '7"', "vinyl": True,
              "tracks": [{"n": "A", "title": "Win Your Love for Me"}, {"n": "B", "title": "Love Song from \"Houseboat\""}],
              "pressing": {"labels": ["Keen"], "catnos": ["3-2006"]}}
    ev = {"heard": [], "printed": {"artist": "Sam Cooke", "catno": "3-106", "kind": '7"'},
          "songs": ["Win Your Love for Me", "Love Song from \"Houseboat\" (Almost in Your Arms)"]}
    a, _, why_lp, _ = L._score(lp, ev, {"catno"}, {})
    b, _, why, _ = L._score(single, ev, {"songs"}, {})
    assert "catalog number like 3-106 (A-2006)" in why_lp and "both sides as on the labels" in why
    assert b - a >= L.BEST_GAP and b >= L.BEST_MIN
    exact = {**lp, "pressing": {"catnos": ["3-106"]}}
    assert "catalog number 3-106" in L._score(exact, ev, {"catno"}, {})[2]


def test_a_song_hit_is_looked_at_even_when_a_short_number_finds_a_page_of_strangers():
    """From real intake photos: "50" (misread) found ten other records, which filled the candidates before the single
    the song search had found was looked at."""
    class Flood(_Discogs):
        def by_catno(self, catno, artist=""):
            return [{"ref": f"discogs:{i}", "artist": f"Stranger {i}", "title": f"Record {i}"} for i in range(1, 20)]

        def release_with(self, artist, songs, single=False):
            return "discogs:99", False

        def draft(self, ref, songs=()):
            if ref == "discogs:99":
                return {"id": ref, "artist": "Sam Cooke", "title": "Win Your Love for Me", "kind": '7"', "vinyl": True,
                        "tracks": [{"n": "A", "title": "Win Your Love for Me"}, {"n": "B", "title": "Love Song from \"Houseboat\""}]}
            return {"id": ref, "artist": "Stranger", "title": ref, "kind": "LP", "vinyl": True, "tracks": [{"n": "A1", "title": "x"}]}

    ev = {"heard": [], "printed": {"artist": "Sam Cooke", "catno": "50", "kind": '7"'},
          "songs": ["Win Your Love for Me", "Love Song from \"Houseboat\""]}
    opts, best, _ = L.run(_Resolver(Flood("x")), ev)
    assert best == "discogs:99" and opts[0]["ref"] == "discogs:99"


def test_a_guests_record_picked_from_a_lookup_joins_as_a_guests_and_labels_the_play(rig):
    play(rig, 7, ["Candle in the Wind", "Bennie and the Jets"], "2026-12-26T20:00:00Z", "2026-12-26T20:19:00Z", 1140.0)
    q = rig.svc.store.question_add("what_record", "Something played at 13:00. What was it?", 7)
    code, _, out = rig.call("POST", f"/review/{q['id']}/answer", {"answer": "guest", "record": {"ref": GYBR, "side": "B"}},
                            op="answerReview")
    assert code == 200 and out == {"id": q["id"], "answer": "guest", "record": {
        "record_id": GYBR, "artist": "Elton John", "title": "Goodbye Yellow Brick Road", "side": "B"}}
    r = rig.svc.store.get(GYBR)
    assert r["status"] == "confirmed" and r["visitor"]
    assert [x[1:] for x in rig.svc.store.label_peek()] == [(7, {"record_id": GYBR, "side": "B"})]
    q2 = rig.svc.store.question_add("what_record", "And this?", 8)              # now it's a guest's: reused, not refused
    assert rig.call("POST", f"/review/{q2['id']}/answer", {"answer": "guest", "record": {"ref": GYBR}}, op="answerReview")[0] == 200
    rig.svc.store.update(GYBR, visitor=False)                                   # yours after all: never made a guest's
    q3 = rig.svc.store.question_add("what_record", "And this one?", 9)
    code, _, e = rig.call("POST", f"/review/{q3['id']}/answer", {"answer": "guest", "record": {"ref": GYBR}}, op="answerReview")
    assert code == 409 and "one of your records" in e["error"] and not rig.svc.store.get(GYBR)["visitor"]
