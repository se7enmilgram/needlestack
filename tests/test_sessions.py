"""Listening sessions (decision 55): private MP3 + chapters from start to stop, separate from the archive."""
import http.client
import io
import json
import shutil
import subprocess
import threading
import time

import numpy as np
import pytest

import needlestack.contracts as vc
from needlestack import cli
from needlestack.archive import capture as C
from needlestack.archive import sessions as S

OPS = {o["id"]: o for o in vc.operations()}
SESSION_OPS = [o for o in OPS.values() if o["component"] == "sessions" or o["id"] == "getCaptureAudio"]
# (capture's getEncodedAudio is the stream's upstream, LAN like the stream itself: decision 107)


def iso(t):
    return S._iso(t) if t == int(t) else time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + f".{int(t % 1 * 1000):03d}Z"


def ev(t, type_, **data):
    return {"v": 1, "seq": int(t * 10), "ts": iso(t), "type": type_, "source": "identifier", "data": data}


def loud_of(spans, total_s, music=-12.0, quiet=-70.0):
    """dB per HOP_S: music everywhere except the quiet (start, end) spans."""
    x = np.full(int(total_s / S.HOP_S), music)
    for a, b in spans:
        x[int(a / S.HOP_S):int(b / S.HOP_S)] = quiet
    return x


# ---------- privacy ----------

SHARED = {"getSharedSession", "getSharedAudio"}         # the only way in without the token: a share link's own token


def test_every_session_operation_is_admin_but_share_links_and_can_never_be_exposed():
    assert {o["id"] for o in SESSION_OPS} >= {"listSessions", "startSession", "stopSession", "getSession",
                                              "getSessionAudio", "getSessionCue", "deleteSession", "getCaptureAudio",
                                              "shareSession", "unshareSession"} | SHARED
    assert all(o["access"] == ("public" if o["id"] in SHARED else "admin") for o in SESSION_OPS)
    assert all(o["path"].startswith("/s/{token}") for o in SESSION_OPS if o["id"] in SHARED)
    with pytest.raises(vc.ContractError):
        vc.load_config({"exposure": {"public_operations": ["getPublicNow", "listSessions"]}})


def test_a_session_never_publishes_an_event():
    """Nothing in the module can post to the feed: it only reads /now's seq and GET /events."""
    import inspect
    src = inspect.getsource(S)
    assert "method=\"POST\"" not in src and "/events\"" not in src.replace("/events?since", "")


# ---------- chapters ----------

W = 1_000_000.0          # the session's wall-clock start


def test_chapters_land_on_the_music_after_each_gap_and_take_the_identified_names():
    loud = loud_of([(0, 4), (100, 102), (300, 302.5)], 420)
    lag = S.LAG_S
    events = [ev(W + 4 + lag + 2, "play.started", play_id=7),
              ev(W + 4 + lag + 2, "track.started", play_id=7, index=0, offset_s=0.0),
              ev(W + 30, "track.identified", play_id=7, index=0, track={"artist": "War", "title": "Galaxy"}),
              ev(W + 102 + lag + 3, "track.started", play_id=7, index=1, offset_s=98.0),
              ev(W + 140, "track.identified", play_id=7, index=1, track={"artist": "War", "title": "Hey Señor"}),
              ev(W + 200 + lag, "track.started", play_id=7, index=2, offset_s=196.0),          # a segue: no gap
              ev(W + 230, "track.identified", play_id=7, index=2, track={"artist": "Unknown", "title": "Unknown track"}),
              ev(W + 302.5 + lag - 4, "track.started", play_id=7, index=3, offset_s=298.0)]
    chs = S.chapters(events, [{"wall": W, "at_s": 0.0}], loud, 420.0)
    starts = [c["start_s"] for c in chs]
    assert starts[0] == 0.0 and chs[0]["title"] == "Galaxy" and chs[0]["artist"] == "War"
    assert abs(starts[1] - 102) < 0.2 and chs[1]["title"] == "Hey Señor" and chs[1]["how"] == "gap"
    assert abs(starts[2] - 200) < 0.5 and chs[2]["how"] == "estimated" and chs[2]["title"] == "Track 3"   # unknown -> numbered
    assert abs(starts[3] - 302.5) < 0.2 and chs[3]["title"] == "Track 4"
    assert [c["end_s"] for c in chs] == starts[1:] + [420.0]


