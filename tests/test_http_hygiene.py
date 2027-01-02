"""HTTP hygiene on every component (httpio) and the public component's abuse limits: regression tests for the
security audit's reproductions (body desync, forwarded-address spoofing, presence inflation, slowloris, stream
slots, exposure.public_operations)."""
import io
import ipaddress
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest

import needlestack.contracts as vc
from needlestack import httpio
from needlestack.public import listeners as L
from needlestack.public.server import Public, serve as serve_public
from needlestack.public.visits import Visits
from needlestack.stream.fanout import Full, Hub
from needlestack.webapi import party as P
from needlestack.webapi.server import WebApi, serve as serve_web
from test_public import CAT, JD, Host, StubCatalog, call, play, wait

ADMIN, PUBLIC = "admin-token-0000000000", "public-token-000000000"


@pytest.fixture
def rig(tmp_path):
    """-> make(**public, exposure=None) -> (web, pub, public base, public port, web port); all torn down after."""
    servers = []

    def make(exposure=None, **public):
        stub = StubCatalog()
        servers.append(stub.srv)
        web = WebApi(vc.load_config({"web_api": {"db": str(tmp_path / "e.sqlite3"), "requests": True}}), token=ADMIN,
                     public_token=PUBLIC, catalog=lambda: CAT, log=lambda *a: None)
        ws = serve_web(web, "127.0.0.1:0")
        servers.append(ws)
        threading.Thread(target=ws.serve_forever, daemon=True).start()
        cfg = {"urls": {"web_api": f"http://127.0.0.1:{ws.server_address[1]}", "catalog": stub.base},
               "public": {"site_dir": "", "data": str(tmp_path / "pub"), "presence": True, "visits": True,
                          "trusted_proxies": ["127.0.0.1/32"], **public}}
        if exposure is not None:
            cfg["exposure"] = {"public_operations": exposure}
        pub = Public(vc.load_config(cfg), public_token=PUBLIC, log=lambda *a: None)
        pub.recent_delay = 0.0
        threading.Thread(target=pub.follow, daemon=True).start()
        ps = serve_public(pub, "127.0.0.1:0")
        servers.append(ps)
        threading.Thread(target=ps.serve_forever, daemon=True).start()
        assert wait(lambda: pub.now is not None)
        port = ps.server_address[1]
        return web, pub, f"http://127.0.0.1:{port}", port, ws.server_address[1]
    yield make
    for s in servers:
        s.shutdown()
        s.server_close()


def raw(port, data, wait_s=2.0):
    """Send raw bytes on one connection; -> everything that came back until it closed (or wait_s of quiet)."""
    s = socket.create_connection(("127.0.0.1", port))
    s.settimeout(wait_s)
    s.sendall(data)
    out = b""
    try:
        while True:
            d = s.recv(65536)
            if not d:
                break
            out += d
    except (socket.timeout, ConnectionResetError):
        pass
    s.close()
    return out


def statuses(data):
    return [int(x) for x in re.findall(rb"HTTP/1\.[01] (\d{3}) ", data)]


# ---------- 1. bodies: never a desync ----------

def test_a_negative_content_length_is_refused_and_closes(rig):
    """exp2: Content-Length -1 read the socket to EOF, past MAX_BODY."""
    *_, port, _ = rig()
    out = raw(port, b"POST /api/presence HTTP/1.1\r\nHost: a\r\nContent-Type: application/json\r\n"
                    b"Content-Length: -1\r\n\r\n" + b'{"sid":"abcdefgh1","ev":"start","t":"hls"}' + b" " * 100000)
    assert statuses(out) == [400] and b"Connection: close" in out


def test_a_body_that_isnt_json_answers_once(rig):
    """exp4: a vote with a bad body answered 400 and then forwarded the vote anyway (two answers, one request)."""
    *_, port, _ = rig()
    out = raw(port, b"POST /api/requests/x/vote HTTP/1.1\r\nHost: a\r\nContent-Length: 5\r\n\r\nnotjs"
                    b"GET /api/now HTTP/1.1\r\nHost: a\r\nConnection: close\r\n\r\n")
    assert statuses(out) == [400, 200]                # the body was read: the next request is a real one


def test_a_refused_body_is_never_read_as_the_next_request(rig):
    """exp5: a 413 left the body on the connection, so a request smuggled inside it was answered."""
    *_, port, wport = rig()
    inner = b"GET /recent.rss HTTP/1.1\r\nHost: a\r\n\r\n"
    body = inner + b"x" * (17000 - len(inner))
    out = raw(port, b"POST /api/visit HTTP/1.1\r\nHost: a\r\nContent-Type: application/json\r\n"
                    b"Content-Length: %d\r\n\r\n" % len(body) + body)
    assert statuses(out) == [413] and b"Connection: close" in out
    inner = b"GET /now HTTP/1.1\r\nHost: a\r\n\r\n"
    for path, n in ((b"/requests", 70000), (b"/events", 100)):     # too large; no token (answered before reading)
        body = inner + b"x" * (n - len(inner))
        out = raw(wport, b"POST " + path + b" HTTP/1.1\r\nHost: a\r\nContent-Type: application/json\r\n"
                         b"Content-Length: %d\r\n\r\n" % len(body) + body)
        assert len(statuses(out)) == 1 and statuses(out)[0] in (401, 413) and b"Connection: close" in out


