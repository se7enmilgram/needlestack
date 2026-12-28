"""web-api requests, party, on deck, presence and the relay (decision 76)."""
import io
import json
import threading
import urllib.error
import urllib.request

import pytest

import needlestack.contracts as vc
from needlestack.webapi import listeners as L
from needlestack.webapi.server import WebApi, serve

TOKEN = "test-token"
JD = "rg:0d78f9b4-0000-4000-8000-000000000001"
GY = "rg:80df0f1b-4ce7-348a-aa1b-0d31ebff111a"
CAT = [{"id": JD, "artist": "Joy Division", "title": "Unknown Pleasures", "cover": "covers/jd.jpg"},
       {"id": GY, "artist": "Elton John", "title": "Goodbye Yellow Brick Road"},
       {"id": "local:9", "artist": "A Guest", "title": "Their Record", "visitor": True}]
BY = {o["id"]: o for o in vc.operations()}


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def rig(tmp_path):
    clock, told = Clock(), []
    cfg = vc.load_config({"web_api": {"db": str(tmp_path / "e.sqlite3"), "requests": True, "presence": True},
                          "exposure": {"cors_origins": ["https://example.github.io"]}})
    api = WebApi(cfg, token=TOKEN, clock=clock, catalog=lambda: CAT, announce=told.append, log=lambda *a: None)
    api.told = told
    return api, clock


def music(api, rid=None):
    api.publish({"v": 1, "type": "play.started", "source": "identifier", "data": {"play_id": 1}})
    if rid:
        api.publish({"v": 1, "type": "track.identified", "source": "identifier",
                     "data": {"play_id": 1, "index": 0, "track": {"title": "Disorder", "record_id": rid}, "method": "local", "evidence": ["local"]}})


def test_requests_open_with_music_and_close_when_it_stops(rig):
    api, clock = rig
    p = api.party
    assert p.add("203.0.113.5", "listener-1", {"record_id": JD})[0] == 403          # nothing playing
    music(api)
    now = api.snapshot()
    assert now["party"] and now["requests_mode"] == "auto" and now["party_ends"]
    code, r = p.add("203.0.113.5", "listener-1", {"record_id": JD})
    assert code == 201 and r["votes"] == 1 and api.snapshot()["requests"][0]["id"] == JD
    assert p.add("203.0.113.5", "listener-1", {"artist": "x", "title": "free text"})[0] == 422   # catalog picks only
    assert p.add("203.0.113.5", "listener-1", {"record_id": "local:9"})[0] == 422             # a guest's record
    assert p.add("203.0.113.5", "listener-1", {"record_id": "local:nope"})[0] == 422
    clock.t += 31 * 60
    p.tick()
    now = api.snapshot()
    assert not now["party"] and now["requests"] == []
    assert not vc.errors("now", now)


def test_one_vote_per_listener_and_per_network_without_a_token(rig):
    api, _ = rig
    music(api)
    p = api.party
    p.add("203.0.113.5", "listener-1", {"record_id": JD})
    assert p.vote("203.0.113.5", "listener-1", JD) == (200, {"id": JD, "votes": 1})        # already counted
    assert p.vote("203.0.113.6", "listener-2", JD) == (200, {"id": JD, "votes": 2})
    assert p.add("198.51.100.1", "listener-3", {"record_id": JD}) == (201, {**api.snapshot()["requests"][0]})  # a request = a vote
    assert api.snapshot()["requests"][0]["votes"] == 3
    assert p.vote("192.0.2.1", None, JD)[1]["votes"] == 4                                  # no token: the network votes once
    assert p.vote("192.0.2.1", None, JD)[1]["votes"] == 4
    assert p.vote("192.0.2.1", "x", "rg:none")[0] == 404


def test_a_recognised_record_fills_its_request_except_in_prep(rig):
    api, _ = rig
    music(api)
    p = api.party
    p.add("203.0.113.5", "listener-1", {"record_id": JD})
    p.set({"prep": True})
    assert api.snapshot()["prep"] is True
    music(api, JD)
    assert api.snapshot()["requests"][0]["id"] == JD                                        # prep: stays open
    p.set({"prep": False})
    music(api, JD)
    assert api.snapshot()["requests"] == []
    closed = [e for e in api.all_events() if e["type"] == "request.closed"]
    assert closed[-1]["data"] == {"id": JD, "reason": "played"}