def test_a_long_quiet_start_gets_its_own_chapter_and_no_events_still_make_one():
    loud = loud_of([(0, 95)], 300)
    events = [ev(W + 95 + S.LAG_S, "track.started", play_id=1, index=0, offset_s=0.0)]
    chs = S.chapters(events, [{"wall": W, "at_s": 0.0}], loud, 300.0)
    assert chs[0]["title"] == "Before the first track" and abs(chs[1]["start_s"] - 95) < 0.2
    only = S.chapters([], [{"wall": W, "at_s": 0.0}], loud, 300.0)
    assert len(only) == 1 and only[0]["start_s"] == 0.0 and only[0]["end_s"] == 300.0 and only[0]["title"] == "Session"


def test_events_while_the_tap_was_down_are_dropped_and_times_follow_the_segments():
    segs = [{"wall": W, "at_s": 0.0}, {"wall": W + 500, "at_s": 200.0}]        # 300 s lost between them
    assert S.session_time(W + 50, segs, 400) == 50
    assert S.session_time(W + 350, segs, 400) is None
    assert S.session_time(W + 550, segs, 400) == 250
    assert S.session_time(W - 3600, segs, 400) is None


def test_markers_close_together_are_one_track_and_the_named_one_wins():
    loud = loud_of([(0, 2), (60, 62)], 200)
    events = [ev(W + 62 + S.LAG_S, "track.started", play_id=1, index=1, offset_s=60.0),
              ev(W + 62 + S.LAG_S + 8, "track.started", play_id=1, index=2, offset_s=68.0),
              ev(W + 100, "track.identified", play_id=1, index=2, track={"artist": "Mountain", "title": "Twin Peaks"})]
    chs = S.chapters(events, [{"wall": W, "at_s": 0.0}], loud, 200.0)
    assert len(chs) == 2 and chs[1]["title"] == "Twin Peaks" and abs(chs[1]["start_s"] - 62) < 0.2


def test_cue_sheet_and_chapter_metadata():
    chs = [{"start_s": 0.0, "end_s": 61.5, "title": "Intro; take=1", "artist": None},
           {"start_s": 61.5, "end_s": 3725.04, "title": 'Say "Galaxy"', "artist": "War"}]
    cue = S.cue_sheet("Saturday", "session.mp3", chs)
    assert 'FILE "session.mp3" MP3' in cue and "INDEX 01 00:00:00" in cue and "INDEX 01 01:01:37" in cue
    assert 'TITLE "Say \'Galaxy\'"' in cue and 'PERFORMER "War"' in cue
    meta = S.ffmetadata("Sat=night", chs)
    assert meta.startswith(";FFMETADATA1\n") and "title=Sat\\=night" in meta and "title=Intro\\; take\\=1" in meta
    assert "START=61500" in meta and "END=3725040" in meta and "title=War – Say \"Galaxy\"" in meta


def test_loudness_is_kept_per_50ms_across_odd_chunks(tmp_path):
    lo = S.Loudness(tmp_path / "l.f32")
    t = np.arange(S.RATE * 2) / S.RATE
    tone = (np.sin(2 * np.pi * 440 * t) * 20000).astype("<i2")
    pcm = np.repeat(tone, 2).tobytes() + bytes(S.BPS)                # 2 s of tone, then 1 s of silence
    for i in range(0, len(pcm), 12345):
        lo.feed(pcm[i:i + 12345])
    x = lo.read()
    assert len(x) == 60 and np.all(x[:40] > -10) and np.all(x[41:] < -100)


# ---------- the service ----------