def test_a_chunked_body_is_refused(rig):
    *_, port, _ = rig()
    out = raw(port, b"POST /api/presence HTTP/1.1\r\nHost: a\r\nTransfer-Encoding: chunked\r\n\r\n"
                    b"5\r\nhello\r\n0\r\n\r\nGET /api/now HTTP/1.1\r\nHost: a\r\n\r\n")
    assert statuses(out) == [411]


def test_read_body_rules():
    class H:
        def __init__(self, headers, body=b""):
            self.headers, self.rfile, self.close_connection, self._unread = headers, io.BytesIO(body), False, True
    assert httpio.read_body(H({"Content-Length": "5"}, b"hello"), 10) == (b"hello", None)
    assert httpio.read_body(H({}), 10) == (b"", None)
    for bad in ("-1", "+5", "1_0", "5 5", "0x10", "abc"):
        assert httpio.read_body(H({"Content-Length": bad}, b"x" * 20), 100)[1][0] == 400, bad
    assert httpio.read_body(H({"Content-Length": "11"}, b"x" * 11), 10)[1][0] == 413
    h = H({"Content-Length": "9"}, b"short")
    assert httpio.read_body(h, 10)[1][0] == 400 and h.close_connection
    assert httpio.json_body(H({"Content-Length": "2"}, b"{]"), 10)[1] == (400, "body is not JSON")


# ---------- 2. the client's address ----------

def test_forwarded_for_is_read_from_the_right():
    proxies = [ipaddress.ip_network("127.0.0.1/32"), ipaddress.ip_network("203.0.113.0/24")]
    ip = httpio.client_ip
    assert ip("198.51.100.5", "192.0.2.1", proxies) == "198.51.100.5"                    # not a trusted peer
    assert ip("127.0.0.1", "192.0.2.1, 198.51.100.7", proxies) == "198.51.100.7"         # the left is the client's
    assert ip("127.0.0.1", "192.0.2.1, 198.51.100.7, 203.0.113.4", proxies) == "198.51.100.7"   # past our hops
    assert ip("127.0.0.1", "nonsense, 203.0.113.4", proxies) == "203.0.113.4"
    assert ip("127.0.0.1", None, proxies) == "127.0.0.1"
    assert ip("198.51.100.5", "192.0.2.1, 198.51.100.9", proxies, trust_peer=True) == "198.51.100.9"
    assert httpio.net_key("2001:db8:1:2:aaaa::1") == httpio.net_key("2001:db8:1:2::ffff") == "2001:db8:1:2::/64"
    assert httpio.net_key("::ffff:198.51.100.5") == "198.51.100.5" and httpio.net_key("198.51.100.5") == "198.51.100.5"


def test_votes_cant_be_stuffed_by_varying_the_forwarded_address(rig):
    """exp1: the leftmost X-Forwarded-For (client-written) keyed the votes."""
    web, _, base, *_ = rig()
    play(web)
    assert wait(lambda: web.snapshot()["party"])
    hop = "203.0.113.9"
    assert call(base, "POST", "/api/requests", {"record_id": JD, "artist": "Joy Division", "title": "Unknown Pleasures"},
                {"X-Forwarded-For": f"198.51.100.1, {hop}"})[0] == 201
    for i in range(30):
        call(base, "POST", f"/api/requests/{JD}/vote", None, {"X-Forwarded-For": f"198.51.100.{i + 2}, {hop}"})
    assert web.party.items[JD]["votes"] == 1


def test_rate_limits_count_an_ipv6_64_and_forget_the_quietest(monkeypatch, tmp_path):
    web = WebApi(vc.load_config({"web_api": {"db": str(tmp_path / "e.sqlite3"), "requests": True}}), log=lambda *a: None)
    p = web.party
    n = P.RATE_ANY[0]
    assert all(p._rate(f"2001:db8:0:7::{i:x}", None, P.RATE_ANY) for i in range(n))
    assert not p._rate("2001:db8:0:7:ffff::1", None, P.RATE_ANY) and p._rate("2001:db8:0:8::1", None, P.RATE_ANY)
    monkeypatch.setattr(P, "MAX_NETS", 10)
    for i in range(50):
        p._rate(f"198.51.100.{i}", None, P.RATE_ANY)
    assert len(p._hits) == 10 and "198.51.100.49" in p._hits


