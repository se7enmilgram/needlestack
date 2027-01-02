"""Offline (`[catalog] lookups = []`): nothing is ever sent to a source, records are typed by hand (addRecord with
sides, a side's tracks replaced with updateRecord), intake files an LP as printed and typed, and Review's answers
build a local record side by side. Plus: the HTTP client fails fast when a host can't be reached at all."""
import errno
import json
import socket
import urllib.error

import pytest

import needlestack.contracts as vc
from needlestack.catalog import http as H
from needlestack.catalog import manual
from needlestack.catalog.http import Http, SourceError
from needlestack.catalog.resolve import OFF, Resolver
from needlestack.catalog.server import component
from test_catalog_service import TOKEN, Rig  # noqa: F401  (the HTTP rig: every response checked against the contract)

CLIMBING = {"artist": "Mountain", "title": "Climbing!", "kind": "LP", "year": "1970", "sides": [
    {"side": "A", "tracks": [{"title": "Mississippi Queen", "length_s": 152}, {"title": "Never in My Life"}]},
    {"side": "B", "text": "B1. For Yasgur's Farm 3:23\nSittin' on a Rainbow 2:23"}]}


class Clock:
    def __init__(self):
        self.t, self.slept = 1000.0, []

    def sleep(self, s):
        self.slept.append(s)
        self.t += s

    def mono(self):
        return self.t


# ---------- failing fast when there's no network ----------

@pytest.mark.parametrize("exc", [
    socket.gaierror(8, "nodename nor servname provided"),
    ConnectionRefusedError(errno.ECONNREFUSED, "refused"),
    OSError(errno.ENETUNREACH, "Network is unreachable"),
    OSError(errno.EHOSTUNREACH, "No route to host"),
    urllib.error.URLError(socket.gaierror(-2, "Name or service not known")),
])
def test_an_unreachable_host_is_one_attempt_and_then_left_alone_for_a_minute(exc):
    calls, clock = [], Clock()

    def down(url, headers, timeout):
        calls.append(url)
        raise exc
    h = Http("x", transport=down, sleep=clock.sleep, monotonic=clock.mono)
    with pytest.raises(SourceError, match="unreachable"):
        h.get("https://musicbrainz.org/ws/2/a")
    assert len(calls) == 1 and clock.slept == []                          # no retries, no backoff
    with pytest.raises(SourceError, match="not asked again"):
        h.get("https://musicbrainz.org/ws/2/b")
    assert len(calls) == 1
    clock.t += H.DOWN_S
    with pytest.raises(SourceError):
        h.get("https://musicbrainz.org/ws/2/c")
    assert len(calls) == 2                                                 # a minute on, it's asked again


@pytest.mark.parametrize("exc", [TimeoutError("timed out"), ConnectionResetError(errno.ECONNRESET, "reset"),
                                 urllib.error.URLError(TimeoutError("timed out"))])
def test_timeouts_and_dropped_connections_are_still_retried(exc):
    calls, clock = [], Clock()

    def flaky(url, headers, timeout):
        calls.append(url)
        if len(calls) < 3:
            raise exc
        return 200, {}, b"{}"
    assert Http("x", transport=flaky, sleep=clock.sleep, monotonic=clock.mono).get("https://musicbrainz.org/x") == b"{}"
    assert len(calls) == 3


def test_5xx_and_429_are_still_retried():
    seq = iter([(503, {}, b""), (429, {"Retry-After": "3"}, b""), (200, {}, b"ok")])
    clock = Clock()
    assert Http("x", transport=lambda *a: next(seq), sleep=clock.sleep, monotonic=clock.mono).get("https://musicbrainz.org/x") == b"ok"
    assert 3.0 in clock.slept


def test_connecting_has_its_own_short_timeout_then_reads_take_the_long_one(monkeypatch):
    seen = {}
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    real = socket.create_connection

    def spy(addr, timeout=None, *a, **k):
        seen["connect"] = timeout
        return real(addr, timeout, *a, **k)
    monkeypatch.setattr(socket, "create_connection", spy)
    c = H._HTTPConn("127.0.0.1", srv.getsockname()[1], timeout=30)
    try:
        c.connect()
        assert seen["connect"] == H.CONNECT_S and c.sock.gettimeout() == 30 and c.timeout == 30
    finally:
        c.close()
        srv.close()


