"""Outputs (decision 69): the feed follower, the stream title, MQTT and webhooks. No network beyond localhost."""
import json
import socket
import struct
import threading

import pytest

import needlestack.contracts as vc
from needlestack.outputs import events as ev_mod
from needlestack.outputs.__main__ import component, sinks_from
from needlestack.outputs.events import Mqtt, Webhook, mqtt_publish, now_summary
from needlestack.outputs.follow import Follower, Sink
from needlestack.outputs.titles import StreamTitles, title_for

UP = "rg:0d78f9b4-0000-4000-8000-000000000001"
TS = "2026-12-10T19:00:26Z"
NOW = __import__("datetime").datetime.fromisoformat(TS.replace("Z", "+00:00")).timestamp() + 30   # 30 s after TS


def event(seq, typ, data, ts=TS):
    e = {"v": 1, "seq": seq, "ts": ts, "type": typ, "source": "identifier", "data": data}
    vc.validate("event", e)
    return e


def identified(seq, title="Disorder", method="local", **kw):
    t = {"title": title, "artist": "Joy Division", "album": "Unknown Pleasures", "record_id": UP, "side": "A"}
    return event(seq, "track.identified", {"play_id": 1, "index": 0, "track": t, "method": method,
                                           "evidence": ["38 matching prints"]}, **kw)


class Collect(Sink):
    name = "collect"

    def __init__(self, fail=0, **kw):
        self.got, self.fail = [], fail
        super().__init__(sync=True, **kw)

    def handle(self, ev):
        if self.fail:
            self.fail -= 1
            raise OSError("down")
        self.got.append(ev)


class Feed:
    def __init__(self, events, oldest=1):
        self.events, self.oldest = events, oldest

    def __call__(self, since, limit=500):
        evs = [e for e in self.events if e["seq"] > since][:limit]
        return {"events": evs, "last_seq": self.events[-1]["seq"] if self.events else 0, "oldest_seq": self.oldest}


# ---------- following ----------
def test_a_new_follower_starts_at_the_end_and_never_replays(tmp_path):
    feed = Feed([identified(1), identified(2, "Day of the Lords")])
    s = Collect()
    f = Follower(feed, [s], data_dir=tmp_path, log=lambda *a: None)
    assert f.step() == 0 and s.got == [] and f.since == 2
    feed.events.append(identified(3, "Candidate"))
    assert f.step() == 1 and [e["seq"] for e in s.got] == [3]
    assert json.loads((tmp_path / "cursor.json").read_text()) == {"since": 3}


def test_a_restarted_follower_carries_on_from_its_cursor(tmp_path):
    (tmp_path / "cursor.json").write_text(json.dumps({"since": 1}))
    s = Collect()
    Follower(Feed([identified(1), identified(2), identified(3)]), [s], data_dir=tmp_path).step()
    assert [e["seq"] for e in s.got] == [2, 3]


def test_purged_events_are_reported_and_skipped(tmp_path):
    (tmp_path / "cursor.json").write_text(json.dumps({"since": 1}))
    logs, s = [], Collect()
    Follower(Feed([identified(9), identified(10)], oldest=9), [s], data_dir=tmp_path, log=logs.append).step()
    assert [e["seq"] for e in s.got] == [9, 10] and "purged" in logs[0]


def test_unknown_and_broken_events_dont_stop_the_feed(tmp_path):
    (tmp_path / "cursor.json").write_text(json.dumps({"since": 0}))
    odd = {"v": 1, "seq": 1, "ts": TS, "type": "something.new", "source": "x", "data": {}}
    bad = {"v": 1, "seq": 2, "ts": TS, "type": "track.identified", "source": "identifier", "data": {"play_id": "x"}}
    s = Collect()
    Follower(Feed([odd, bad, identified(3)]), [s], data_dir=tmp_path, log=lambda *a: None).step()
    assert [e["seq"] for e in s.got] == [3]


def test_a_feed_that_is_down_is_an_error_not_a_crash(tmp_path):
    def down(since, limit=500):
        raise OSError("connection refused")
    f = Follower(down, [Collect()], data_dir=tmp_path)
    assert f.step() == 0 and "refused" in f.error
    st = component(f).status()
    assert st["active"]["state"] == "red"