def test_visits_count_an_ipv6_64():
    lines = []
    v = Visits(vc.load_config({"public": {"visits": True}}), log=lines.append, clock=lambda: 1000.0)
    for i in range(30):
        v.visit(f"2001:db8:0:9::{i:x}", "ua", {"v": "x", "p": "/", "r": ""})
    assert len(lines) == 20


# ---------- 3. presence ----------

def test_one_network_cant_invent_listeners(rig):
    _, pub, base, *_ = rig()
    for i in range(60):
        call(base, "POST", "/api/presence", {"sid": f"fake-sid-{i:05d}", "ev": "start", "t": "hls"},
             {"X-Forwarded-For": f"2001:db8:0:5::{i:x}"})
    assert len(pub.listeners.beats) == L.SIDS_PER_NET


def test_presence_beats_are_capped(monkeypatch):
    monkeypatch.setattr(L, "MAX_BEATS", 5)
    lis = L.Listeners(Host(), geo={}, asn={}, icecast_password="", changed_every_s=0)
    for i in range(20):
        assert lis.beat(f"198.51.100.{i}", {"sid": f"abcd1234-{i:04d}", "ev": "start", "t": "hls"}) == 204
    assert len(lis.beats) == 5
    assert lis.beat("198.51.100.1", {"sid": "abcd1234-0001", "ev": "hb", "t": "hls"}) == 204   # a known sid goes on


def test_listener_changes_are_debounced_and_the_last_count_goes_out():
    h = Host()
    lis = L.Listeners(h, geo={}, asn={}, icecast_password="", changed_every_s=0.3)
    for i in range(50):
        lis.beat(f"198.51.100.{i}", {"sid": f"abcd1234-{i:04d}", "ev": "start", "t": "hls"})
    assert len(h.events) == 1
    assert wait(lambda: h.snapshot()["listeners"] == 50, 2)
    assert len(h.events) == 2


def test_a_burst_of_beacons_is_not_a_burst_of_events(rig):
    """exp1: 300 beacons appended 300 listeners.changed to web-api's log."""
    web, _, base, *_ = rig()
    seq0 = web.now["seq"]
    for i in range(100):
        call(base, "POST", "/api/presence", {"sid": f"fake-sid-{i:05d}", "ev": "start", "t": "hls"},
             {"X-Forwarded-For": f"198.51.{i // 250}.{i % 250 + 1}"})
    time.sleep(0.3)
    assert web.now["seq"] - seq0 <= 2


# ---------- 4. slowloris; streams keep going ----------

def test_a_request_that_never_arrives_is_dropped(rig, monkeypatch):
    monkeypatch.setattr(httpio.Handler, "timeout", 0.5)
    *_, port, _ = rig()
    s = socket.create_connection(("127.0.0.1", port))
    s.settimeout(3)
    s.sendall(b"GET / HTTP/1.1\r\n")
    t = time.time()
    try:
        assert s.recv(100) == b""
    except ConnectionResetError:
        pass
    assert time.time() - t < 2.5
    s.close()


class Endless:
    headers = {"Content-Type": "audio/mpeg"}

    def __init__(self):
        self.open = True

    def read1(self, n):
        return b"\xff" * 16384 if self.open else b""

    read = read1

    def close(self):
        self.open = False

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def test_a_stream_outlasts_the_request_timeout(rig, monkeypatch):
    """A listener that stops reading for longer than the request timeout still has its stream."""
    monkeypatch.setattr(httpio.Handler, "timeout", 0.3)
    _, pub, _, port, _ = rig()
    pub.listeners.opener = lambda req, timeout: Endless()
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    s.connect(("127.0.0.1", port))
    s.settimeout(3)
    s.sendall(b"GET /live.mp3 HTTP/1.1\r\nHost: a\r\n\r\n")
    assert s.recv(4096).startswith(b"HTTP/1.1 200")
    time.sleep(1.2)                                          # the writer is blocked on us all this time
    got = 0
    while got < 4 << 20:
        d = s.recv(65536)
        assert d, f"the stream ended after {got} bytes"
        got += len(d)
    s.close()


def test_streaming_loosens_the_timeout():
    class C:
        def settimeout(self, t):
            self.t = t

    class H:
        connection, close_connection = C(), False
    httpio.streaming(H)
    assert H.connection.t == httpio.STREAM_S and H.close_connection


def test_live_followers_are_bounded(rig, monkeypatch):
    import needlestack.public.server as PS
    monkeypatch.setattr(PS, "MAX_LIVE", 1)
    _, pub, base, *_ = rig()
    with urllib.request.urlopen(base + "/api/events", timeout=5) as r:
        assert r.status == 200
        assert call(base, "GET", "/api/events")[0] == 503


# ---------- 5. stream slots ----------