class Rig:
    """A SessionService with a fake tap (PCM chunks, then a drop, then more), a byte encoder and a copying muxer."""
    def __init__(self, tmp_path, chunks=(4, 4), max_hours=12, seq=lambda: 41):
        cfg = vc.load_config({"sessions": {"dir": str(tmp_path / "sessions"), "max_hours": max_hours}})
        self.feeds = [list(range(n)) for n in chunks]
        self.events_since = []
        self.muxed = None
        self.release = threading.Event()

        def source():
            if not self.feeds:
                self.release.wait(5)
                raise OSError("tap gone")
            feed = self.feeds.pop(0)
            for _ in feed:
                yield bytes(S.BPS // 4)
            if not self.feeds:                                      # the last feed stays connected until stopped
                self.release.wait(5)
                return
            raise OSError("network blip")

        def encoder(path):
            f = open(path, "wb")

            class E:
                def write(self, b):
                    f.write(b[:100])

                def close(self):
                    f.close()
            return E()

        def muxer(parts, meta, out):
            self.muxed = ([p.name for p in parts], meta.read_text())
            out.write_bytes(b"".join(p.read_bytes() for p in parts))

        def events(since):
            self.events_since.append(since)
            m = self.svc._load(self.sid)
            t0 = S._epoch(m["started"])
            if since > 41:
                return {"events": []}
            return {"events": [ev(t0 + 0.5, "track.identified", play_id=3, index=0, track={"artist": "War", "title": "Galaxy"}),
                               ev(t0 + 99999, "track.started", play_id=4, index=0, offset_s=0)]}

        self.svc = S.SessionService(cfg, source=source, events=events, seq=seq, encoder=encoder, muxer=muxer,
                                    log=lambda *a: None, wait=lambda s: time.sleep(0.01))
        self.sid = None

    def start(self, **body):
        code, out = self.svc.startSession(body)
        assert code == 201, out
        self.sid = out["id"]
        return out

    def wait(self, cond, s=5):
        end = time.time() + s
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.02)
        return False

    def status(self):
        return self.svc.getSession(self.sid)[1]["status"]


def test_a_session_records_through_a_dropout_until_stopped_then_has_chapters_and_files(tmp_path):
    r = Rig(tmp_path)
    started = r.start(title="Saturday night")
    assert not vc.errors("api#/$defs/session", started)
    assert r.wait(lambda: r.svc.cur["audio_s"] >= 2.0 and r.svc.cur["connected"])
    assert r.svc.startSession({})[0] == 409
    code, live = r.svc.listSessions()
    assert code == 200 and live["recording"]["id"] == r.sid and not vc.errors("api#/$defs/sessions_page", live)
    code, stopped = r.svc.stopSession()
    r.release.set()
    assert code == 200 and stopped["status"] == "finishing" and stopped["stopped_by"] == "you"
    assert r.wait(lambda: r.status() == "done"), r.svc.getSession(r.sid)
    done = r.svc.getSession(r.sid)[1]
    assert not vc.errors("api#/$defs/session", done)
    assert done["audio_s"] == 2.0 and done["dropouts"] == 1 and done["bytes"] == 800
    assert [c["title"] for c in done["chapters"]] == ["Galaxy"]                # the far-future event is out of the window
    assert r.events_since[0] == 41 and r.muxed[0] == ["part-1.mp3"] and "title=War – Galaxy" in r.muxed[1]
    d = r.svc.dir / r.sid
    assert sorted(p.name for p in d.iterdir()) == ["session.cue", "session.json", "session.mp3"]
    m = json.loads((d / "session.json").read_text())
    assert len(m["segments"]) == 2 and m["segments"][1]["at_s"] == 1.0
    code, f = r.svc.getSessionAudio(r.sid)
    assert code == 200 and f[0] == "file" and f[2] == "audio/mpeg" and f[3] == "Saturday night.mp3"
    assert r.svc.stopSession()[0] == 409
    assert r.svc.deleteSession(r.sid)[0] == 200 and not d.exists() and r.svc.getSession(r.sid)[0] == 404


def test_chapters_come_from_a_new_web_api_log_started_during_the_session(tmp_path):
    """web-api's database was replaced mid-session: its seqs start again below seq_start. Chapters are read from
    the new log's start (by time) rather than lost."""
    r = Rig(tmp_path)
    t0 = 1_800_000_000.0
    new_log = [{**ev(t0, "track.identified", play_id=9, index=0, track={"artist": "War", "title": "Galaxy"}), "seq": 3}]
    m = {"started": iso(t0), "stopped": iso(t0 + 60), "seq_start": 500}
    asked = []

    def events(since):
        asked.append(since)
        return {"events": [e for e in new_log if e["seq"] > since], "last_seq": 3, "oldest_seq": 1, "log": "new"}
    r.svc.events = events
    assert [e["data"]["play_id"] for e in r.svc._collect(m)] == [9] and asked[:2] == [500, 0]


