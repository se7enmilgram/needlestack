"""Provider tests for the web-api server over real HTTP (ephemeral port, temp SQLite)."""
import json
import threading
import urllib.error
import urllib.request

import pytest

import needlestack.contracts as vc
from needlestack.testkit import scenario
from needlestack.webapi.server import WebApi, serve

TOKEN = "test-token"


@pytest.fixture
def server(tmp_path):
    made = []

    def start(db=None):
        cfg = vc.load_config({"web_api": {"db": str(db or tmp_path / "events.sqlite3")},
                              "exposure": {"cors_origins": ["https://example.github.io"]}})
        api = WebApi(cfg, token=TOKEN)
        srv = serve(api, "127.0.0.1:0")
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        made.append(srv)
        return api, f"http://127.0.0.1:{srv.server_address[1]}"
    yield start
    for s in made:
        s.shutdown()
        s.server_close()


def call(base, path, body=None, token=TOKEN, headers=None, method=None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {}), **(headers or {})}
    req = urllib.request.Request(base + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            raw = r.read()
            return r.status, dict(r.headers), raw
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def publish_evening(base):
    return [json.loads(call(base, "/events", e)[2]) for e in scenario.evening()]


def test_publish_then_now_equals_fold(server):
    _, base = server()
    published = publish_evening(base)
    code, _, raw = call(base, "/now")
    assert code == 200
    vc.validate("now", json.loads(raw))
    assert json.loads(raw) == vc.fold_now(published)


def test_now_mid_evening_matches_fold(server):
    _, base = server()
    evs = scenario.evening()
    cut = next(i for i, e in enumerate(evs) if e["type"] == "request.voted") + 1
    pub = [json.loads(call(base, "/events", e)[2]) for e in evs[:cut]]
    now = json.loads(call(base, "/now")[2])
    assert now == vc.fold_now(pub) and now["party"] and len(now["requests"]) == 2


def test_post_event_responses(server):
    _, base = server()
    code, _, raw = call(base, "/events", vc.examples("api/postEvent")["request"])
    assert code == 202 and vc.is_valid("event", json.loads(raw))
    assert call(base, "/events", {"v": 1, "type": "play.started", "source": "x", "data": {}}, token=None)[0] == 401
    assert call(base, "/events", {"v": 1, "type": "play.started", "source": "x", "data": {}}, token="wrong")[0] == 401
    code, _, raw = call(base, "/events", vc.examples("api/postEvent", valid=False)["request.with-seq"])
    assert code == 422 and vc.is_valid("api#/$defs/error", json.loads(raw)) and json.loads(raw)["details"]


def test_events_page_contract(server):
    api, base = server()
    publish_evening(base)
    code, _, raw = call(base, "/events?since=5&limit=3")
    page = json.loads(raw)
    assert code == 200 and vc.is_valid("api#/$defs/events_page", page) and page["log"] == api.log.log_id
    assert [e["seq"] for e in page["events"]] == [6, 7, 8]
    assert call(base, "/events?limit=5000")[0] == 422


def test_sse_backlog_then_live_with_resume(server):
    _, base = server()
    publish_evening(base)
    req = urllib.request.Request(base + "/events", headers={"Accept": "text/event-stream", "Last-Event-ID": "40"})
    got = []
    with urllib.request.urlopen(req, timeout=5) as r:
        assert r.headers["Content-Type"].startswith("text/event-stream") and r.headers["X-Event-Log"]
        total = len(scenario.evening())
        live = {"v": 1, "type": "listeners.changed", "source": "web-api", "data": {"count": 7}}
        threading.Timer(0.3, lambda: call(base, "/events", live)).start()
        while len(got) < total - 40 + 1:
            line = r.readline().decode().strip()
            if line.startswith("data:"):
                got.append(json.loads(line[5:]))
    assert [e["seq"] for e in got] == list(range(41, total + 2))
    assert all(vc.is_valid("event", e) for e in got) and got[-1]["data"]["count"] == 7


def test_restart_keeps_state(server, tmp_path):
    _, base = server(tmp_path / "persist.sqlite3")
    publish_evening(base)
    before = json.loads(call(base, "/now")[2])
    _, base2 = server(tmp_path / "persist.sqlite3")
    assert json.loads(call(base2, "/now")[2]) == before
    assert json.loads(call(base2, "/events", {"v": 1, "type": "listeners.changed", "source": "x", "data": {"count": 1}})[2])["seq"] == before["seq"] + 1


def test_health_unknown_and_not_built(server):
    _, base = server()
    code, _, raw = call(base, "/health")
    assert code == 200 and vc.is_valid("api#/$defs/health", json.loads(raw))
    code, _, raw = call(base, "/nope")
    assert code == 404 and vc.is_valid("api#/$defs/error", json.loads(raw))
    for path in ("/presence", "/live.mp3", "/recent.rss", "/"):                         # the public component's
        assert call(base, path, {"sid": "abcdefgh", "ev": "hb", "t": "mp3"} if path == "/presence" else None)[0] == 404


def test_web_api_never_answers_a_browser_cross_origin(server):
    """LAN only (decision 77): browsers reach the public component; web-api sends no CORS headers at all."""
    _, base = server()
    assert "Access-Control-Allow-Origin" not in call(base, "/now", headers={"Origin": "https://example.github.io"})[1]


def test_the_event_log_makes_its_folder(tmp_path):
    """web-api may start before anything else has made the data directory."""
    from needlestack.webapi.eventlog import EventLog
    EventLog(tmp_path / "data/new/events.sqlite3")
    assert (tmp_path / "data/new/events.sqlite3").is_file()


def test_live_followers_get_events_in_seq_order_however_publishers_interleave(tmp_path):
    """Two publishers at once: the one that got the later seq must never reach a follower's queue first (the
    follower would skip the earlier one, as it only sends seq > last)."""
    cfg = vc.load_config({"web_api": {"db": str(tmp_path / "events.sqlite3")}})
    api = WebApi(cfg, token=TOKEN)
    events = scenario.evening()
    got, other = [], []

    class Q:
        dead = False

        def put_nowait(self, ev):
            if not other:                        # while the first is being delivered, a second publisher runs
                t = threading.Thread(target=lambda: api.publish(events[1]))
                other.append(t)
                t.start()
                t.join(0.5)                      # it can't get in while the first holds the lock: it waits
            got.append(ev["seq"])
    api._clients.add(Q())
    api.publish(events[0])
    other[0].join(5)
    assert got == sorted(got) and len(got) == 2