def test_probes_count_against_max_streams_and_are_cached(rig):
    _, pub, base, port, _ = rig(max_streams=1)
    opened = []

    def opener(req, timeout):
        opened.append(req)
        return Endless()
    pub.listeners.opener = opener
    s = socket.create_connection(("127.0.0.1", port))
    s.settimeout(3)
    s.sendall(b"GET /live.mp3 HTTP/1.1\r\nHost: a\r\n\r\n")
    assert s.recv(100).startswith(b"HTTP/1.1 200")
    probe = lambda: call(base, "GET", "/live.mp3", headers={"Range": "bytes=0-1"})[0]     # noqa: E731
    assert probe() == 503                                    # the one slot is the stream's
    s.close()
    assert wait(lambda: not pub.listeners.slots)
    assert probe() == 206 and probe() == 206 and len(opened) == 2      # the second probe: from the cache


def test_one_network_cant_take_every_stream(rig, monkeypatch):
    monkeypatch.setattr(L, "STREAMS_PER_NET", 1)
    _, pub, base, port, _ = rig(max_streams=5)
    pub.listeners.opener = lambda req, timeout: Endless()
    socks = []
    for xff in ("198.51.100.1", "198.51.100.1", "198.51.100.2"):
        s = socket.create_connection(("127.0.0.1", port))
        s.settimeout(3)
        s.sendall(b"GET /live.mp3 HTTP/1.1\r\nHost: a\r\nX-Forwarded-For: %s\r\n\r\n" % xff.encode())
        socks.append(s)
        time.sleep(0.2)
    heads = [s.recv(20) for s in socks]
    assert [h[9:12] for h in heads] == [b"200", b"503", b"200"]
    for s in socks:
        s.close()


def test_the_stream_keeps_slots_for_its_own_readers():
    h = Hub(max_readers=8)                                   # 2 kept back
    for _ in range(6):
        h.add("needlestack-public")
    with pytest.raises(Full):
        h.add("needlestack-public")
    with pytest.raises(Full):
        h.add("VLC/3.0")
    h.add("needlestack-hls/1")
    h.add("", local=True)
    with pytest.raises(Full):
        h.add("needlestack-relay/1")


# ---------- 6. exposure.public_operations ----------

def test_only_the_listed_public_operations_answer(rig):
    """exp3: public_operations was validated, never enforced."""
    _, _, base, *_ = rig(exposure=["getSite"])
    assert call(base, "POST", "/api/presence", {"sid": "abcdefgh12", "ev": "start", "t": "hls"})[0] == 404
    assert call(base, "GET", "/api/now")[0] == 404 and call(base, "GET", "/recent.rss")[0] == 404
    assert call(base, "GET", "/hls/live.m3u8")[0] == 404
    assert call(base, "POST", f"/api/requests/{JD}/vote")[0] == 404
    assert call(base, "GET", "/")[0] == 404 and json.loads(call(base, "GET", "/")[2])["error"] == \
        "the page is published elsewhere"                   # getSite is listed: it answers (no site here)


def test_every_public_operation_is_mapped():
    """Each public operation has a path the handler checks against public_operations."""
    import needlestack.public.server as PS
    ids = {o["id"] for o in vc.operations() if o["component"] == "public"}
    assert ids == set(PS.GETS.values()) | set(PS.POSTS.values()) | {"getHls", "postPublicVote", "getSite"}
    assert set(vc.load_config()["exposure"]["public_operations"]) == ids


def test_a_non_ascii_authorization_header_is_refused_not_a_crash():
    assert httpio.bearer_ok("Bearer tok", "tok")
    assert not httpio.bearer_ok("Bearer tök", "tok")             # compare_digest on str raises TypeError here
    assert not httpio.bearer_ok("Bearer \udcff", "tok")
    assert not httpio.bearer_ok(None, "tok") and not httpio.bearer_ok("Bearer ", "")


# ---------- HEAD on a stream: headers, never a body ----------

def head_only(port, path, wait_s=0.5):
    """HEAD then a short quiet wait: -> (status line, headers, any body bytes that came after the headers)."""
    got = raw(port, f"HEAD {path} HTTP/1.1\r\nHost: a\r\nAccept: text/event-stream\r\n\r\n".encode(), wait_s)
    head, _, rest = got.partition(b"\r\n\r\n")
    return head.split(b"\r\n")[0], head.decode("latin-1"), rest


