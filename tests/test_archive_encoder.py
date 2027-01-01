"""Decision 107: capture's MP3 encoder (arecord | ffmpeg into a fan-out), its restarts, status and /encoded.mp3."""
import io
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request

import needlestack.contracts as vc
from needlestack.archive import capture
from needlestack.archive import encoder as E


class Proc:
    """A child's pipes as a real one has them: stderr is an OS pipe written by the "child" (so stderr nobody reads
    blocks it, as it would ffmpeg), stdout the bytes given then EOF, or with hang=True nothing until kill()."""

    def __init__(self, out=b"", err=b"", hang=False):
        r, self._w = os.pipe()
        self.stderr = os.fdopen(r, "rb")
        self.written = threading.Event()
        self.killed = False
        if hang:
            so, self._so = os.pipe()
            self.stdout = os.fdopen(so, "rb")
        else:
            self.stdout, self._so = io.BytesIO(out), None

        def child():
            try:
                os.write(self._w, err)
                self.written.set()
            except OSError:
                pass
            if not hang:
                self._close()
        threading.Thread(target=child, daemon=True).start()

    def _close(self):
        for fd in (self._w, self._so):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        self._w = self._so = None

    def kill(self):
        self.killed = True
        self._close()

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


def test_a_chatty_encoder_never_blocks_on_its_stderr():
    """ffmpeg logging more than a pipe holds (64 KB) before its audio: stderr is read as it comes, not after exit."""
    rec = [sys.executable, "-c", "import sys,time\nwhile True: sys.stdout.buffer.write(b'\\0'*4096); "
                                 "sys.stdout.flush(); time.sleep(0.01)"]
    enc_ = [sys.executable, "-c", "import sys\nfor i in range(4000): sys.stderr.write('[mp3] warning %05d\\n' % i)\n"
                                  "sys.stderr.flush()\nwhile b := sys.stdin.buffer.read(4096):\n"
                                  "  sys.stdout.buffer.write(b); sys.stdout.flush()"]
    enc = E.Encoder("hw:0", popen=lambda cmd, **kw: subprocess.Popen(rec if cmd[0] == "arecord" else enc_, **kw),
                    log=lambda m: None)
    t = threading.Thread(target=enc.run_once, daemon=True)
    t.start()
    deadline = time.time() + 10
    while enc.hub.published < 20000 and time.time() < deadline:
        time.sleep(0.05)
    enc.stop.set()
    t.join(10)
    assert enc.hub.published >= 20000


def test_an_encoder_that_stops_sending_is_killed_and_restarted():
    made = []

    def popen(cmd, **kw):
        p = Proc(err=b"" if cmd[0] == "arecord" else b"x" * 100000 + b"\nlast words", hang=cmd[0] != "arecord")
        made.append(p)
        return p
    enc = E.Encoder("turntable", popen=popen, log=lambda m: None, read_timeout_s=0.3)
    t = threading.Thread(target=enc.run_once, daemon=True)
    t.start()
    t.join(5)
    assert not t.is_alive() and all(p.killed for p in made) and made[1].written.is_set()
    assert enc.error == "no audio from the encoder for 0.3 s: last words" and enc.down_since is not None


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