def test_downloads_and_delete_wait_for_a_finished_session(tmp_path):
    r = Rig(tmp_path, chunks=(2,))
    r.start()
    assert r.wait(lambda: r.svc.cur["audio_s"] >= 0.5)
    assert r.svc.getSessionAudio(r.sid)[0] == 409 and r.svc.deleteSession(r.sid)[0] == 409
    assert r.svc.getSession("../../etc")[0] == 404
    r.svc.stopSession()
    r.release.set()
    assert r.wait(lambda: r.status() == "done")


def test_a_session_left_running_stops_itself(tmp_path):
    r = Rig(tmp_path, chunks=(4 * 60,))
    r.svc.max_s = 36.0                                                        # 0.01 h; config allows 0.1 h at least
    r.start()
    assert r.wait(lambda: r.status() in ("finishing", "done"))
    r.release.set()
    assert r.wait(lambda: r.status() == "done")
    m = r.svc.getSession(r.sid)[1]
    assert 36 <= m["audio_s"] <= 37 and m["stopped_by"] == "the 0.01 h limit"


def test_a_restart_resumes_the_recording_session_in_a_new_part(tmp_path):
    r = Rig(tmp_path, chunks=(2,))
    r.start()
    assert r.wait(lambda: r.svc.cur["audio_s"] >= 0.5)
    r.svc._stop.set()                                                         # the service dies mid-session
    r.release.set()
    r.svc.thread.join(5)
    r.svc._save(r.svc.cur)
    r2 = Rig(tmp_path, chunks=(2,))
    r2.sid = r.sid
    r2.svc.resume()
    assert r2.svc.cur["id"] == r.sid and r2.svc.cur["parts"] == ["part-1.mp3", "part-2.mp3"]
    assert r2.wait(lambda: r2.svc.cur["audio_s"] >= 1.0)
    r2.svc.stopSession()
    r2.release.set()
    assert r2.wait(lambda: r2.status() == "done")
    assert r2.muxed[0] == ["part-1.mp3", "part-2.mp3"]


def test_a_tap_that_never_answers_fails_the_session_honestly(tmp_path):
    r = Rig(tmp_path, chunks=())
    r.start()
    time.sleep(0.05)
    assert r.svc.getSession(r.sid)[1]["connected"] is False
    r.svc.stopSession()
    r.release.set()
    assert r.wait(lambda: r.status() == "failed")
    assert "no audio" in r.svc.getSession(r.sid)[1]["error"]


def _dying_encoder(rig, dies):
    """An encoder whose ffmpeg dies (BrokenPipe on write) the first `dies` times it is started."""
    started = []

    def encoder(path):
        started.append(path.name)
        f = open(path, "wb")
        dead = len(started) <= dies

        class E:
            def write(self, b):
                if dead:
                    raise BrokenPipeError(32, "Broken pipe")
                f.write(b[:100])

            def close(self):
                f.close()
        return E()
    rig.svc.encoder = encoder
    return started


def test_an_encoder_that_dies_is_restarted_in_a_new_part_not_taken_for_a_dropout(tmp_path):
    r = Rig(tmp_path, chunks=(2, 4))
    started = _dying_encoder(r, dies=1)
    r.start()
    assert r.wait(lambda: r.svc.cur["audio_s"] >= 1.0 and r.svc.cur["connected"])
    assert started == ["part-1.mp3", "part-2.mp3"] and r.svc.cur["dropouts"] == 0
    r.svc.stopSession()
    r.release.set()
    assert r.wait(lambda: r.status() == "done")
    assert r.muxed[0] == ["part-2.mp3"]                     # part 1 got nothing; part 2 carries on the session


def test_an_encoder_that_keeps_dying_stops_the_session_red_with_the_reason(tmp_path):
    r = Rig(tmp_path, chunks=(2, 2, 2, 2, 2, 2))
    started = _dying_encoder(r, dies=99)
    r.start()
    assert r.wait(lambda: r.svc.cur is None and r.status() in ("done", "failed"))
    assert len(started) == S.ENCODER_TRIES
    m = r.svc.getSession(r.sid)[1]
    assert "encoder failed 5 times" in m["stopped_by"] and "Broken pipe" in m["stopped_by"]
    st = S.component(r.svc, tap=lambda: True).status()["active"]
    assert st["state"] == "red" and "encoder failed" in st["reason"]
    r.svc.clock = lambda: time.time() + 5                  # not the same second as the first
    assert r.svc.startSession({})[0] == 201 and r.svc.failed is None       # a new session clears it
    r.svc.stopSession()
    r.release.set()