def test_head_on_every_stream_sends_headers_only(rig, monkeypatch):
    from needlestack.archive import capture, encoder as E
    from needlestack.stream import server as S
    web, pub, _, port, wport = rig()
    opened = []
    pub.listeners.opener = lambda req, timeout: opened.append(req) or Endless()
    for path, ctype in (("/live.mp3", "audio/mpeg"), ("/api/events", "text/event-stream")):
        line, head, rest = head_only(port, path)
        assert line.endswith(b"200 OK") and ctype in head and rest == b"", path
    assert opened == [] and not pub._clients                  # no upstream opened, no follower taken
    following = len(web._clients)                             # public itself follows web-api
    line, head, rest = head_only(wport, "/events")
    assert line.endswith(b"200 OK") and "text/event-stream" in head and rest == b"" and len(web._clients) == following
    svc = S.Stream(vc.load_config({"stream": {"upstream": "http://up/x.mp3"}}), opener=lambda *a, **k: Endless(),
                   log=lambda m: None)
    ss = S.serve(svc, "127.0.0.1:0")
    enc = E.Encoder("turntable", log=lambda m: None)
    tap = capture.Tap("turntable")
    tap.encoder = enc
    cs = capture.serve(tap, "127.0.0.1:0")
    for srv in (ss, cs):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        svc.hub.publish(b"x" * 1000)
        for p, path in ((ss.server_address[1], "/stream.mp3"), (cs.server_address[1], "/encoded.mp3")):
            line, head, rest = head_only(p, path)
            assert line.endswith(b"200 OK") and "audio/mpeg" in head and rest == b"", path
        assert svc.hub.list() == [] and enc.hub.list() == []  # never counted as a reader
    finally:
        ss.shutdown()
        cs.shutdown()


# ---------- cross-site browser writes on LAN components ----------

def test_own_origin_is_an_address_or_localhost_at_this_port():
    assert httpio.own_origin("http://127.0.0.1:8093", 8093) and httpio.own_origin("http://localhost:8093", 8093)
    assert httpio.own_origin("http://[::1]:8093", 8093) and httpio.own_origin("https://127.0.0.1", 443)
    for o in ("http://127.0.0.1:8094", "http://evil.example:8093", "null", "file://", "", "http://127.0.0.1:x",
              "ftp://127.0.0.1:8093", "http://[::1"):
        assert not httpio.own_origin(o, 8093), o


def test_lan_writes_refuse_other_sites_and_form_bodies(rig):
    """A page elsewhere can POST to a LAN address without CORS letting it read the answer: such writes (requests,
    votes, the admin ones) are refused, including DNS rebinding (the attacker's name at our address)."""
    web, _, _, _, wport = rig()
    base = f"http://127.0.0.1:{wport}"
    body = {"record_id": JD, "artist": "Joy Division", "title": "Unknown Pleasures"}
    play(web)
    assert wait(lambda: web.snapshot()["party"])
    for origin in ("https://evil.example", f"http://evil.example:{wport}", "null"):
        st, _, raw_ = call(base, "POST", "/requests", body, {"Origin": origin, "Host": f"evil.example:{wport}"})
        assert st == 403 and b"cross-site" in raw_, origin
        assert call(base, "POST", f"/requests/{JD}/vote", None, {"Origin": origin})[0] == 403
    assert not web.party.db.execute("SELECT 1 FROM party_votes").fetchall()           # nothing got through
    for ctype in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x", ""):
        data = json.dumps(body).encode()
        out = raw(wport, b"POST /requests HTTP/1.1\r\nHost: a\r\n" + (f"Content-Type: {ctype}\r\n".encode() if ctype else b"")
                  + b"Content-Length: %d\r\n\r\n" % len(data) + data)
        assert statuses(out) == [415] and b"Connection: close" in out, ctype
    st, _, _ = call(base, "POST", "/events", {"v": 1, "type": "x"}, {"Origin": "https://evil.example",
                                                                     "Authorization": f"Bearer {ADMIN}"})
    assert st == 403                                                                  # a token doesn't make it ok
    st, _, _ = call(base, "POST", "/component/actions/backup", None, {"Origin": "https://evil.example"})
    assert st == 403
    # server-side callers (the console, public, the CLI): no Origin, JSON - as before
    assert call(base, "POST", "/requests", body, {"X-Listener": "listener-0001"})[0] == 201
    assert call(base, "POST", f"/requests/{JD}/vote", None, {"Origin": f"http://127.0.0.1:{wport}",
                                                              "X-Listener": "listener-0002"})[0] == 200
    assert call(base, "GET", "/now", None, {"Origin": "https://evil.example"})[0] == 200   # reads are LAN-open


def test_a_raw_upload_and_an_empty_post_pass_the_cross_site_check():
    class S:
        server_address = ("127.0.0.1", 8093)

    class H:
        server, command = S(), "POST"

        def __init__(self, **headers):
            self.headers = headers
    assert httpio.cross_site(H(**{"Content-Type": "image/jpeg", "Content-Length": "10"})) is None   # a photo
    assert httpio.cross_site(H(**{"Content-Length": "0"})) is None                       # an action, a vote
    assert httpio.cross_site(H(**{"Content-Type": "application/json; charset=utf-8", "Content-Length": "2"})) is None
    assert httpio.cross_site(H(**{"Content-Type": "text/plain", "Content-Length": "2"}))[0] == 415
    assert httpio.cross_site(H(Origin="https://ok.example"), origins=("https://ok.example",)) is None


# ---------- web-api away: listening goes on ----------

