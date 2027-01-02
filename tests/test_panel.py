"""The panel (docs/panel.md): what it shows when, the serial protocol, and the host loop with a fake panel."""
import base64
import json

import pytest

import needlestack.contracts as vc
from needlestack.panel import art, host as H, link as L
from needlestack.panel.demo import DemoSource
from needlestack.panel.model import Model, Settings, ascii_text, buttons, by_label
from needlestack.testkit import scenario

T0 = 1_800_000_000.0


def ev(type_, data, at, seq=1):
    from datetime import datetime, timezone
    e = {"v": 1, "seq": seq, "ts": datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z"),
         "type": type_, "source": "identifier", "data": data}
    vc.validate("event", e)
    return e


def playing(m, at=T0, method="local", recognizer=None):
    m.event(ev("stream.changed", {"live": True}, at))
    m.event(ev("play.started", {"play_id": 7}, at))
    m.event(ev("track.started", {"play_id": 7, "index": 0, "offset_s": 0.0}, at))
    if method:
        d = {"play_id": 7, "index": 0, "method": method, "evidence": ["x"],
             "track": {"title": "Blister in the Sun", "artist": "Violent Femmes", "album": "Add It Up (1981\u20131993)",
                       "n": "A3", "record_id": "rg:c03aba2b-48ad-384b-b48a-de669eeffde7", "image": "covers/ff458decae53.jpg"}}
        if recognizer:
            d["recognizer"] = recognizer
        m.event(ev("track.identified", d, at + 9))
    return m


def show(screen):
    f = {"t": "show", "seq": 1, "screen": screen}
    vc.validate("panel_frame", f)
    return screen


# ---------- what it shows ----------

def test_idle_is_dark():
    assert show(Model().screen(T0)) == {"kind": "dark"}


def test_identifying_then_identified_by_local_prints():
    m = playing(Model(), method=None)
    s = show(m.screen(T0 + 5))
    assert s["status"] == "identifying" and s["by"] == "" and s["elapsed_s"] == 5.0 and s["art"] is None
    m = playing(Model())
    s = show(m.screen(T0 + 30))
    assert (s["status"], s["by"], s["title"], s["pos"]) == ("identified", "Local fingerprint", "Blister in the Sun", "A3")
    assert s["album"] == "Add It Up (1981-1993)" and s["art"] and s["elapsed_s"] == 30.0


def test_identified_by_a_recognizer_says_which():
    s = show(playing(Model(), method="recognizer", recognizer="shazam").screen(T0 + 30))
    assert s["by"] == "Shazam"
    assert by_label("announced") == "Announced" and by_label("manual") == "Labelled by hand"


def test_unnamed_too_long_is_not_identified():
    m = playing(Model(Settings(identify_timeout_s=120)), method=None)
    assert m.screen(T0 + 119)["status"] == "identifying"
    assert show(m.screen(T0 + 121))["status"] == "unknown"


def test_published_length_comes_from_the_host():
    m = playing(Model())
    m.length = lambda tr: 144.4 if tr.get("n") == "A3" else None
    assert show(m.screen(T0 + 30))["length_s"] == 144.4


def test_silence_with_listeners_counts_down_from_the_last_sound():
    m = playing(Model(Settings(live_window_s=300)))
    m.event(ev("listeners.changed", {"count": 2}, T0))
    m.event(ev("play.ended", {"play_id": 7, "duration_s": 600, "quality": "clean"}, T0 + 610))  # 10 s of silence
    s = show(m.screen(T0 + 620))
    assert s == {"kind": "countdown", "heading": "Stream ends in", "remaining_s": 280.0, "detail": "2 listening"}


def test_silence_with_nobody_listening_is_dark():
    m = playing(Model())
    m.event(ev("play.ended", {"play_id": 7, "duration_s": 600, "quality": "clean"}, T0 + 610))
    assert m.screen(T0 + 620) == {"kind": "dark"}


