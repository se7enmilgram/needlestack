"""The hls component (decision 85): ffmpeg supervised into a rolling playlist; public serves it at /hls/*."""
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request

import pytest

import needlestack.contracts as vc
from needlestack import component
from needlestack.hls import server as H
from needlestack.public.server import Public, byte_range, serve as serve_public

STATUS = "api#/$defs/component_status"


def cfg(tmp_path, **hls):
    return vc.load_config({"urls": {"stream": "http://pi.example:8000/live.mp3"},
                           "hls": {"enabled": True, "dir": str(tmp_path / "hls"), **hls}})


class FakeProc:
    def __init__(self, code=1, runs=0.0, clock=None):
        self.code, self.runs, self.done, self.terminated, self.killed = code, runs, False, False, False
        self.stderr = [b"Connection refused\n"]

    def poll(self):
        return self.code if self.done else None

    def wait(self, timeout=None):
        self.done = True
        return self.code

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True


def test_command_copies_the_stream_into_epoch_numbered_segments(tmp_path):
    c = cfg(tmp_path, segment_s=4)
    cmd = H.command(c)
    assert cmd[0] == "ffmpeg" and cmd[cmd.index("-i") + 1] == "http://pi.example:8000/live.mp3"
    assert cmd[cmd.index("-c:a") + 1] == "copy" and cmd[cmd.index("-hls_time") + 1] == "4"
    assert cmd[cmd.index("-hls_start_number_source") + 1] == "epoch"
    assert cmd[cmd.index("-user_agent") + 1].startswith("needlestack-")      # not counted as a listener
    assert cmd[-1] == str(tmp_path / "hls" / "live.m3u8") and cmd[-2] == str(tmp_path / "hls" / "seg_%d.ts")
    assert H.command(cfg(tmp_path, upstream="http://other.example/x.mp3"))[cmd.index("-i") + 1] == "http://other.example/x.mp3"


def test_clean_drops_a_previous_runs_leftovers(tmp_path):
    c = cfg(tmp_path)
    d = tmp_path / "hls"
    d.mkdir()
    for n in ("seg_1.ts", "seg_2.ts", "live.m3u8.tmp"):
        (d / n).write_bytes(b"x")
    old = time.time() - 600
    os.utime(d / "seg_1.ts", (old, old))
    pk = H.Packager(c)
    assert pk.clean() == 2 and sorted(os.listdir(d)) == ["seg_2.ts"]


def test_restarts_with_backoff_and_reports_why(tmp_path):
    c = cfg(tmp_path)
    procs, waits, logs = [], [], []
    now = [1000.0]

    def popen(cmd, **kw):
        procs.append(FakeProc(code=1))
        return procs[-1]

    pk = H.Packager(c, popen=popen, clock=lambda: now[0], log=logs.append, which=lambda x: "/usr/bin/ffmpeg")

    def sleep(s):
        waits.append(s)
        if len(waits) == 4:
            pk._stop.set()

    pk.sleep = sleep
    pk.run()
    assert len(procs) == 4 and waits == [1, 2, 4, 8] and pk.restarts == 4
    st, reason, _ = pk.active()
    assert st == "yellow" and ("Connection refused" in reason or "starting again" in reason)


def test_status_off_red_yellow_green(tmp_path):
    off = H.Packager(vc.load_config({"hls": {"dir": str(tmp_path / "h")}}))
    assert off.active()[:2] == ("green", "off ([hls] enabled = false)")
    c = cfg(tmp_path)
    pk = H.Packager(c, which=lambda x: None)
    pk.error = pk.ready()
    assert pk.active()[0] == "red" and "ffmpeg not found" in pk.active()[1]
    pk = H.Packager(c, which=lambda x: "/usr/bin/ffmpeg")
    assert pk.ready() is None
    pk.proc = FakeProc()
    assert pk.active()[0] == "yellow" and "waiting for the stream" in pk.active()[1]
    (tmp_path / "hls" / "live.m3u8").write_text("#EXTM3U\n")
    st = H.component(pk).status()
    assert st["active"]["state"] == "green" and not vc.errors(STATUS, st)
    assert [a["id"] for a in st["actions"]] == ["restart", "reconnect"]


def test_reconnect_stops_ffmpeg_and_skips_the_backoff(tmp_path):
    pk = H.Packager(cfg(tmp_path))
    with pytest.raises(component.Refused):
        pk.reconnect()
    pk.proc = FakeProc()
    assert "Reconnecting now" in pk.reconnect() and pk.proc.terminated and pk._quick