def test_web_api_away_never_breaks_a_stream_or_a_heartbeat(rig):
    """publish() let web-api's URLError out: a heartbeat's connection dropped with no answer, and a listener got the
    200 headers and then no bytes at all."""
    _, pub, base, port, _ = rig()
    pub.web = "http://127.0.0.1:9"                           # nothing listens there: URLError on every call
    pub.listeners.changed_every_s = 0
    pub.listeners.opener = lambda req, timeout: Endless()
    st, _, _ = call(base, "POST", "/api/presence", {"sid": "abcdefgh-away-1", "ev": "start", "t": "hls"},
                    {"X-Forwarded-For": "198.51.100.40"})
    assert st == 204
    s = socket.create_connection(("127.0.0.1", port))
    s.settimeout(3)
    s.sendall(b"GET /live.mp3 HTTP/1.1\r\nHost: a\r\nX-Forwarded-For: 198.51.100.41\r\n\r\n")
    got = b""
    while len(got) < 100000:
        d = s.recv(65536)
        assert d, f"the stream ended after {len(got)} bytes"
        got += d
    s.close()
    assert got.startswith(b"HTTP/1.1 200")


def test_the_listeners_loop_outlives_web_api_and_sends_the_count_again():
    """run() called recount() outside its try: one failed publish ended the thread for good; and a count that
    didn't get there was never sent again."""
    class Away(Exception):
        pass

    class Stop(BaseException):
        pass

    h = Host()
    down = [True]
    sent = h.publish

    def publish(ev):
        if down[0]:
            raise Away("web-api away")
        return sent(ev)
    h.publish = publish
    lis = L.Listeners(h, geo={}, asn={}, icecast_password="", changed_every_s=0, log=lambda m: None)
    lis.poll_readers = lambda: None
    assert lis.beat("198.51.100.50", {"sid": "abcdefgh-loop-1", "ev": "start", "t": "hls"}) == 204
    ticks = []
    lis.tick = lambda: ticks.append(1)

    def sleep(s):
        if len(ticks) >= 2:
            raise Stop
        down[0] = len(ticks) < 1                             # web-api is back after the first round
    orig = L.time.sleep
    L.time.sleep = sleep
    try:
        with pytest.raises(Stop):
            lis.run()
    finally:
        L.time.sleep = orig
    assert len(ticks) == 2 and [e["data"]["count"] for e in h.events] == [1]


def test_publish_reports_instead_of_raising():
    def call(base, method, path, body=None, headers=None, **k):
        raise urllib.error.URLError("refused")
    logs = []
    pub = Public(vc.load_config({"public": {"data": "/nonexistent-needlestack"}}), public_token=PUBLIC, call=call,
                 log=logs.append)
    ev = {"v": 1, "type": "listeners.changed", "source": "public", "data": {"count": 1, "where": []}}
    assert pub.publish(ev) is False and pub.publish(ev) is False and len(logs) == 1     # once per outage


def test_one_network_cant_take_every_live_follower(rig, monkeypatch):
    """MAX_LIVE was global only: one network could hold all 500 /api/events followers."""
    import needlestack.public.server as PS
    monkeypatch.setattr(PS, "LIVE_PER_NET", 2)
    _, pub, base, *_ = rig()
    opened = []
    for i in range(2):
        opened.append(urllib.request.urlopen(urllib.request.Request(
            base + "/api/events", headers={"X-Forwarded-For": f"2001:db8:0:6::{i + 1:x}"}), timeout=5))
    try:
        assert all(r.status == 200 for r in opened)
        assert call(base, "GET", "/api/events", headers={"X-Forwarded-For": "2001:db8:0:6::99"})[0] == 503
        with urllib.request.urlopen(urllib.request.Request(
                base + "/api/events", headers={"X-Forwarded-For": "198.51.100.60"}), timeout=5) as r:
            assert r.status == 200                           # another network still follows
    finally:
        for r in opened:
            r.close()


def test_many_networks_never_reset_everyones_visit_limit():
    """Past 5000 networks the whole table was cleared: one /48's many /64s reset every network's limit."""
    import needlestack.public.visits as V
    lines = []
    v = Visits(vc.load_config({"public": {"visits": True}}), log=lines.append, clock=lambda: 1000.0)
    for i in range(25):
        v.visit("198.51.100.70", "ua", {"v": "x", "p": "/", "r": ""})
    assert len(lines) == 20
    for i in range(getattr(V, "MAX_NETS", 5000) + 100):     # one /48: thousands of /64s; the limited one tries on
        v.visit(f"2001:db8:7:{i:x}::1", "ua", {"v": "x", "p": "/", "r": ""})
        v.visit("198.51.100.70", "ua", {"v": "x", "p": "/", "r": ""})
    assert sum('"198.51.100.70"' in ln for ln in lines) == 20 and len(v.recent) <= getattr(V, "MAX_NETS", 5000)