def test_stream_not_live_is_dark_even_with_listeners():
    m = playing(Model())
    m.event(ev("listeners.changed", {"count": 3}, T0))
    m.event(ev("stream.changed", {"live": False}, T0 + 900))
    assert m.screen(T0 + 901) == {"kind": "dark"}


def test_a_new_side_ends_the_countdown():
    m = playing(Model())
    m.event(ev("listeners.changed", {"count": 1}, T0))
    m.event(ev("play.ended", {"play_id": 7, "duration_s": 600, "quality": "clean"}, T0 + 610))
    m.event(ev("play.started", {"play_id": 8}, T0 + 700))
    s = m.screen(T0 + 703)
    assert s["kind"] == "track" and s["status"] == "identifying" and s["elapsed_s"] == 3.0


Q = {"question_id": "q-1", "kind": "what_record", "prompt": "What was playing at 19:06? (4 tracks, 3 min)", "play_id": 2}


def test_a_question_shows_for_a_while_then_goes():
    m = playing(Model(Settings(question_s=60)))
    m.questions([Q], T0 + 100)
    s = show(m.screen(T0 + 100))
    assert s["kind"] == "question" and s["remaining_s"] == 60 and "console" in s["prompt"]
    assert m.screen(T0 + 159)["kind"] == "question"
    assert m.screen(T0 + 161)["kind"] == "track"          # still open in the catalog; off the screen
    m.questions([Q], T0 + 200)
    assert m.screen(T0 + 200)["kind"] == "track"          # shown once


def test_a_question_answered_elsewhere_goes_at_once():
    m = playing(Model())
    m.questions([Q], T0)
    m.questions([], T0 + 5)
    assert m.screen(T0 + 5)["kind"] == "track"


def test_question_buttons_are_valid_answers():
    qs = [dict(Q, candidates=[{"record_id": "rg:1", "artist": "A", "title": "B"}, {"record_id": "rg:2", "side": "B"}]),
          {"question_id": "q-2", "kind": "confirm_record", "prompt": "Added X automatically. Right?",
           "candidates": [{"record_id": "rg:1"}]},
          {"question_id": "q-3", "kind": "which_side", "prompt": "Which side?", "candidates": [{"record_id": "rg:1"}],
           "sides": [{"side": "A", "title": "Vocal"}, {"side": "B", "title": "Instrumental"}]}, Q]
    for q in qs:
        vc.validate("event#/$defs/question_asked", q)
        bs = buttons(q)
        assert 2 <= len(bs) <= 6 and bs[-1][0] == "later" and bs[-1][2] is None
        for _id, _label, body in bs:
            if body is not None:
                vc.validate("api#/$defs/answer", body)
        show({"kind": "question", "prompt": "x", "buttons": [{"id": i, "label": la} for i, la, _ in bs], "remaining_s": 1})
    assert [b[0] for b in buttons(qs[0])] == ["pick:0", "pick:1", "guest", "skip", "later"]
    assert buttons(qs[0])[1][2] == {"answer": "record", "record": {"record_id": "rg:2", "side": "B"}}
    assert [b[0] for b in buttons(qs[1])] == ["yes", "undo", "guest", "later"]
    for q in qs[:2]:                          # the panel names no guest's record: the play stays unlabelled
        assert {b[0]: b[2] for b in buttons(q)}["guest"] == {"answer": "guest"}
    assert buttons(qs[2])[1][2]["record"] == {"record_id": "rg:1", "side": "B"}
    assert buttons(Q, answers=False) == [("ok", "OK", None)]


def test_text_is_folded_to_ascii():
    assert ascii_text("Add It Up (1981\u20131993) \u2014 Gordon\u2019s \u201cMessage\u201d Bj\u00f6rk") == \
        "Add It Up (1981-1993) - Gordon's \"Message\" Bjork"
    assert len(ascii_text("x" * 300)) == 120