def test_a_sink_retries_then_gives_up_and_carries_on():
    s = Collect(fail=5, log=lambda *a: None)
    s.retries = 2
    s.offer(identified(1))
    assert s.failed == 1 and s.got == []
    s.offer(identified(2))                                 # fail=2 left: 2 tries fail, the third works
    assert s.got and s.got[0]["seq"] == 2


def test_types_filter():
    s = Collect(types=["play.*"])
    s.offer(identified(1))
    s.offer(event(2, "play.ended", {"play_id": 1, "duration_s": 100.0, "quality": "clean"}))
    assert [e["type"] for e in s.got] == ["play.ended"]


def test_latest_only_keeps_just_the_newest_waiting():
    seen, gate = [], threading.Event()

    class Slow(Sink):
        name = "slow"
        latest_only = True

        def handle(self, ev):
            gate.wait(5)
            seen.append(ev["seq"])
    s = Slow()
    for i in range(1, 6):
        s.offer(identified(i))
    gate.set()
    for _ in range(100):
        if seen and seen[-1] == 5:
            break
        threading.Event().wait(0.02)
    assert seen[-1] == 5 and len(seen) <= 2


# ---------- the stream title ----------
class Opener:
    def __init__(self, body=b"<iceresponse><message>Metadata update successful</message><return>1</return></iceresponse>"):
        self.reqs, self.body = [], body

    def __call__(self, req, timeout=None):
        self.reqs.append(req)
        body = self.body

        class R:
            status = 200

            def read(self):
                return body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return R()


def test_titles_from_events():
    assert title_for(identified(1)) == "Joy Division - Disorder"
    assert title_for(identified(1, "Candidate", method="guess")) == "Joy Division - Candidate (probably)"
    assert title_for(identified(1, method="guess"), guesses=False) is None
    end = event(2, "play.ended", {"play_id": 1, "duration_s": 100.0, "quality": "clean"})
    assert title_for(end) == "Between records" and title_for(end, idle_text="") is None


def test_the_stream_title_is_set_on_the_streams_mount():
    op = Opener()
    s = StreamTitles("http://icecast:8000/live.mp3", password="hackme", opener=op, clock=lambda: NOW, sync=True)
    s.offer(identified(1))
    s.offer(identified(2))                                 # the same title again: not resent
    (req,) = op.reqs
    assert req.full_url.startswith("http://icecast:8000/admin/metadata?")
    assert "mount=%2Flive.mp3" in req.full_url and "mode=updinfo" in req.full_url
    assert "song=Joy+Division+-+Disorder" in req.full_url
    assert req.get_header("Authorization") == "Basic YWRtaW46aGFja21l"


def test_an_old_title_is_never_sent():
    op = Opener()
    s = StreamTitles("http://icecast:8000/live.mp3", opener=op, clock=lambda: NOW + 3600, sync=True)
    s.offer(identified(1))
    assert op.reqs == [] and s.failed == 0


def test_icecast_refusing_is_a_failure():
    s = StreamTitles("http://icecast:8000/live.mp3", opener=Opener(b"<return>0</return>"), clock=lambda: NOW,
                     sync=True, log=lambda *a: None)
    s.offer(identified(1))
    assert s.failed == 1 and "refused" in s.error


# ---------- webhooks ----------
def test_a_webhook_gets_the_event_json(monkeypatch):
    op = Opener()
    monkeypatch.setenv("HOOK_URL", "http://ha.local/api/webhook/abc")
    w = Webhook("env:HOOK_URL", opener=op, sync=True)
    w.offer(identified(1))
    (req,) = op.reqs
    assert req.full_url == "http://ha.local/api/webhook/abc" and json.loads(req.data)["seq"] == 1
    assert w.name == "webhook ha.local"


def test_an_unset_env_url_is_a_config_error():
    with pytest.raises(ValueError):
        Webhook("env:NOT_SET_ANYWHERE")