def test_an_empty_upstream_probe_is_not_a_bad_content_range(rig):
    """An upstream that answered nothing gave 206 with Content-Range: bytes 0--1/*."""
    _, pub, base, *_ = rig()
    pub.listeners.opener = lambda req, timeout: io.BytesIO(b"")
    st, h, _ = call(base, "GET", "/live.mp3", headers={"Range": "bytes=0-1"})
    assert st == 503 and "0--1" not in h.get("Content-Range", "")


# ---------- slow clients: a deadline per request, not per read; a connection cap ----------

def dribble(port, head, body=b"", every=0.2, budget=6.0):
    """Send head, then body one byte every `every` s; -> (seconds until the server closed or answered, reply)."""
    s = socket.create_connection(("127.0.0.1", port))
    s.settimeout(0.05)
    t0, out = time.time(), b""
    data = head + body
    i = 0
    try:
        while time.time() - t0 < budget:
            if i < len(data):
                s.sendall(data[i:i + 1])
                i += 1
            try:
                d = s.recv(4096)
                if not d:
                    break
                out += d
                if b"\r\n\r\n" in out:
                    break
            except socket.timeout:
                pass
            time.sleep(every)
    except (BrokenPipeError, ConnectionResetError):
        pass
    s.close()
    return time.time() - t0, out


def test_dribbled_headers_are_dropped_at_the_deadline(rig, monkeypatch):
    """The timeout was per read: a byte every 10 s kept a request open forever (seen open past 50 s)."""
    monkeypatch.setattr(httpio.Handler, "timeout", 1.0)
    *_, port, _ = rig()
    took, out = dribble(port, b"GET /api/now HTTP/1.1\r\nHost: a\r\nX-Slow: " + b"x" * 200)
    assert took < 3.0 and not out.startswith(b"HTTP/1.1 200")


def test_a_dribbled_body_is_dropped_at_the_deadline(rig, monkeypatch):
    monkeypatch.setattr(httpio.Handler, "timeout", 1.0)
    *_, port, _ = rig()
    body = json.dumps({"sid": "abcdefgh-slow-1", "ev": "start", "t": "hls"}).encode()
    took, out = dribble(port, b"POST /api/presence HTTP/1.1\r\nHost: a\r\nContent-Type: application/json\r\n"
                              b"Content-Length: %d\r\n\r\n" % len(body), body[:-1])
    assert took < 3.0 and statuses(out) in ([408], [])


def test_a_body_at_a_fair_pace_still_arrives(rig, monkeypatch):
    """The body's deadline grows with its length: an upload on a slow link isn't cut off at REQUEST_S."""
    monkeypatch.setattr(httpio, "BODY_RATE", 100)            # 100 B/s: the 45-byte body gets 1 s + 0.45 s
    monkeypatch.setattr(httpio.Handler, "timeout", 1.0)
    *_, port, _ = rig()
    body = json.dumps({"sid": "abcdefgh-fair-1", "ev": "start", "t": "hls"}).encode()
    head = (b"POST /api/presence HTTP/1.1\r\nHost: a\r\nContent-Type: application/json\r\n"
            b"Content-Length: %d\r\nConnection: close\r\n\r\n" % len(body))
    s = socket.create_connection(("127.0.0.1", port))
    s.sendall(head)
    for i in range(0, len(body), 9):                          # ~1.2 s in all: past the timeout, inside the deadline
        time.sleep(0.2)
        s.sendall(body[i:i + 9])
    s.settimeout(3)
    assert s.recv(100).startswith(b"HTTP/1.1 204")
    s.close()


def test_public_caps_its_connections(rig, monkeypatch):
    import needlestack.public.server as PS
    monkeypatch.setattr(PS, "MAX_CONNECTIONS", 3, raising=False)
    *_, port, _ = rig()
    held = [socket.create_connection(("127.0.0.1", port)) for _ in range(3)]
    time.sleep(0.2)
    out = raw(port, b"GET /api/now HTTP/1.1\r\nHost: a\r\n\r\n", 1.0)
    assert statuses(out) == [503]
    for s in held:
        s.close()
    time.sleep(0.3)
    assert statuses(raw(port, b"GET /api/now HTTP/1.1\r\nHost: a\r\nConnection: close\r\n\r\n", 1.0)) == [200]


# ---------- DNS rebinding: LAN components answer only names no outsider can point at them ----------

def test_host_rule():
    ok = ("127.0.0.1:8080", "[::1]:8080", "[fd00::5]", "localhost:8081", "catalog:8081", "web-api", "a",
          "host.docker.internal:8000", "turntable.local", "server.lan:8080", "pi.home.arpa", "x.localhost",
          "turntable.local.", None, "")
    bad = ("evil.example:8080", "rebind.evil.example", "198.51.100.5.nip.io", "evil.example.", "a b", "x:y",
           "[::1]junk", "::1", "ts.net")
    for h in ok:
        assert httpio.host_ok(h, ()), h
    for h in bad:
        assert not httpio.host_ok(h, ()), h
    assert httpio.host_ok("pi.tail1234.ts.net", ("*.ts.net",)) and httpio.host_ok("nas.example.org:80", ("nas.example.org",))
    assert not httpio.host_ok("example.org", ("*.example.org",)) and not httpio.host_ok("xnas.example.org", ("nas.example.org",))