def test_no_event_feed_means_no_session(tmp_path):
    def down():
        raise OSError("refused")
    r = Rig(tmp_path, seq=down)
    code, out = r.svc.startSession({})
    assert code == 503 and "event feed" in out["error"] and not any((tmp_path / "sessions").iterdir())


def test_ids_are_matched_whole(tmp_path):
    """"^...$" let a trailing newline through: a folder named so was listed as a session."""
    r = Rig(tmp_path, chunks=(2,))
    bad = r.svc.dir / "20270101-120000\n"
    bad.mkdir(parents=True)
    (bad / "session.json").write_text(json.dumps({"id": "20270101-120000\n"}))
    assert r.svc._all() == [] and r.svc.getSession("20270101-120000\n")[0] == 404
    r.release.set()


# ---------- HTTP ----------

@pytest.fixture
def server(tmp_path):
    r = Rig(tmp_path, chunks=(2,))
    srv = S.serve(r.svc, "127.0.0.1:0", token="tok")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    r.port = srv.server_address[1]
    yield r
    r.release.set()
    srv.shutdown()


def _req(port, method, path, body=None, token="tok"):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    h = {"Authorization": f"Bearer {token}"} if token else {}
    data = json.dumps(body).encode() if body is not None else None
    if data:
        h["Content-Type"] = "application/json"
    c.request(method, path, data, h)
    resp = c.getresponse()
    return resp.status, dict(resp.getheaders()), resp.read()


def test_http_every_call_needs_the_token_and_bodies_follow_the_contract(server):
    assert _req(server.port, "GET", "/sessions", token=None)[0] == 401
    assert _req(server.port, "GET", "/sessions", token="nope")[0] == 401
    assert _req(server.port, "POST", "/sessions", {"title": 7})[0] == 422
    st, _, b = _req(server.port, "POST", "/sessions", {"title": "Late"})
    assert st == 201
    server.sid = json.loads(b)["id"]
    assert server.wait(lambda: server.svc.cur["audio_s"] >= 0.5)
    assert _req(server.port, "POST", "/sessions/current/stop")[0] == 200
    server.release.set()
    assert server.wait(lambda: server.status() == "done")
    st, h, body = _req(server.port, "GET", f"/sessions/{server.sid}/audio")
    assert st == 200 and h["Content-Type"] == "audio/mpeg" and "Late.mp3" in h["Content-Disposition"] and len(body) == 200
    st, h, body = _req(server.port, "GET", f"/sessions/{server.sid}/cue")
    assert st == 200 and body.startswith(b'TITLE "Late"')


def test_cli_session_commands(server, tmp_path, monkeypatch):
    monkeypatch.setenv("NEEDLESTACK_ADMIN_TOKEN", "tok")
    cfgf = tmp_path / "n.toml"
    cfgf.write_text(f'[urls]\nsessions = "http://127.0.0.1:{server.port}"\n')
    out = io.StringIO()
    assert cli.main(["--config", str(cfgf), "session", "start", "Friday"], out) == 0 and "recording" in out.getvalue()
    server.sid = out.getvalue().split()[1].rstrip(":")
    out = io.StringIO()
    assert cli.main(["--config", str(cfgf), "session", "status"], out) == 0 and "Friday" in out.getvalue()
    assert cli.main(["--config", str(cfgf), "session", "start"], io.StringIO()) == 1          # already recording
    assert server.wait(lambda: server.svc.cur["audio_s"] >= 0.5)
    assert cli.main(["--config", str(cfgf), "session", "stop"], io.StringIO()) == 0
    server.release.set()
    assert server.wait(lambda: server.status() == "done")
    out = io.StringIO()
    assert cli.main(["--config", str(cfgf), "session", "show", server.sid], out) == 0 and "Galaxy" in out.getvalue()
    dest = tmp_path / "x.mp3"
    assert cli.main(["--config", str(cfgf), "session", "download", server.sid, "-o", str(dest)], io.StringIO()) == 0
    assert dest.stat().st_size == 200
    assert cli.main(["--config", str(cfgf), "session", "show"], io.StringIO()) == 2
    assert cli.main(["--config", str(cfgf), "session", "delete", server.sid], io.StringIO()) == 0