def test_the_demo_evening_folds_to_valid_screens():
    clock = [T0]
    src = DemoSource(speed=1, clock=lambda: clock[0])
    m, kinds = Model(), set()
    for _ in range(4000):
        for e in src.poll():
            vc.validate("event", e)
            m.event(e)
        kinds.add(show(m.screen(clock[0]))["kind"])
        clock[0] += 5
    assert {"track", "dark", "question"} <= kinds


# ---------- the serial line ----------

@pytest.mark.parametrize("name", sorted(vc.examples("panel_frame")))
def test_frames_survive_the_line(name):
    f = vc.examples("panel_frame")[name]
    assert L.Lines().feed(L.encode(f)) == [f]


def test_lines_drop_boot_chatter_and_split_frames():
    got = L.Lines().feed(b"ets Jun  8 2016 00:22:57\r\nrst:0x1 (POWERON_RESET)\n{\"t\":\"pong\",\"n\"")
    assert got == []
    lines = L.Lines()
    lines.feed(b"garbage\n{\"t\":\"pong\",")
    assert lines.feed(b"\"n\":3}\r\n{not json}\n") == [{"t": "pong", "n": 3}]


def test_a_frame_after_boot_chatter_on_the_same_line_is_kept():
    assert L.Lines().feed(b'\x80x\xf8\x00{"t":"ready","v":1,"fw":"x","w":320,"h":240,"art_px":120}\n')[0]["t"] == "ready"


def test_background_mode_never_blocks_the_screen_on_the_network():
    import threading as th
    gate = th.Event()

    class SlowApi(FakeApi):
        def __call__(self, op, body=None, **params):
            gate.wait(5)
            return super().__call__(op, body, **params)

    panel = FakePanel()
    h = H.Host(ListSource([ev("stream.changed", {"live": True}, T0)]), SlowApi([Q]),
               L.Link("/dev/fake", opener=lambda n, b: panel), Settings(), clock=lambda: T0 + 1, background=True)
    th.Thread(target=h._network, daemon=True).start()
    import time as tm
    t = tm.monotonic()
    h.step()
    assert tm.monotonic() - t < 1 and panel.shows()     # drew while the server hung
    gate.set()
    for _ in range(50):
        h.step()
        if panel.shows()[-1]["screen"]["kind"] == "question":
            break
        tm.sleep(0.05)
    assert panel.shows()[-1]["screen"]["kind"] == "question"


def test_too_long_a_frame_is_refused():
    with pytest.raises(ValueError):
        L.encode({"t": "log", "text": "x" * 2000})


def test_art_frames_are_valid_and_reassemble():
    jpeg = bytes(range(256)) * 20
    fs = art.frames("0123456789abcdef", jpeg)
    for f in fs:
        vc.validate("panel_frame", f)
        assert len(L.encode(f)) <= L.MAX_LINE
    assert b"".join(base64.b64decode(f["data"]) for f in fs) == jpeg and fs[-1]["parts"] == len(fs)
    assert art.resolve("covers/x.jpg", "http://catalog:8081/") == "http://catalog:8081/covers/x.jpg"
    assert art.resolve("https://img/x.jpg", "http://catalog:8081") == "https://img/x.jpg"


def test_cover_is_a_small_square_baseline_jpeg():
    PIL = pytest.importorskip("PIL.Image")
    import io
    src = io.BytesIO()
    PIL.new("RGB", (600, 400), (200, 30, 30)).save(src, "PNG")
    out = art.to_jpeg(src.getvalue(), 120)
    im = PIL.open(io.BytesIO(out))
    assert im.size == (120, 120) and im.format == "JPEG" and not im.info.get("progressive") and len(out) <= art.MAX_BYTES


# ---------- the host, with a fake panel ----------