def test_the_config_names_its_own_hosts():
    vc.load_config({"urls": {"web_api": "http://server.example.org:8080"},
                    "console": {"components": {"prints": "http://pi.example.net:8087"}},
                    "http": {"allowed_hosts": ["*.Tail.ts.net."]}})
    try:
        for h in ("server.example.org:8080", "pi.example.net", "a.tail.ts.net"):
            assert httpio.host_ok(h), h
        assert not httpio.host_ok("evil.example.org")
    finally:
        vc.load_config({})
    assert not httpio.host_ok("server.example.org")
    assert not vc.is_valid("config", {"http": {"allowed_hosts": ["http://x.example"]}})


def test_lan_reads_refuse_a_rebound_name(rig):
    """The Origin guard stopped writes only: a page whose own name was pointed at a LAN address could read
    web-api's /events and /now (and the catalog's and archive's lists) under that name."""
    vc.load_config({})
    _, _, base, _, wport = rig()
    lan = f"http://127.0.0.1:{wport}"
    for path in ("/now", "/events", "/component/status"):
        st, _, body = call(lan, "GET", path, None, {"Host": f"rebind.evil.example:{wport}"})
        assert st == 403 and b"allowed_hosts" in body, path
    assert call(lan, "GET", "/now", None, {"Host": f"web-api:{wport}"})[0] == 200      # a Compose service name
    assert call(lan, "GET", "/now")[0] == 200                                           # an address
    assert call(base, "GET", "/api/now", None, {"Host": "records.example.org"})[0] == 200   # public: by name


# ---------- under Compose: the Docker gateway's X-Forwarded-For ----------

def test_the_default_gateway_is_read_from_the_routing_table(tmp_path):
    route = tmp_path / "route"
    route.write_text("Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
                     "eth0\t000012AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n"
                     "eth0\t00000000\t010200C0\t0003\t0\t0\t0\t00000000\t0\t0\t0\n")
    assert httpio.default_gateway(str(route)) == "192.0.2.1"
    assert httpio.default_gateway(str(tmp_path / "none")) is None


@pytest.fixture
def lone_public(tmp_path):
    """public with no proxy trusted (web-api unreachable: it isn't needed here). -> make(gateway=None) -> (pub, base)."""
    servers = []

    def make(gateway=None):
        cfg = vc.load_config({"urls": {"web_api": "http://127.0.0.1:9"},
                              "public": {"site_dir": "", "data": str(tmp_path / "pub"), "presence": True,
                                         "trusted_proxies": []}})
        pub = Public(cfg, public_token=PUBLIC, log=lambda *a: None)
        pub.trust_gateway, pub.gateway = gateway is not None, gateway
        ps = serve_public(pub, "127.0.0.1:0")
        servers.append(ps)
        threading.Thread(target=ps.serve_forever, daemon=True).start()
        return pub, f"http://127.0.0.1:{ps.server_address[1]}"
    yield make
    for s in servers:
        s.shutdown()
        s.server_close()


def test_under_compose_listeners_keep_their_own_networks(lone_public):
    """Every connection came from the Docker gateway and its X-Forwarded-For was ignored: the whole internet was one
    network (20 presence ids, 8 streams, web-api's limits in all) and at home (no listener.joined)."""
    pub, base = lone_public(gateway="127.0.0.1")              # the test's peer plays the gateway
    for i in range(30):
        call(base, "POST", "/api/presence", {"sid": f"compose-sid-{i:04d}", "ev": "start", "t": "hls"},
             {"X-Forwarded-For": f"198.51.{100 + i % 2}.{i + 1}"})
    assert len(pub.listeners.beats) == 30
    assert {s["ip"] for s in pub.listeners.sessions.values()} == {f"198.51.{100 + i % 2}.{i + 1}" for i in range(30)}
    from needlestack.public.server import component
    assert {"label": "trusted gateway", "value": "127.0.0.1"} in component(pub).status()["details"]


def test_status_warns_when_a_private_peers_forwarded_for_is_ignored(lone_public):
    pub, base = lone_public()
    pub.now = vc.empty_now()
    from needlestack.public.server import component
    assert "X-Forwarded-For" not in component(pub).status()["active"]["reason"]
    call(base, "POST", "/api/presence", {"sid": "compose-sid-x001", "ev": "start", "t": "hls"},
         {"X-Forwarded-For": "198.51.100.9"})
    st = component(pub).status()["active"]
    assert st["state"] == "yellow" and "X-Forwarded-For from 127.0.0.1 ignored" in st["reason"]
