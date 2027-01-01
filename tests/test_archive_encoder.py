"""Decision 107: capture's MP3 encoder (arecord | ffmpeg into a fan-out), its restarts, status and /encoded.mp3."""
import io
import json
import threading
import time
import urllib.request

import needlestack.contracts as vc
from needlestack.archive import capture
from needlestack.archive import encoder as E


class Proc:
    def __init__(self, out=b"", err=b""):
        self.stdout = io.BytesIO(out)
        self.stderr = io.BytesIO(err)
        self.killed = False

    def kill(self):
        self.killed = True

    def wait(self, t=None):
        return 0


def popen_for(runs):
    """Each run = (ffmpeg stdout, ffmpeg stderr); arecord always 'works'."""
    made = []

    def popen(cmd, **kw):
        if cmd[0] == "arecord":
            p = Proc()
        else:
            out, err = runs.pop(0)
            p = Proc(out, err)
        made.append((cmd, p))
        return p
    return popen, made


def test_the_commands_match_darkice_quality():
    rec, enc = E.commands("turntable", 44100, quality=0)
    assert rec[:4] == ["arecord", "-q", "-D", "turntable"] and "44100" in rec
    assert enc[enc.index("-c:a") + 1] == "libmp3lame" and enc[enc.index("-q:a") + 1] == "0" and enc[-1] == "-"


def test_encodes_into_the_hub_and_says_why_it_stopped():
    popen, made = popen_for([(b"x" * 10000, b"alsa: device busy")])
    enc = E.Encoder("turntable", popen=popen, log=lambda m: None)
    r = enc.hub.add("needlestack-stream")
    enc.run_once()
    got = b""
    while (b := r.get(0)) is not None:
        got += b
    assert got == b"x" * 10000
    assert enc.error == "alsa: device busy" and enc.running_since is None and enc.down_since is not None
    assert all(p.killed for _, p in made)


def test_restarts_with_a_growing_wait():
    popen, made = popen_for([(b"", b"boom")] * 3)
    enc = E.Encoder("turntable", popen=popen, log=lambda m: None)
    waits = []

    def sleep(w):
        waits.append(w)
        if len(waits) == 3:
            enc.stop.set()
    enc.loop(sleep=sleep)
    assert waits == [2, 4, 8] and enc.restarts == 3


def test_status_red_after_30_s_down_green_while_encoding():
    t = [1000.0]
    enc = E.Encoder("turntable", clock=lambda: t[0], log=lambda m: None)
    tap = capture.Tap("turntable")
    tap.encoder = enc
    st = capture.component(tap).status()
    assert st["active"]["state"] == "green"                       # just started: not down long enough to be red
    t[0] += 31
    st = capture.component(tap).status()
    assert st["active"]["state"] == "red" and "encoder isn't running" in st["active"]["reason"]
    enc.down_since, enc.running_since, enc.error = None, t[0], None
    st = capture.component(tap).status()
    assert st["active"]["state"] == "green" and st["active"]["reason"].startswith("encoding")
    assert not vc.errors("api#/$defs/component_status", st)
    tap.encoder = None
    assert "off" in {d["label"]: d["value"] for d in capture.component(tap).status()["details"]}["encoder"]


def test_encoded_mp3_over_http():
    enc = E.Encoder("turntable", log=lambda m: None)
    tap = capture.Tap("turntable")
    tap.encoder = enc
    srv = capture.serve(tap, "127.0.0.1:0")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        r = urllib.request.urlopen(urllib.request.Request(base + "/encoded.mp3", headers={"User-Agent": "needlestack-stream"}), timeout=5)
        assert r.headers["Content-Type"] == "audio/mpeg"
        for _ in range(100):
            if enc.hub.list():
                break
            time.sleep(0.01)
        enc.hub.publish(b"mp3!" * 100)
        assert r.read(400) == b"mp3!" * 100
        assert [x["agent"] for x in enc.hub.list()] == ["needlestack-stream"]
        r.close()
        tap.encoder = None
        try:
            urllib.request.urlopen(base + "/encoded.mp3", timeout=5)
            raise AssertionError("expected 404")
        except urllib.error.HTTPError as e:
            assert e.code == 404 and "encode = false" in json.load(e)["error"]
    finally:
        srv.shutdown()


def test_stream_upstream_defaults_to_capture():
    from needlestack.stream.server import Stream
    s = Stream(vc.load_config({"urls": {"capture": "http://pi:8084/"}}), log=lambda m: None)
    assert s.upstream == "http://pi:8084/encoded.mp3"
    s = Stream(vc.load_config({"stream": {"upstream": "http://ice:8000/live.mp3"}}), log=lambda m: None)
    assert s.upstream == "http://ice:8000/live.mp3"


def test_setup_runs_capture_at_real_time_priority(tmp_path):
    from needlestack import setup as S
    from needlestack.setup import wizard as W
    [c] = [m for m in S.manifests() if m["name"] == "capture"]
    p = W.Paths(env={"HOME": str(tmp_path)})
    unit = W.unit_text(c, W.Config(p.toml), p, {"capture"}, "needlestack")
    assert "CPUSchedulingPolicy=fifo" in unit and "CPUSchedulingPriority=4" in unit
    assert "needlestack.archive.capture --listen 0.0.0.0:8084" in unit