class FakePanel:
    """Stands in for the serial port: answers hello with ready, ping with pong; records what it was sent."""

    def __init__(self, art_px=0):
        self.sent, self.inbox, self.art_px, self.closed = [], b"", art_px, False

    def write(self, data):
        for line in data.splitlines():
            f = json.loads(line)
            vc.validate("panel_frame", f)                 # the host only sends contract frames
            self.sent.append(f)
            if f["t"] == "hello":
                self.inbox += L.encode({"t": "ready", "v": 1, "fw": "fake", "w": 320, "h": 240, "art_px": self.art_px})
            elif f["t"] == "ping":
                self.inbox += L.encode({"t": "pong", "n": f["n"]})

    def read(self, n):
        out, self.inbox = self.inbox, b""
        return out

    @property
    def in_waiting(self):
        return len(self.inbox)

    def close(self):
        self.closed = True

    def touch(self, seq, bid):
        self.inbox += L.encode({"t": "press", "seq": seq, "id": bid})

    def shows(self):
        return [f for f in self.sent if f["t"] == "show"]


class ListSource:
    def __init__(self, events):
        self.events = list(events)

    def poll(self):
        out, self.events = self.events, []
        return out


class FakeApi:
    def __init__(self, questions=()):
        self.calls, self.qs = [], list(questions)

    def __call__(self, op, body=None, **params):
        self.calls.append((op, body, params))
        if op == "listQuestions":
            out = {"questions": self.qs}
            vc.validate("api#/$defs/questions_page", out)
            return 200, out
        if op == "answerQuestion":
            vc.validate("api#/$defs/answer", body)
            self.qs = []
            return 200, {"question_id": params["id"], "answer": body["answer"]}
        if op == "getCatalog":
            return 200, {"albums": [{"id": "rg:c03aba2b-48ad-384b-b48a-de669eeffde7",
                                     "tracks": [{"n": "A3", "title": "Blister in the Sun", "len": 144.4}]}]}
        return 404, None


def make_host(events=(), questions=(), art_px=0, now=None):
    panel = FakePanel(art_px)
    clock = now or [T0]
    mono = [0.0]
    link = L.Link("/dev/fake", opener=lambda name, baud: panel)
    h = H.Host(ListSource(events), FakeApi(questions), link, Settings(), clock=lambda: clock[0], mono=lambda: mono[0])
    return h, panel, clock, mono


def test_host_handshakes_and_shows_dark_when_idle():
    h, panel, _, _ = make_host()
    h.step()
    assert [f["t"] for f in panel.sent][:2] == ["hello", "light"]
    assert panel.shows()[-1]["screen"] == {"kind": "dark"}


def test_host_shows_the_track_with_its_length_and_resends_only_on_change():
    evs = [ev("stream.changed", {"live": True}, T0), ev("play.started", {"play_id": 7}, T0),
           ev("track.identified", {"play_id": 7, "index": 0, "method": "local", "evidence": ["x"],
                                   "track": {"title": "Blister in the Sun", "n": "A3",
                                             "record_id": "rg:c03aba2b-48ad-384b-b48a-de669eeffde7"}}, T0 + 9)]
    h, panel, clock, mono = make_host(evs)
    clock[0] = T0 + 20
    h.step()
    s = panel.shows()[-1]["screen"]
    assert (s["kind"], s["length_s"], s["by"]) == ("track", 144.4, "Local fingerprint")
    n = len(panel.shows())
    clock[0] += 1; mono[0] += 1
    h.step()
    assert len(panel.shows()) == n                         # only the clock moved: the panel ticks it
    mono[0] += H.RESEND_S
    h.step()
    assert len(panel.shows()) == n + 1


def test_a_touch_answers_the_question_and_says_saved():
    q = dict(Q, candidates=[{"record_id": "rg:1", "artist": "Violent Femmes", "title": "Hallowed Ground"}])
    h, panel, clock, mono = make_host([ev("stream.changed", {"live": True}, T0)], questions=[q])
    h.step()
    shown = panel.shows()[-1]
    assert shown["screen"]["kind"] == "question"
    panel.touch(shown["seq"] - 1, "pick:0")               # a touch on an old screen does nothing
    h.step()
    assert not [c for c in h.api.calls if c[0] == "answerQuestion"]
    panel.touch(shown["seq"], "pick:0")
    h.step()
    op, body, params = [c for c in h.api.calls if c[0] == "answerQuestion"][0]
    assert body == {"answer": "record", "record": {"record_id": "rg:1"}} and params == {"id": "q-1"}
    assert panel.shows()[-1]["screen"] == {"kind": "message", "text": "Saved"}