# ---------- the capture tap ----------

class FakeProc:
    def __init__(self, data):
        self.stdout = io.BytesIO(data)

    def kill(self):
        pass

    def wait(self):
        return 0


def test_capture_tap_streams_pcm_to_one_authorised_client_at_a_time():
    data = bytes(range(256)) * 1000

    def source(device, rate, ch):
        assert device == "turntable" and (rate, ch) == (44100, 2)
        return FakeProc(data)
    tap = C.Tap("turntable", token="tok", source=source, log=lambda *a: None)
    srv = C.serve(tap, "127.0.0.1:0")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        assert _req(port, "GET", "/capture.pcm", token=None)[0] == 401
        st, h, body = _req(port, "GET", "/capture.pcm")
        assert st == 200 and h["X-Rate"] == "44100" and h["X-Channels"] == "2" and body == data
        assert tap.busy.acquire(blocking=False)                               # released after the client went
        assert _req(port, "GET", "/capture.pcm")[0] == 409                    # someone is already reading
        tap.busy.release()
        assert _req(port, "GET", "/live.mp3")[0] == 404
    finally:
        srv.shutdown()


def test_with_the_tap_off_capture_pcm_is_404_and_the_card_is_never_opened():
    opened = []
    tap = C.Tap("turntable", token="tok", source=lambda *a: opened.append(a), log=lambda *a: None, tap=False)
    srv = C.serve(tap, "127.0.0.1:0")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        st, _, body = _req(port, "GET", "/capture.pcm")
        assert st == 404 and "[capture] tap = false" in json.loads(body)["error"] and opened == []
        active = C.component(tap).status()["active"]
        assert "tap = false" in active["reason"]
    finally:
        srv.shutdown()


def test_capture_reads_tap_from_its_config(tmp_path, monkeypatch):
    made = {}

    class Srv:
        def serve_forever(self):
            pass

    def serve(tap, listen):
        made["tap"] = tap
        return Srv()
    monkeypatch.setattr(C, "serve", serve)
    cfg = tmp_path / "n.toml"
    cfg.write_text("[capture]\nencode = false\ntap = false\n")
    C.main(["--config", str(cfg)])
    assert made["tap"].tap is False
    cfg.write_text("[capture]\nencode = false\n")
    made.clear()
    C.main(["--config", str(cfg)])
    assert made["tap"].tap is True                                              # the default


# ---------- real ffmpeg ----------

@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="needs ffmpeg")
def test_parts_join_into_one_320k_mp3_with_id3_chapters(tmp_path):
    t = np.arange(S.RATE * 3) / S.RATE
    tone = np.repeat((np.sin(2 * np.pi * 330 * t) * 12000).astype("<i2"), 2).tobytes()
    parts = []
    for i in (1, 2):
        p = tmp_path / f"part-{i}.mp3"
        e = S.mp3_encoder(p)
        e.write(tone)
        e.close()
        parts.append(p)
    chs = [{"start_s": 0.0, "end_s": 3.0, "title": "Galaxy", "artist": "War"},
           {"start_s": 3.0, "end_s": 6.0, "title": "Track 2", "artist": None}]
    (tmp_path / "m").write_text(S.ffmetadata("Test session", chs))
    S.mux(parts, tmp_path / "m", tmp_path / "session.mp3")
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_chapters", "-show_format", "-show_streams", "-of", "json",
                                      str(tmp_path / "session.mp3")], capture_output=True, check=True).stdout)
    assert [c["tags"]["title"] for c in info["chapters"]] == ["War – Galaxy", "Track 2"]
    assert abs(float(info["chapters"][1]["start_time"]) - 3.0) < 0.05
    assert abs(float(info["format"]["duration"]) - 6.0) < 0.2
    assert info["streams"][0]["bit_rate"] == "320000" and info["format"]["tags"]["title"] == "Test session"