def test_on_deck_announces_and_lapses_back_into_the_queue(rig):
    api, clock = rig
    music(api)
    p = api.party
    p.add("203.0.113.5", "listener-1", {"record_id": JD})
    p.vote("203.0.113.6", "listener-2", JD)
    assert p.fill(JD, "archive")[0] == 409                                                  # archive playback on hold
    assert p.fill(JD, "turntable") == (200, {"id": JD, "reason": "played"})
    now = api.snapshot()
    assert now["requests"] == [] and now["on_deck"]["id"] == JD and not vc.errors("now", now)
    import time
    for _ in range(50):
        if api.told:
            break
        time.sleep(0.02)
    assert api.told == [JD]
    assert p.add("203.0.113.9", "listener-9", {"record_id": JD})[0] == 403                 # going on next
    clock.t += 10 * 60
    music(api)                                                                               # still a party
    clock.t += 36 * 60
    music(api)
    p.tick()                                                                                 # 46 min on deck: lapsed
    now = api.snapshot()
    assert now["on_deck"] is None and now["requests"][0]["id"] == JD and now["requests"][0]["votes"] == 2


def test_on_deck_played_closes_it(rig):
    api, _ = rig
    music(api)
    p = api.party
    p.add("203.0.113.5", "listener-1", {"record_id": GY})
    p.fill(GY, "turntable")
    music(api, GY)
    now = api.snapshot()
    assert now["on_deck"] is None and now["requests"] == []
    assert [e["data"]["reason"] for e in api.all_events() if e["type"] == "request.closed"] == ["played"]


def test_modes_open_closed_auto_and_drop_and_host(rig):
    api, _ = rig
    p = api.party
    code, d = p.set({"mode": "open"})
    assert code == 200 and d["active"] and d["manual"] and d["ends"] is None
    assert p.host({"record_id": GY})[0] == 201
    assert p.host({"record_id": GY})[0] == 200                                              # the host's vote
    assert p.drop(GY) == (200, {"id": GY, "reason": "dropped"}) and p.drop(GY)[0] == 404
    p.set({"mode": "closed"})
    music(api)
    assert not api.snapshot()["party"] and p.add("203.0.113.5", "l-12345678", {"record_id": JD})[0] == 403
    p.set({"mode": "auto"})
    music(api)
    assert api.snapshot()["party"]


def test_restart_keeps_the_party_votes_and_deck(rig, tmp_path):
    api, clock = rig
    music(api)
    api.party.add("203.0.113.5", "listener-1", {"record_id": JD})
    api.party.add("203.0.113.5", "listener-1", {"record_id": GY})
    api.party.fill(GY, "turntable")
    again = WebApi(api.cfg, token=TOKEN, clock=clock, catalog=lambda: CAT, log=lambda *a: None)
    assert again.party.active() and again.party.deck["id"] == GY
    assert again.party.vote("203.0.113.5", "listener-1", JD)[1]["votes"] == 1              # still counted once


def test_rate_limits_new_requests_per_network(rig):
    api, _ = rig
    music(api)
    extra = [{"id": f"local:{i}", "artist": "A", "title": f"T{i}"} for i in range(10)]
    api.party.catalog = lambda: CAT + extra
    codes = [api.party.add("203.0.113.5", f"listener-{i:02d}", {"record_id": f"local:{i}"})[0] for i in range(8)]
    assert codes[:6] == [201] * 6 and codes[6] == 429


# ---------- listeners ----------

class FakeUp(io.BytesIO):
    headers = {"Content-Type": "audio/mpeg", "icy-name": "turntable", "Server": "Icecast"}

    def read1(self, n):
        return self.read(n)