def test_later_dismisses_without_answering():
    h, panel, _, _ = make_host([ev("stream.changed", {"live": True}, T0)], questions=[Q])
    h.step()
    panel.touch(panel.shows()[-1]["seq"], "later")
    h.step()
    assert not [c for c in h.api.calls if c[0] == "answerQuestion"]
    assert panel.shows()[-1]["screen"]["kind"] == "dark"


def test_a_silent_panel_is_reconnected():
    h, panel, _, mono = make_host()
    h.step()
    panel.write = lambda data: None                        # stops answering
    mono[0] += H.PING_S
    h.step()                                               # a ping goes, unanswered
    assert h.link.up
    mono[0] += H.DEAD_S + 1
    h.step()
    assert panel.closed and not h.link.up


def test_cover_is_sent_before_the_screen_that_uses_it(monkeypatch):
    jpeg = b"\xff\xd8" + b"x" * 2000
    monkeypatch.setattr(art, "fetch", lambda url, timeout=8: b"img")
    monkeypatch.setattr(art, "to_jpeg", lambda data, px, max_bytes=art.MAX_BYTES: jpeg)
    h, panel, clock, mono = make_host(art_px=120)
    playing(h.m)
    h.step()
    assert panel.shows()[-1]["screen"]["art"] is None      # drawn at once, without the cover
    for t in list(__import__("threading").enumerate()):
        if t.name == "panel-art":                            # the cover fetch only: other tests leave threads behind
            t.join(2)
    h.step()
    kinds = [f["t"] for f in panel.sent]
    last_art = max(i for i, k in enumerate(kinds) if k == "art")
    assert kinds[last_art + 1:].count("show") >= 1 and panel.shows()[-1]["screen"]["art"]
    assert b"".join(base64.b64decode(f["data"]) for f in panel.sent if f["t"] == "art") == jpeg


def test_feed_source_starts_from_now_and_follows_its_seq():
    calls = []

    def call(base, method, path, body, token, timeout):
        calls.append(path)
        if path == "/now":
            return 200, {"seq": 1000, "live": True}
        since = int(path.split("since=")[1].split("&")[0])
        return 200, {"events": [{"seq": since + 1}], "last_seq": since + 1, "oldest_seq": 10}

    from needlestack.panel.feed import FeedSource
    src = FeedSource("http://web-api:8080", call=call)
    assert src.poll() == []                         # nothing before start()
    assert src.start() == {"seq": 1000, "live": True}
    assert src.poll() == [{"seq": 1001}]
    assert src.poll() == [{"seq": 1002}]
    assert calls == ["/now", "/events?since=1000&limit=500", "/events?since=1001&limit=500"]


def test_feed_source_start_unreachable_is_none():
    from needlestack.panel.feed import FeedSource
    assert FeedSource("http://x", call=lambda *a, **k: (502, None)).start() is None


def test_feed_source_carries_on_after_web_api_restarts_with_another_log():
    page = {"events": [], "last_seq": 5, "oldest_seq": 1, "log": "a"}
    from needlestack.panel.feed import FeedSource
    src = FeedSource("http://x", call=lambda base, method, path, *a, **k: (200, page))
    src.since = 9                                     # past the end of the log it now holds
    assert src.poll() == [] and src.since == 5
    page.update(events=[{"seq": 6}], last_seq=6)
    assert src.poll() == [{"seq": 6}]
    page.update(events=[{"seq": 1}], last_seq=1, log="b")
    assert src.poll() == [] and src.since == 1