def test_only_http_is_fetched_to_a_size_cap_and_redirects_stay_http(monkeypatch):
    """A cover URL comes from a source's answer: never a file, never an ftp redirect, never an endless body."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Srv(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            where = {"/to-ftp": "ftp://files.example/x.jpg", "/to-file": "file:///etc/passwd", "/to-ok": "/ok"}
            if self.path in where:
                self.send_response(302)
                self.send_header("Location", where[self.path])
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = b"j" * (100 if self.path == "/ok" else 5000)
            self.send_response(200)
            if self.path != "/unsized":
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = True
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Srv)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    monkeypatch.setattr(H, "MAX_BYTES", 1000)
    monkeypatch.setattr(H, "capped", lambda r, host, limit=1000, f=H.capped: f(r, host, limit))
    h = Http("test@example.com", sleep=lambda s: None, attempts=1)
    try:
        assert h.get(base + "/ok") == b"j" * 100 and h.get(base + "/to-ok") == b"j" * 100
        for path in ("/big", "/unsized", "/to-ftp", "/to-file"):
            with pytest.raises(SourceError):
                h.get(base + path)
        for url in ("file:///etc/passwd", "ftp://files.example/x.jpg", "data:image/png;base64,AA==", "", None):
            n = h.requests
            with pytest.raises(SourceError):
                h.get(url)
            assert h.requests == n                                           # refused before anything is sent
    finally:
        srv.shutdown()
    big = Http("test@example.com", transport=lambda u, hd, t: (200, {}, b"x" * 1001), sleep=lambda s: None)
    with pytest.raises(SourceError):                                         # an injected transport too
        big.get("https://coverartarchive.org/x.jpg")


def test_offline_http_never_calls_the_transport():
    h = Http("x", transport=lambda *a: pytest.fail("sent a request"))
    h.offline = OFF
    with pytest.raises(SourceError, match="lookups are off"):
        h.get("https://musicbrainz.org/x")


# ---------- the resolver with lookups = [] ----------

def test_the_resolver_asks_nothing_when_lookups_are_off(tmp_path):
    cfg = vc.load_config({"catalog": {"lookups": [], "artwork": []}})["catalog"]
    r = Resolver(cfg, http=Http("x", transport=lambda *a: pytest.fail("sent a request")), covers_dir=tmp_path)
    assert r.offline and r.lookups == [] and r.artwork == [] and r.http.offline
    assert r.resolve({"artist": "Mountain", "title": "Climbing!"})["status"] == "notfound"
    got = r.resolve({"url": "https://musicbrainz.org/release-group/80df0f1b-4ce7-348a-aa1b-0d31ebff111a"})
    assert got["status"] == "error" and got["reason"] == OFF
    assert r.release_with("Mountain", ["Mississippi Queen"]) == (None, False) and r.albums_with("Mountain", ["a", "b"]) is None


def test_the_default_is_still_musicbrainz_and_artwork_can_be_off_alone():
    cfg = vc.load_config({})["catalog"]
    r = Resolver(cfg, http=Http("x"))
    assert not r.offline and r.lookups == ["musicbrainz"] and r.artwork == ["musicbrainz"]
    r = Resolver({**cfg, "artwork": []}, http=Http("x"))
    assert r.lookups == ["musicbrainz"] and r.artwork == []


# ---------- typing a record ----------

def test_track_text_is_one_title_per_line_with_optional_position_and_length():
    assert manual.parse_line("A1. Mississippi Queen 2:32") == {"title": "Mississippi Queen", "length_s": 152, "n": "A1"}
    assert manual.parse_line("3) Side-Long Jam - 1:02:10") == {"title": "Side-Long Jam", "length_s": 3730}
    assert manual.parse_line("1999") == {"title": "1999"} and manual.parse_line("2:00") == {"title": "2:00"}
    assert manual.parse_line("   ") is None
    assert [t["n"] for t in manual.tracks([{"text": "One"}, {"text": "Two"}], '7"')] == ["A", "B"]
    assert [t["n"] for t in manual.tracks([{"text": "One\nTwo"}, {"side": "C", "text": "Three"}])] == ["A1", "A2", "C1"]
    for bad in ([{"side": "A", "text": "x"}, {"side": "A", "text": "y"}], [{"text": "\n\n"}],
                [{"tracks": [{"title": "x", "n": "a-b-c"}]}]):
        with pytest.raises(ValueError):
            manual.tracks(bad)


def test_a_typed_lead_position_is_kept_or_refused_never_dropped():
    """"A. Title" keeps no "A." in the title; "A3) Title" stays A3; a position naming another side is refused with
    a word instead of becoming A1 (or B2 filed under side A)."""
    assert manual.parse_line("A. Mississippi Queen") == {"title": "Mississippi Queen", "n": "A"}
    assert manual.parse_line("B2) For Yasgur's Farm") == {"title": "For Yasgur's Farm", "n": "B2"}
    assert manual.parse_line("A Day in the Life") == {"title": "A Day in the Life"}      # a word, not a position
    t = manual.tracks([{"side": "A", "text": "A1. Mississippi Queen\nA3) Never in My Life"}])
    assert [(x["n"], x["title"]) for x in t] == [("A1", "Mississippi Queen"), ("A3", "Never in My Life")]
    assert [x["n"] for x in manual.tracks([{"text": "A. One"}, {"text": "B. Two"}], '7"')] == ["A", "B"]
    with pytest.raises(ValueError, match="B2 is a position on side B"):
        manual.tracks([{"side": "A", "text": "B2) For Yasgur's Farm"}])


@pytest.fixture
def off(tmp_path, monkeypatch):
    monkeypatch.setenv("NEEDLESTACK_ADMIN_TOKEN", TOKEN)
    r = Rig(tmp_path, lookups=[], artwork=[])
    yield r
    assert r.net.calls == []                                               # not one request to a source
    r.stop()


def test_a_record_typed_by_hand_is_added_as_typed(off):
    code, _, ref = off.call("POST", "/records", CLIMBING, op="addRecord")
    assert code == 201 and ref["record_id"].startswith("local:")
    _, _, a = off.call("GET", f"/records/{ref['record_id']}", token=None, op="getRecord")
    assert a["kind"] == "LP" and a["rpm"] == 33 and a["year"] == "1970"
    assert [(t["n"], t["title"], t.get("len")) for t in a["tracks"]] == [
        ("A1", "Mississippi Queen", 152), ("A2", "Never in My Life", None),
        ("B1", "For Yasgur's Farm", 203), ("B2", "Sittin' on a Rainbow", 143)]
    assert off.call("POST", "/records", CLIMBING, op="addRecord")[0] == 409               # once
    bad = {**CLIMBING, "title": "Other", "sides": [{"side": "A", "text": "x"}, {"side": "A", "text": "y"}]}
    assert off.call("POST", "/records", bad, op="addRecord")[0] == 422


def test_by_name_or_by_link_says_lookups_are_off(off):
    code, _, e = off.call("POST", "/records", {"artist": "Mountain", "title": "Climbing!"}, op="addRecord")
    assert code == 409 and "lookups are off" in e["error"] and "--side" in e["details"][0]
    assert off.call("POST", "/records", {"url": "https://www.discogs.com/release/1"}, op="addRecord")[0] == 409
    assert off.call("POST", "/import/discogs", {"username": "me"}, op="importDiscogs")[0] == 409
    assert off.call("POST", "/import/musicbrainz", {"collection": "0d8b0d51-6d2a-4c93-9b4c-4c5dca0a0a39"}, op="importMusicbrainz")[0] == 409
    assert off.call("POST", "/lookups", {"for": "intake:1", "artist": "Mountain"}, op="lookupRecord")[0] == 409


def test_find_searches_only_your_records(off):
    off.call("POST", "/records", CLIMBING, op="addRecord")
    code, _, page = off.call("GET", "/sources/search?artist=Mountain&title=Climbing", op="searchSources")
    assert code == 200 and [o["source"] for o in page["options"]] == ["catalog"]
    assert any("only your records" in n for n in page["notes"])


def test_covers_and_lengths_offer_only_what_is_here(off):
    rid = off.call("POST", "/records", CLIMBING, op="addRecord")[2]["record_id"]
    assert off.call("GET", f"/records/{rid}/covers", op="listCoverOptions")[2]["options"] == []
    assert off.call("GET", f"/records/{rid}/lengths", op="listLengthOptions")[2]["options"] == []
    assert off.call("PATCH", f"/records/{rid}", {"release": "discogs:1"}, op="updateRecord")[0] == 409


def test_a_sides_tracks_are_replaced_the_rest_stay(off):
    rid = off.call("POST", "/records", CLIMBING, op="addRecord")[2]["record_id"]
    off.svc.store.measure(rid, {"A2": 231})                                # measured from plays: kept
    code, _, a = off.call("PATCH", f"/records/{rid}", {"tracks": [{"side": "B", "text": "Boys in the Band 3:40"}],
                                                       "year": "1971"}, op="updateRecord")
    assert code == 200 and a["year"] == "1971"
    assert [(t["n"], t["title"], t.get("len")) for t in a["tracks"]] == [
        ("A1", "Mississippi Queen", 152), ("A2", "Never in My Life", 231), ("B1", "Boys in the Band", 220)]
    assert off.svc._lengths_now(rid)["A2"] == 1
    code, _, a = off.call("PATCH", f"/records/{rid}", {"tracks": [{"side": "C", "tracks": [{"title": "Bonus"}]}]}, op="updateRecord")
    assert [t["n"] for t in a["tracks"]] == ["A1", "A2", "B1", "C1"]
    assert off.call("PATCH", f"/records/{rid}", {"tracks": [{"text": "no side"}]}, op="updateRecord")[0] == 422
    assert off.call("PATCH", f"/records/{rid}", {"tracks": [{"side": "A", "tracks": [{"title": "x", "n": "bad pos"}]}]},
                    op="updateRecord")[0] == 422


def test_the_status_says_lookups_are_off_and_is_green(off):
    st = component(off.svc).status()
    assert st["active"]["state"] == "green"
    assert {"label": "lookups", "value": "off: nothing is looked up, records are added by hand", "state": "green"} in st["details"]


def test_the_status_lists_the_lookups_when_on(tmp_path):
    r = Rig(tmp_path)
    try:
        assert {"label": "lookups", "value": "musicbrainz", "state": "green"} in component(r.svc).status()["details"]
    finally:
        r.stop()


# ---------- intake: filing as printed, offline ----------

def test_an_lp_is_filed_as_printed_with_typed_tracks_under_its_album_title(off):
    lp = {"artist": "J.J. Cale", "kind": "LP", "title": "Naturally", "ref": "printed", "sides": [],
          "tracks": [{"side": "A", "text": "Call Me the Breeze 2:39\nCall the Doctor"}, {"side": "B", "text": "Magnolia 3:24"}]}
    code, _, out = off.call("POST", "/proposals", lp, op="proposeRecord")
    assert code == 200 and out["status"] == "confirmed" and out["matched"] is False
    r = off.svc.store.get(out["record_id"])
    assert r["title"] == "Naturally" and r["kind"] == "LP" and r["rpm"] == 33
    assert [(t["n"], t["title"]) for t in r["tracks"]] == [("A1", "Call Me the Breeze"), ("A2", "Call the Doctor"), ("B1", "Magnolia")]


def test_an_lp_with_one_side_label_keeps_the_album_title(off):
    lp = {"artist": "Mountain", "kind": "LP", "title": "Climbing!", "sides": [{"side": "A", "title": "Mississippi Queen"}]}
    code, _, out = off.call("POST", "/proposals", lp, op="proposeRecord")
    assert code == 200 and off.svc.store.get(out["record_id"])["title"] == "Climbing!"


def test_offline_an_lp_with_nothing_typed_asks_for_its_tracks_never_for_a_link(off):
    lp = {"artist": "Mountain", "kind": "LP", "title": "Climbing!", "sides": []}
    for body in (lp, {**lp, "ref": "printed"}):
        code, _, e = off.call("POST", "/proposals", body, op="proposeRecord")
        assert code == 409 and "type each side's tracks" in e["error"] and "link" not in e["error"]
    code, _, e = off.call("POST", "/proposals", {**lp, "ref": "https://www.discogs.com/release/1"}, op="proposeRecord")
    assert code == 409 and "lookups are off" in e["error"]


def test_offline_a_single_is_made_from_its_labels(off):
    single = {"artist": "The Delfonics", "kind": '7"', "sides": [{"side": "A", "title": "La-La Means I Love You"},
                                                                 {"side": "B", "title": "Can't Get Over Losing You"}]}
    code, _, out = off.call("POST", "/proposals", single, op="proposeRecord")
    r = off.svc.store.get(out["record_id"])
    assert code == 200 and r["kind"] == '7"' and [t["n"] for t in r["tracks"]] == ["A", "B"]


# ---------- Review: a local record gets each side as it is played ----------

def _play(rig, pid, seq, starts, secs):
    evs = [("play.started", {"play_id": pid})]
    evs += [("track.started", {"play_id": pid, "index": i, "offset_s": off}) for i, off in enumerate(starts)]
    evs.append(("play.ended", {"play_id": pid, "duration_s": secs, "quality": "clean"}))
    for k, (ty, data) in enumerate(evs):
        body = {"v": 1, "seq": seq + k, "ts": "2026-12-23T23:00:00Z", "type": ty, "source": "test", "data": data}
        rig.svc.store.feed_put(body)


def test_answering_side_b_with_a_local_record_adds_side_b_from_the_play(off):
    _play(off, 1, 10, [0, 200], 400)
    q1 = off.svc.store.question_add("what_record", "What was it?", 1)
    code, _, out = off.call("POST", f"/review/{q1['id']}/answer",
                            {"answer": "record", "record": {"artist": "Nobody Famous", "title": "Basement Tapes", "side": "A"}},
                            op="answerReview")
    rid = out["record"]["record_id"]
    assert code == 200 and rid.startswith("local:")
    _play(off, 2, 20, [0, 150, 300], 420)
    q2 = off.svc.store.question_add("what_record", "What was it?", 2)
    code, _, out = off.call("POST", f"/review/{q2['id']}/answer", {"answer": "record", "record": {"record_id": rid, "side": "B"}},
                            op="answerReview")
    assert code == 200
    tracks = off.svc.store.get(rid)["tracks"]
    assert [(t["n"], t["len"]) for t in tracks] == [("A1", 200), ("A2", 200), ("B1", 150), ("B2", 150), ("B3", 120)]
    _play(off, 3, 30, [0], 380)                                            # side B again: nothing changes
    q3 = off.svc.store.question_add("what_record", "What was it?", 3)
    off.call("POST", f"/review/{q3['id']}/answer", {"answer": "record", "record": {"record_id": rid, "side": "B"}}, op="answerReview")
    assert off.svc.store.get(rid)["tracks"] == tracks


# ---------- the command line ----------

def test_needlestack_add_by_hand_and_from_a_file(off, tmp_path):
    code, text = off.cli("add", "Mountain", "Climbing!", "--year", "1970", "--side", "A", "Mississippi Queen 2:32",
                         "Never in My Life", "--side", "B", "For Yasgur's Farm 3:23")
    assert code == 0 and "added Mountain - Climbing!" in text
    rid = text.rsplit("[", 1)[1].rstrip("]\n")
    r = off.svc.store.get(rid)
    assert r["year"] == "1970" and [(t["n"], t["len"]) for t in r["tracks"]] == [("A1", 152), ("A2", None), ("B1", 203)]
    f = tmp_path / "single.toml"
    f.write_text('artist = "The Delfonics"\ntitle = "La-La Means I Love You"\nkind = \'7"\'\n'
                 '[sides]\nA = "La-La Means I Love You 3:20"\nB = """\nCan\'t Get Over Losing You\n"""\n')
    code, text = off.cli("add", "--from", str(f))
    rid = text.rsplit("[", 1)[1].rstrip("]\n")
    assert code == 0 and [t["n"] for t in off.svc.store.get(rid)["tracks"]] == ["A", "B"]
    j = tmp_path / "lp.json"
    j.write_text(json.dumps({**CLIMBING, "title": "Nantucket Sleighride"}))
    assert off.cli("add", "--from", str(j))[0] == 0
    assert off.cli("add", "Mountain", "--side", "A", "x")[0] == 2                 # by hand is ARTIST TITLE
    code, text = off.cli("edit", rid, "--side", "B", "Can't Get Over Losing You 2:58")
    assert code == 0 and off.svc.store.get(rid)["tracks"][1]["len"] == 178
    assert off.cli("add", "Mountain", "Climbing!")[0] == 1                        # by name: lookups are off