# ---------- MQTT ----------
class Broker:
    """A just-enough MQTT 3.1.1 broker on localhost: records CONNECT and PUBLISH packets."""

    def __init__(self, rc=0):
        self.s = socket.socket()
        self.s.bind(("127.0.0.1", 0))
        self.s.listen(4)
        self.port = self.s.getsockname()[1]
        self.rc, self.connects, self.publishes = rc, [], []
        threading.Thread(target=self._serve, daemon=True).start()

    def _read(self, c):
        h = c.recv(1)
        if not h:
            return None, None
        n, mult = 0, 1
        while True:
            b = c.recv(1)[0]
            n += (b & 127) * mult
            mult *= 128
            if not b & 128:
                break
        body = b""
        while len(body) < n:
            body += c.recv(n - len(body))
        return h[0], body

    def _serve(self):
        while True:
            c, _ = self.s.accept()
            with c:
                while True:
                    kind, body = self._read(c)
                    if kind is None or kind == 0xE0:
                        break
                    if kind == 0x10:
                        self.connects.append(body)
                        c.sendall(bytes([0x20, 2, 0, self.rc]))
                        if self.rc:
                            break
                    elif kind >> 4 == 3:
                        tl = struct.unpack(">H", body[:2])[0]
                        self.publishes.append((body[2:2 + tl].decode(), json.loads(body[2 + tl:]), bool(kind & 1)))


def test_mqtt_publishes_each_event_and_a_retained_now(monkeypatch):
    b = Broker()
    monkeypatch.setenv("NEEDLESTACK_MQTT_PASSWORD", "pw")
    m = Mqtt(f"mqtt://vinyl@127.0.0.1:{b.port}/turntable", sync=True)
    m.offer(identified(1))
    m.offer(event(2, "play.ended", {"play_id": 1, "duration_s": 100.0, "quality": "clean"}))
    for _ in range(100):
        if len(b.publishes) >= 4:
            break
        threading.Event().wait(0.02)
    topics = [(t, r) for t, _, r in b.publishes]
    assert topics == [("turntable/track.identified", False), ("turntable/now", True),
                      ("turntable/play.ended", False), ("turntable/now", True)]
    assert b.publishes[1][1]["track"]["title"] == "Disorder" and b.publishes[3][1]["playing"] is False
    assert b"vinyl" in b.connects[0] and b"pw" in b.connects[0]


def test_mqtt_bad_credentials_are_reported():
    b = Broker(rc=4)
    with pytest.raises(PermissionError, match="bad user name or password"):
        mqtt_publish("127.0.0.1", b.port, [("t", b"{}", False)], "u", "wrong")


def test_mqtt_url_must_be_mqtt():
    with pytest.raises(ValueError):
        Mqtt("http://broker/x")


def test_now_summary():
    assert now_summary(identified(1))["track"]["method"] == "local"
    assert now_summary(event(2, "track.started", {"play_id": 1, "index": 0, "offset_s": 0.0})) is None
    assert now_summary(event(2, "track.started", {"play_id": 1, "index": 1, "offset_s": 40.0}))["track"] is None


# ---------- config ----------
def test_nothing_is_on_by_default():
    assert sinks_from(vc.load_config()) == []


def test_sinks_follow_the_config(monkeypatch):
    monkeypatch.setattr(ev_mod, "mqtt_publish", lambda *a, **k: None)
    cfg = vc.load_config({"outputs": {"stream_titles": {"enabled": True},
                                      "events": {"enabled": True, "mqtt": "mqtt://u@broker:1883/vinyl",
                                                 "webhooks": ["http://ha.local/hook"], "types": ["track.*"]}}})
    names = [s.name for s in sinks_from(cfg)]
    assert names == ["stream titles", "mqtt broker", "webhook ha.local"]
    assert sinks_from(cfg)[1].types == ["track.*"]


# ---------- end to end: identifier -> feed -> outputs ----------
def test_a_side_played_twice_titles_the_stream_track_by_track(tmp_path):
    pytest.importorskip("numpy")
    import test_identifier_live as L
    first = L.labelled_first_play(tmp_path / "id")
    first.play(L.UP, 2)
    feed = Feed([{**e, "seq": i + 1} for i, e in enumerate(first.feed.events)])
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "cursor.json").write_text(json.dumps({"since": 0}))
    op = Opener()
    clock = lambda: max(vc_ts(e) for e in feed.events) + 1        # noqa: E731
    titles = StreamTitles("http://icecast:8000/live.mp3", opener=op, clock=clock, sync=True)
    Follower(feed, [titles], data_dir=tmp_path / "out").step()
    from urllib.parse import parse_qs, urlsplit
    sent = [parse_qs(urlsplit(r.full_url).query)["song"][0] for r in op.reqs]
    assert sent == [f"Joy Division - {t}" for t in L.UP_T] + ["Between records"]


def vc_ts(e):
    from datetime import datetime
    return datetime.fromisoformat(e["ts"].replace("Z", "+00:00")).timestamp()


