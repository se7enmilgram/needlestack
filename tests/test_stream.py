"""Decision 106: the stream component - one upstream to every reader, a slow reader dropped, titles in the stream."""
import io
import json
import socket
import threading
import time
import urllib.request

import pytest

import needlestack.contracts as vc
from needlestack.stream import server as S
from needlestack.stream.fanout import Dropped, Full, Hub


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_every_reader_gets_every_byte_after_a_burst():
    clk = Clock()
    h = Hub(burst_s=2, rate_guess_bps=1000, clock=clk)
    h.publish(b"a" * 1000)
    clk.t = 1
    h.publish(b"b" * 1000)
    clk.t = 2
    h.publish(b"c" * 1000)                                # the burst keeps the last ~2 s: b and c
    r1, r2 = h.add("one"), h.add("two", local=True)
    assert r1.get(0) == b"b" * 1000 and r1.get(0) == b"c" * 1000 and r1.get(0) is None
    h.publish(b"d" * 10)
    assert r1.get(0) == b"d" * 10
    assert [r2.get(0)[:1] for _ in range(3)] == [b"b", b"c", b"d"]
    assert [(x["agent"], x["local"]) for x in h.list()] == [("one", False), ("two", True)]


def test_a_slow_reader_is_dropped_the_others_keep_going():
    h = Hub(burst_s=0, max_lag_s=2, rate_guess_bps=1000)
    slow, fast = h.add("slow"), h.add("fast")
    for i in range(5):
        h.publish(bytes([i]) * 1000)
        assert fast.get(0) == bytes([i]) * 1000
    with pytest.raises(Dropped):
        while True:
            slow.get(0)
    assert h.drops == 1 and [x["agent"] for x in h.list()] == ["fast"]


def test_max_readers():
    h = Hub(max_readers=1)
    h.add()
    with pytest.raises(Full):
        h.add()


def test_icy_frames_the_title_once_then_empty_blocks():
    icy = S.Icy(4, "")
    out = icy.frame(b"abcdefghij", "Artist - Song")
    block = S.icy_block("Artist - Song")
    assert block[0] * 16 == len(block) - 1 and block[1:].rstrip(b"\x00") == b"StreamTitle='Artist - Song';"
    assert out == b"abcd" + block + b"efgh" + b"\x00" + b"ij"
    assert icy.frame(b"kl", "Artist - Song") == b"kl" + b"\x00"       # the running count carries over
    assert icy.frame(b"mnop", "Next") == b"mnop" + S.icy_block("Next")


class Upstream:
    """A fake MP3 upstream: read1 returns what the test feeds, then ends."""

    def __init__(self, chunks):
        self.chunks = list(chunks)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read1(self, n):
        return self.chunks.pop(0) if self.chunks else b""


def svc_for(upstream="http://up/stream.mp3", chunks=(), fail=None, **s):
    def opener(req, timeout=None):
        if fail:
            raise OSError(fail)
        return Upstream(chunks)
    cfg = vc.load_config({"stream": {"upstream": upstream, **s}})
    return S.Stream(cfg, opener=opener, log=lambda m: None)


def test_upstream_down_is_red_and_up_again_green():
    svc = svc_for(fail="connection refused")
    svc.read_upstream(once=True)
    st = S.component(svc).status()
    assert st["active"]["state"] == "red" and "connection refused" in st["active"]["reason"]
    svc = svc_for(chunks=[b"x" * 100, b"y" * 100])
    r = svc.hub.add("reader")
    svc.read_upstream(once=True)                          # reads both chunks, then the upstream ends: red again
    assert r.get(0) == b"x" * 100 and r.get(0) == b"y" * 100
    assert "ended" in S.component(svc).status()["active"]["reason"]
    svc.down_since = None
    st = S.component(svc).status()
    assert st["active"]["state"] == "green" and not vc.errors("api#/$defs/component_status", st)
    assert svc_for(upstream="").upstream == "http://capture:8084/encoded.mp3"     # empty = capture's encoder