def test_presence_and_relay_count_each_listener_once(rig):
    api, _ = rig
    lis = api.listeners
    lis.geo = {"93.184.216.34": {"country": {"iso_code": "US", "names": {"en": "United States"}},
                               "subdivisions": [{"names": {"en": "New Mexico"}}]}}
    assert lis.beat("93.184.216.34", {"sid": "abcd1234-0001", "ev": "start", "t": "hls"}) == 204
    assert lis.beat("fd00::7", {"sid": "abcd1234-0002", "ev": "hb", "t": "mp3"}) == 204
    now = api.snapshot()
    assert now["listeners"] == 2 and now["where"] == [{"place": "New Mexico", "n": 1}, {"place": "home", "n": 1}]
    with lis.lock:
        lis.streams[1] = ("abcd1234-0002", "home")                                         # that mp3 player's relayed stream
    assert lis.recount() == 2
    lis.beat("93.184.216.34", {"sid": "abcd1234-0001", "ev": "stop", "t": "hls"})
    assert api.snapshot()["listeners"] == 1
    ev = [e for e in api.all_events() if e["type"] == "listeners.changed"]
    assert all(not vc.errors("event", e) for e in ev) and "93.184.216.34" not in json.dumps(ev)


def test_icecast_direct_listeners_less_our_relays(rig):
    api, _ = rig
    lis = api.listeners
    lis.opener = lambda url, timeout: io.BytesIO(json.dumps({"icestats": {"source": {
        "listenurl": "http://icecast:8000/live.mp3", "listeners": 3}}}).encode())
    with lis.lock:
        lis.streams[1] = ("k", "Ohio")
    assert lis.poll_icecast() == 2 and lis.recount() == 3


def test_relay_answers_a_probe_and_streams(rig):
    api, _ = rig
    api.listeners.opener = lambda req, timeout: FakeUp(b"ID3" + b"x" * 5000)
    srv = serve(api, "127.0.0.1:0")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        with urllib.request.urlopen(urllib.request.Request(base + "/live.mp3", headers={"Range": "bytes=0-1"}), timeout=5) as r:
            assert r.status == 206 and r.read() == b"ID"
        with urllib.request.urlopen(base + "/live.mp3?sid=abcd1234-0009", timeout=5) as r:
            assert r.headers["icy-name"] == "turntable" and "Icecast" not in (r.headers.get("Server") or "")
            assert len(r.read()) == 5003
    finally:
        srv.shutdown()


def test_http_access_and_contract(rig):
    api, _ = rig
    srv = serve(api, "127.0.0.1:0")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(method, path, body=None, token=None, listener=None):
        h = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {}),
             **({"X-Listener": listener} if listener else {})}
        req = urllib.request.Request(base + path, method=method, headers=h, data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                raw = r.read()
                return r.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raw = e.read()
            return e.code, json.loads(raw) if raw else None
    try:
        assert call("POST", "/party", {"mode": "open"})[0] == 401
        code, d = call("POST", "/party", {"mode": "open"}, TOKEN)
        assert code == 200 and not vc.errors(BY["setParty"]["response"], d)
        code, r = call("POST", "/requests", {"record_id": JD, "artist": "Joy Division", "title": "Unknown Pleasures"}, listener="listener-1")
        assert code == 201 and not vc.errors(BY["addRequest"]["response"], r)
        assert call("POST", "/requests", {"record_id": JD, "title": "x", "voter": "x"})[0] == 422
        code, v = call("POST", f"/requests/{JD}/vote", listener="listener-2")
        assert code == 200 and v == {"id": JD, "votes": 2}
        assert call("POST", f"/requests/{JD}/fill", {"how": "turntable"})[0] == 401
        code, f = call("POST", f"/requests/{JD}/fill", {"how": "turntable"}, TOKEN)
        assert code == 200 and not vc.errors(BY["fillRequest"]["response"], f)
        assert call("DELETE", f"/requests/{JD}", token=TOKEN)[0] == 200
        assert call("POST", "/party/requests", {"record_id": GY}, TOKEN)[0] == 201
        assert call("POST", "/presence", {"sid": "abcd1234-0001", "ev": "start", "t": "hls"}) == (204, None)
        assert call("POST", "/presence", {"sid": "x", "ev": "start", "t": "hls"})[0] == 422
        assert call("GET", "/")[0] == 501
        now = call("GET", "/now")[1]
        assert not vc.errors("now", now) and now["listeners"] == 1 and now["requests"][0]["id"] == GY
    finally:
        srv.shutdown()


def test_home_and_places():
    assert L.home("127.0.0.1") and L.home("fd7a:115c:a1e0::5") and L.home("fd00::5") and not L.home("93.184.216.34")