def test_share_link_page_audio_with_range_and_revoke(server):
    st, _, b = _req(server.port, "POST", "/sessions", {"title": "Sunday <b>"})
    server.sid = json.loads(b)["id"]
    assert server.wait(lambda: server.svc.cur["audio_s"] >= 0.5)
    assert _req(server.port, "POST", f"/sessions/{server.sid}/share")[0] == 409          # still recording
    _req(server.port, "POST", "/sessions/current/stop")
    server.release.set()
    assert server.wait(lambda: server.status() == "done")
    assert _req(server.port, "POST", f"/sessions/{server.sid}/share", token=None)[0] == 401
    st, _, b = _req(server.port, "POST", f"/sessions/{server.sid}/share")
    sh = json.loads(b)["share"]
    assert st == 200 and sh["path"] == f"/s/{sh['token']}" and not vc.errors("api#/$defs/session", json.loads(b))
    assert json.loads(_req(server.port, "POST", f"/sessions/{server.sid}/share")[2])["share"] == sh   # same link again
    st, h, page = _req(server.port, "GET", sh["path"], token=None)                      # no admin token needed
    assert st == 200 and h["Content-Type"].startswith("text/html") and b"Sunday &lt;b&gt;" in page and b"<b>" not in page.split(b"<body>")[1][:200]
    assert f'src="{sh["path"]}/audio"'.encode() in page and b"download=1" in page and "no-referrer" in h["Referrer-Policy"]
    st, h, body = _req(server.port, "GET", sh["path"] + "/audio", token=None)
    assert st == 200 and len(body) == 200 and h["Accept-Ranges"] == "bytes" and h["Content-Disposition"].startswith("inline")
    c = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    c.request("GET", sh["path"] + "/audio", headers={"Range": "bytes=10-19"})
    r = c.getresponse()
    assert r.status == 206 and r.read() == body[10:20] and r.getheader("Content-Range") == "bytes 10-19/200"
    c.request("GET", sh["path"] + "/audio", headers={"Range": "bytes=500-"})
    r = c.getresponse(); r.read()
    assert r.status == 416
    st, h, _ = _req(server.port, "GET", sh["path"] + "/audio?download=1", token=None)
    assert h["Content-Disposition"].startswith("attachment")
    assert _req(server.port, "GET", "/s/" + "x" * 22, token=None)[0] == 404              # a guess
    assert _req(server.port, "GET", f"/sessions/{server.sid}", token=None)[0] == 401     # the rest stays admin
    assert _req(server.port, "DELETE", f"/sessions/{server.sid}/share")[0] == 200
    assert _req(server.port, "GET", sh["path"], token=None)[0] == 404                   # revoked at once
    assert _req(server.port, "GET", sh["path"] + "/audio", token=None)[0] == 404


def test_a_session_records_at_the_capture_rate(tmp_path, monkeypatch):
    """A 48 kHz card (the K.O.-SIDEKICK kind): the tap sends [capture] sample_rate, and sessions took only 44100."""
    cfg = vc.load_config({"sessions": {"dir": str(tmp_path / "sessions")}, "capture": {"sample_rate": 48000}})
    svc = S.SessionService(cfg, source=lambda: iter(()), events=lambda since: {"events": []}, seq=lambda: 0,
                           log=lambda *a: None)
    assert svc.rate == 48000 and svc.bps == 48000 * 4
    cmds = []

    class P:
        stdin = None
    monkeypatch.setattr(S.subprocess, "Popen", lambda cmd, **k: cmds.append(cmd) or P())
    svc.encoder(tmp_path / "part-1.mp3")
    assert cmds[0][cmds[0].index("-ar") + 1] == "48000"
    lo = S.Loudness(tmp_path / "l.f32", 48000)
    lo.feed(bytes(48000 * 4))                                        # 1 s of silence at 48 kHz: 20 hops of 50 ms
    assert len(lo.read()) == 20

    class R:
        def __init__(self, rate):
            self.headers = {"X-Rate": str(rate), "X-Channels": "2", "X-Format": "s16le"}

        def read(self, n):
            return bytes(n)

        def close(self):
            pass
    monkeypatch.setattr(S.urllib.request, "urlopen", lambda req, timeout=None: R(44100))
    with pytest.raises(OSError, match="need 48000 Hz"):
        next(S.http_source("http://cap/capture.pcm", None, 48000)())
    monkeypatch.setattr(S.urllib.request, "urlopen", lambda req, timeout=None: R(48000))
    assert len(next(S.http_source("http://cap/capture.pcm", None, 48000)())) == 48000 * 4 // 4