def _at_once(off, second):
    """Run `second` in another thread while the first add is between allocating its id and storing it."""
    import threading
    real, other = off.svc.store.add, {}

    def add(rec, *a, **kw):
        if not other:
            other["t"] = threading.Thread(target=lambda: other.update(r=second()))
            other["t"].start()
            other["t"].join(0.5)                          # the old code ran it to the end right here
        return real(rec, *a, **kw)
    off.svc.store.add = add
    return other


def test_two_records_typed_at_once_get_their_own_ids(off):
    other = _at_once(off, lambda: off.svc.addRecord({**CLIMBING, "title": "Nantucket Sleighride"}))
    code, a = off.svc.addRecord(CLIMBING)
    other["t"].join(5)
    code2, b = other["r"]
    assert (code, code2) == (201, 201) and a["record_id"] != b["record_id"]
    assert len({r["id"] for r in off.svc.store.list()}) == 2


def test_the_same_record_typed_twice_at_once_is_added_once(off):
    other = _at_once(off, lambda: off.svc.addRecord(CLIMBING))
    code, _ = off.svc.addRecord(CLIMBING)
    other["t"].join(5)
    assert sorted([code, other["r"][0]]) == [201, 409] and len(off.svc.store.list()) == 1


def test_local_ids_are_reserved_as_they_are_handed_out(off):
    st = off.svc.store
    a, b = st.next_local_id(), st.next_local_id()
    assert a != b                                         # neither added yet: still two ids


def test_a_record_that_exists_already_is_a_409_not_a_500(off, monkeypatch):
    from needlestack.catalog.store import Exists

    def clash(body, **_):
        raise Exists("local:1")
    monkeypatch.setattr(off.svc, "addRecord", clash)
    code, _, out = off.call("POST", "/records", CLIMBING, op="addRecord")
    assert code == 409 and "local:1" in out["error"]