def test_a_stale_playlist_while_ffmpeg_runs_kills_it(tmp_path):
    now = [1000.0]
    pk = H.Packager(cfg(tmp_path, stale_s=5), clock=lambda: now[0])
    pk.started_at = 1000.0

    class Hung(FakeProc):
        def wait(self, timeout=None):
            if self.killed:
                return -9
            now[0] += 10
            raise subprocess.TimeoutExpired("ffmpeg", timeout)

    p = Hung()
    assert pk.watch(p) == -9 and p.killed


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_real_ffmpeg_packages_a_stream(tmp_path):
    """The real flags against this ffmpeg: an mp3 served over HTTP -> a playlist and segments."""
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    src = tmp_path / "src"
    src.mkdir()
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=12", "-c:a", "libmp3lame",
                    "-b:a", "128k", str(src / "live.mp3")], check=True)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), lambda *a: SimpleHTTPRequestHandler(*a, directory=str(src)))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    c = vc.load_config({"hls": {"enabled": True, "dir": str(tmp_path / "hls"), "segment_s": 2,
                                "upstream": f"http://127.0.0.1:{srv.server_address[1]}/live.mp3"}})
    pk = H.Packager(c, log=lambda m: None)
    t = threading.Thread(target=pk.run, daemon=True)
    t.start()
    try:
        end = time.time() + 20
        while time.time() < end and not (pk.playlist_age() is not None and pk.segments()):
            time.sleep(0.2)
        assert pk.segments() and "#EXTM3U" in open(pk.playlist).read()
    finally:
        pk.stop()
        srv.shutdown()


# ---------- public serves it ----------

@pytest.fixture
def pub(tmp_path):
    d = tmp_path / "hls"
    d.mkdir()
    (d / "live.m3u8").write_text("#EXTM3U\n#EXTINF:4.0,\nseg_1767000000.ts\n")
    (d / "seg_1767000000.ts").write_bytes(bytes(range(256)) * 4)
    (d / "secret.txt").write_text("no")
    c = vc.load_config({"urls": {"web_api": "http://127.0.0.1:9"}, "public": {"hls_dir": str(d)}})
    srv = serve_public(Public(c), "127.0.0.1:0")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def get(url, method="GET", headers=None):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method=method, headers=headers or {}), timeout=5) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def test_public_serves_the_playlist_and_segments_with_cdn_headers(pub):
    code, h, body = get(pub + "/hls/live.m3u8")
    assert code == 200 and body.startswith(b"#EXTM3U") and h["Content-Type"] == "application/vnd.apple.mpegurl"
    assert h["Cache-Control"] == "no-cache" and h["Surrogate-Control"] == "max-age=2"
    assert h["Surrogate-Key"] == "hls hls-playlist" and h["Access-Control-Allow-Origin"] == "*" and "Vary" not in h
    code, h, body = get(pub + "/hls/seg_1767000000.ts")
    assert code == 200 and len(body) == 1024 and h["Content-Type"] == "video/mp2t"
    assert h["Cache-Control"] == "public, max-age=3599, immutable" and h["Surrogate-Key"] == "hls hls-segment"
    assert get(pub + "/hls/seg_1767000000.ts", headers={"If-None-Match": h["ETag"]})[0] == 304
    code, h, body = get(pub + "/hls/seg_1767000000.ts", headers={"Range": "bytes=10-19"})
    assert code == 206 and body == bytes(range(10, 20)) and h["Content-Range"] == "bytes 10-19/1024"
    assert get(pub + "/hls/seg_1767000000.ts", headers={"Range": "bytes=5000-"})[0] == 416
    code, h, body = get(pub + "/hls/live.m3u8", "HEAD")
    assert code == 200 and body == b"" and int(h["Content-Length"]) > 0


def test_public_hls_errors_are_uncached_and_only_playlists_and_segments(pub):
    for path in ("/hls/secret.txt", "/hls/../hls/live.m3u8", "/hls/nope.ts", "/hls/", "/hls"):
        code, h, body = get(pub + path)
        assert code == 404 and h["Cache-Control"] == "no-store" and h["Surrogate-Control"] == "max-age=1", path
        assert h["Access-Control-Allow-Origin"] == "*" and "Surrogate-Key" not in h
    code, h, _ = get(pub + "/hls/live.m3u8", "OPTIONS")
    assert code == 204 and h["Access-Control-Allow-Headers"] == "Range" and h["Cache-Control"] == "public, max-age=86400"


def test_no_hls_dir_means_no_hls(tmp_path):
    srv = serve_public(Public(vc.load_config({"urls": {"web_api": "http://127.0.0.1:9"}})), "127.0.0.1:0")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert get(f"http://127.0.0.1:{srv.server_address[1]}/hls/live.m3u8")[0] == 404
    finally:
        srv.shutdown()


def test_byte_ranges():
    assert byte_range(None, 10) is None and byte_range("bytes=0-", 10) == (0, 9)
    assert byte_range("bytes=-3", 10) == (7, 9) and byte_range("bytes=2-100", 10) == (2, 9)
    assert byte_range("bytes=10-", 10) is False and byte_range("bytes=5-2", 10) is False
    assert byte_range("bytes=0-1,4-5", 10) is None                     # multipart: ignored, whole file