# ---------- nothing queued is lost on a restart ----------
def _wait(cond, n=200):
    import time
    for _ in range(n):
        if cond():
            return True
        time.sleep(0.01)
    return cond()


class Gate(Sink):
    """An async sink whose target is down until the gate opens."""
    name = "gated"
    retries = 0

    def __init__(self, **kw):
        self.got, self.gate = [], threading.Event()
        super().__init__(log=lambda *a: None, **kw)

    def handle(self, ev):
        if not self.gate.wait(2):
            raise OSError("down")
        self.got.append(ev["seq"])


def test_events_waiting_in_a_sink_are_delivered_after_a_restart_once_each(tmp_path):
    feed = Feed([identified(1)])
    (tmp_path / "cursor.json").write_text(json.dumps({"since": 1}))
    slow, fast = Gate(), Collect()
    f = Follower(feed, [slow, fast], data_dir=tmp_path, log=lambda *a: None)
    feed.events += [identified(2), identified(3), identified(4)]
    f.step()
    assert [e["seq"] for e in fast.got] == [2, 3, 4] and f.since == 4
    doc = json.loads((tmp_path / "cursor.json").read_text())
    assert doc["since"] == 1 and doc["delivered"] == {"collect": 4}       # held at what the slow sink still has
    # the runner stops here; the slow sink's events never went out
    slow2, fast2 = Gate(), Collect()
    slow2.gate.set()
    f2 = Follower(feed, [slow2, fast2], data_dir=tmp_path, log=lambda *a: None)
    f2.step()
    assert fast2.got == []                                                 # it had them already
    assert _wait(lambda: slow2.got == [2, 3, 4])
    assert _wait(lambda: json.loads((tmp_path / "cursor.json").read_text()) == {"since": 4})


def test_a_sink_that_gave_up_doesnt_hold_the_position(tmp_path):
    feed = Feed([identified(1)])
    (tmp_path / "cursor.json").write_text(json.dumps({"since": 0}))
    s = Gate()
    s.handle = lambda ev: (_ for _ in ()).throw(OSError("down"))
    f = Follower(feed, [s], data_dir=tmp_path, log=lambda *a: None)
    f.step()
    assert _wait(lambda: s.failed == 1)
    assert _wait(lambda: json.loads((tmp_path / "cursor.json").read_text())["since"] == 1)


def test_a_full_sink_stops_the_follower_reading_instead_of_dropping(tmp_path):
    feed = Feed([])
    (tmp_path / "cursor.json").write_text(json.dumps({"since": 0}))
    s = Gate()
    s.max_queue = 2
    logs = []
    f = Follower(feed, [s], data_dir=tmp_path, log=logs.append)
    feed.events = [identified(i) for i in range(1, 6)]
    f.step()
    assert f.since == 2 and f.held is s and "full queue" in logs[-1]
    assert component(f).status()["active"]["state"] == "yellow"
    s.gate.set()
    assert _wait(lambda: s.waiting() == 0)
    f.step()
    assert _wait(lambda: s.got == [1, 2, 3, 4, 5]) and f.held is None


def test_a_failed_position_save_doesnt_kill_the_sink(tmp_path):
    """cursor.json can't be written once (a full disk): the sink says why, keeps delivering, and the next finish
    saves the position."""
    feed = Feed([identified(1)])
    (tmp_path / "cursor.json").write_text(json.dumps({"since": 1}))
    s = Gate()
    s.gate.set()
    logs = []
    s.log = logs.append
    f = Follower(feed, [s], data_dir=tmp_path, log=lambda *a: None)
    inner, real, fails = f.position.inner, f.position.inner.save, [1]

    def save(**kw):
        if fails and kw.get("since") == 2 and threading.current_thread().name.startswith("sink-"):
            fails.pop()
            raise OSError(28, "No space left on device")
        return real(**kw)
    inner.save = save
    feed.events.append(identified(2))
    f.step()
    assert _wait(lambda: s.run_error is not None)
    assert "No space left" in s.status()["error"] and any("No space left" in m for m in logs)
    assert component(f).status()["active"]["state"] == "yellow"
    feed.events.append(identified(3))
    f.step()
    assert _wait(lambda: s.got == [2, 3])
    assert _wait(lambda: json.loads((tmp_path / "cursor.json").read_text()) == {"since": 3})
    assert _wait(lambda: s.run_error is None) and s.status()["error"] is None