def test_title_operation_checks_its_body():
    svc = svc_for()
    assert svc.set_title({"title": "It's Alright"}) == (200, {"title": "It\u2019s Alright"})
    assert svc.set_title({})[0] == 422 and svc.set_title({"title": "x", "more": 1})[0] == 422
    code, b = svc.readers()
    assert code == 200 and not vc.errors("api#/$defs/stream_readers", b)


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def test_over_http_readers_titles_and_token():
    svc = svc_for(metaint=1024)
    srv = S.serve(svc, f"127.0.0.1:{_free_port()}", token="tok")
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(base + "/title", data=b'{"title": "A - B"}', method="POST",
                                     headers={"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        assert e.value.code == 401
        req.add_header("Authorization", "Bearer tok")
        assert json.load(urllib.request.urlopen(req, timeout=5)) == {"title": "A - B"}
        plain = urllib.request.urlopen(urllib.request.Request(base + "/stream.mp3", headers={"User-Agent": "VLC"}), timeout=5)
        icy = urllib.request.urlopen(urllib.request.Request(base + "/stream.mp3", headers={"Icy-MetaData": "1"}), timeout=5)
        assert plain.headers["Content-Type"] == "audio/mpeg" and icy.headers["icy-metaint"] == "1024"
        assert plain.headers["icy-name"] == "Needlestack" and "icy-metaint" not in plain.headers
        for _ in range(100):
            if len(svc.hub.list()) == 2:
                break
            time.sleep(0.01)
        audio = bytes(range(256)) * 5                     # 1280 bytes: one title block after 1024
        svc.hub.publish(audio)
        assert plain.read(1280) == audio
        assert icy.read(1024) == audio[:1024] and icy.read(len(S.icy_block("A - B"))) == S.icy_block("A - B")
        assert icy.read(256) == audio[1024:]
        readers = json.load(urllib.request.urlopen(base + "/readers", timeout=5))
        assert not vc.errors("api#/$defs/stream_readers", readers)
        assert {r["agent"] for r in readers["readers"]} >= {"VLC"} and all(r["local"] for r in readers["readers"])
        st = json.load(urllib.request.urlopen(base + "/component/status", timeout=5))
        assert st["component"] == "stream"
        plain.close()
        icy.close()
    finally:
        srv.shutdown()


def test_outputs_titles_go_to_the_stream_component():
    from needlestack.outputs.__main__ import sinks_from
    from needlestack.outputs.titles import StreamComponentTitles, StreamTitles
    cfg = vc.load_config({"outputs": {"stream_titles": {"enabled": True}}, "urls": {"stream": "http://pi:8092/stream.mp3"}})
    [s] = sinks_from(cfg, log=lambda m: None)
    assert isinstance(s, StreamComponentTitles) and s.url == "http://pi:8092/title"
    sent = []

    class R(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout=None):
        sent.append((req.full_url, json.loads(req.data), req.headers.get("Authorization")))
        return R(b'{"title": "x"}')
    s = StreamComponentTitles("http://pi:8092/stream.mp3", token="tok", opener=opener)
    ev = {"type": "track.identified", "data": {"track": {"artist": "A", "title": "B"}, "method": "local"}}
    s.handle(ev)
    s.handle(ev)                                          # unchanged: not sent again
    assert sent == [("http://pi:8092/title", {"title": "A - B"}, "Bearer tok")]
    cfg["outputs"]["stream_titles"]["target"] = "icecast"
    assert type(sinks_from(cfg, log=lambda m: None)[0]) is StreamTitles


def test_public_counts_lan_readers_from_the_stream_component():
    from needlestack.public.listeners import Listeners

    class Api:
        cfg = vc.load_config({"urls": {"stream": "http://pi:8092/stream.mp3"}})

        def snapshot(self):
            return {"listeners": 0, "where": []}

    body = json.dumps({"readers": [
        {"id": 1, "agent": "needlestack-relay", "local": False, "since": 1, "bytes": 1},
        {"id": 2, "agent": "VLC/3", "local": False, "since": 1, "bytes": 1},
        {"id": 3, "agent": "Lavf/61", "local": True, "since": 1, "bytes": 1}]}).encode()
    asked = []

    def opener(url, timeout=None):
        asked.append(url)
        return io.BytesIO(body)
    li = Listeners(Api(), opener=opener, geo=False, asn=False, icecast_password="", state="/nonexistent/x.json")
    assert li.poll_readers() == 1 and asked == ["http://pi:8092/readers"]
