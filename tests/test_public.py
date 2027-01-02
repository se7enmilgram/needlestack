"""The public component (decision 77): the internet's only door. Real HTTP: a web-api and a public in front of it."""
import io
import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import needlestack.contracts as vc
from needlestack.contracts.rss import rss_errors
from needlestack.public import listeners as L
from needlestack.public import site as S
from needlestack.public.server import Public, serve as serve_public
from needlestack.webapi.server import WebApi, serve as serve_web

ADMIN, PUBLIC = "admin-token", "public-token"
JD = "rg:0d78f9b4-0000-4000-8000-000000000001"
CAT = [{"id": JD, "artist": "Joy Division", "title": "Unknown Pleasures", "cover": "covers/jd.jpg"}]


def wait(cond, s=5.0):
    end = time.time() + s
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def call(base, method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            raw = r.read()
            return r.status, dict(r.headers), raw
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


class StubCatalog:
    """getRecentTracks with an ETag; counts what it answered."""
    def __init__(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        self.doc, self.answers = {"v": 1, "version": "v0", "tracks": []}, []
        self.plays, self.plays_v = json.loads((vc.EXAMPLES / "api" / "getPlays" / "response.json").read_text()), 1
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path == "/plays.json":
                    raw = json.dumps(stub.plays).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("ETag", f'"p{stub.plays_v}"')
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                tag = f'"{stub.doc["version"]}"'
                if self.headers.get("If-None-Match") == tag:
                    stub.answers.append(304)
                    self.send_response(304)
                    self.send_header("ETag", tag)
                    self.end_headers()
                    return
                raw = json.dumps(stub.doc).encode()
                stub.answers.append(200)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("ETag", tag)
                self.end_headers()
                self.wfile.write(raw)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"


@pytest.fixture
def pair(tmp_path):
    """web-api (LAN) + public following it (recently played from a stub catalog); the site bundle in tmp/site."""
    servers = []
    stub = StubCatalog()
    servers.append(stub.srv)
    wcfg = vc.load_config({"web_api": {"db": str(tmp_path / "e.sqlite3"), "requests": True}})
    web = WebApi(wcfg, token=ADMIN, public_token=PUBLIC, catalog=lambda: CAT, log=lambda *a: None)
    ws = serve_web(web, "127.0.0.1:0")
    servers.append(ws)
    threading.Thread(target=ws.serve_forever, daemon=True).start()
    site = tmp_path / "site"
    (site / "covers").mkdir(parents=True)
    (site / "index.html").write_text("<h1>records</h1>")
    (site / "catalog.json").write_text('{"albums": []}')
    (site / "covers" / "jd.jpg").write_bytes(b"\xff\xd8jpeg")
    (site / ".git").mkdir()
    (site / ".git" / "config").write_text("secret")
    pcfg = vc.load_config({"urls": {"web_api": f"http://127.0.0.1:{ws.server_address[1]}", "catalog": stub.base},
                           "public": {"site_dir": str(site), "data": str(tmp_path / "pubdata"), "presence": True,
                                      "base_url": "https://records.example/"},
                           "exposure": {"cors_origins": ["https://example.github.io"]}})
    pub = Public(pcfg, public_token=PUBLIC, log=lambda *a: None)
    pub.recent_delay, pub.stub = 0.0, stub
    threading.Thread(target=pub.follow, daemon=True).start()
    ps = serve_public(pub, "127.0.0.1:0")
    servers.append(ps)
    threading.Thread(target=ps.serve_forever, daemon=True).start()
    assert wait(lambda: pub.now is not None)
    yield web, pub, f"http://127.0.0.1:{ps.server_address[1]}", site
    for s in servers:
        s.shutdown()
        s.server_close()


def play(web):
    web.publish({"v": 1, "type": "stream.changed", "source": "identifier", "data": {"live": True}})
    web.publish({"v": 1, "type": "play.started", "source": "identifier", "data": {"play_id": 7}})
    web.publish({"v": 1, "type": "track.identified", "source": "identifier",
                 "data": {"play_id": 7, "index": 0, "method": "local", "evidence": ["local"],
                          "track": {"title": "Disorder", "artist": "Joy Division", "album": "Unknown Pleasures",
                                    "record_id": JD, "side": "A", "n": "A1"}}})


def test_public_now_is_web_apis_without_the_private_fields(pair):
    web, pub, base, _ = pair
    play(web)
    assert wait(lambda: (pub.now or {}).get("playing"))
    code, h, raw = call(base, "GET", "/api/now")
    doc = json.loads(raw)
    assert code == 200 and h["Cache-Control"] == "no-store"
    assert not vc.errors("api#/$defs/public_now", doc) and "play_id" in web.snapshot() and "play_id" not in doc
    assert doc["playing"]["title"] == "Disorder"


def test_the_public_copy_is_an_allowlist_from_the_contract():
    """Only the fields public_now names go out: one added to /now later (or any web-api sends) stays private."""
    from needlestack.public.server import PUBLIC, project
    now = vc.empty_now()
    now.update(play_id=7, play_at=1.0, track={"index": 0, "at": 1.0}, silent_since=2.0, prep=True,
               secret_new_field="private")
    doc = project(now)
    assert set(doc) <= set(PUBLIC) and "secret_new_field" not in doc and "play_id" not in doc and "prep" not in doc
    assert not vc.errors("api#/$defs/public_now", doc)
    assert vc.errors("api#/$defs/public_now", {**doc, "secret_new_field": 1})     # the schema itself is closed
    assert {"play_id", "play_at", "track", "silent_since", "prep"}.isdisjoint(PUBLIC)
    assert set(PUBLIC) <= set(vc.schema("now")["properties"])                      # each is a real /now field


def test_the_public_feed_is_state_never_the_log(pair):
    web, _, base, _ = pair
    req = urllib.request.Request(base + "/api/events", headers={"Accept": "text/event-stream"})
    got = []
    with urllib.request.urlopen(req, timeout=5) as r:
        threading.Timer(0.3, lambda: play(web)).start()
        ev = None
        while not any((g.get("playing") or {}).get("title") == "Disorder" for g in got):
            line = r.readline().decode().strip()
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                assert ev == "now"
                got.append(json.loads(line[5:]))
    assert all(not vc.errors("api#/$defs/public_now", g) for g in got)


def test_requests_and_votes_go_through_to_web_api(pair):
    web, _, base, _ = pair
    play(web)
    assert wait(lambda: web.snapshot()["party"])
    code, _, raw = call(base, "POST", "/api/requests", {"record_id": JD, "artist": "Joy Division", "title": "Unknown Pleasures"},
                        {"X-Listener": "listener-0001"})
    assert code == 201 and json.loads(raw)["votes"] == 1
    code, _, raw = call(base, "POST", f"/api/requests/{JD}/vote", None, {"X-Listener": "listener-0002"})
    assert code == 200 and json.loads(raw) == {"id": JD, "votes": 2}
    assert call(base, "POST", "/api/requests", {"title": 5})[0] == 422          # checked before it leaves
    voters = {r[0] for r in web.party.db.execute("SELECT voter FROM party_votes")}
    assert voters == {"listener-0001", "listener-0002"}


def test_presence_reaches_web_api_with_the_public_token_only(pair):
    web, pub, base, _ = pair
    assert call(base, "POST", "/api/presence", {"sid": "abcd1234-0001", "ev": "start", "t": "hls"})[0] == 204
    assert wait(lambda: web.snapshot()["listeners"] == 1)
    assert wait(lambda: (pub.now or {}).get("listeners") == 1)
    web_base = pub.web
    bad = {"v": 1, "type": "play.started", "source": "public", "data": {"play_id": 9}}
    assert call(web_base, "POST", "/events", bad, {"Authorization": f"Bearer {PUBLIC}"})[0] == 403
    ok = {"v": 1, "type": "listeners.changed", "source": "public", "data": {"count": 3, "where": []}}
    assert call(web_base, "POST", "/events", ok, {"Authorization": "Bearer wrong"})[0] == 401
    assert call(web_base, "POST", "/events", ok, {"Authorization": f"Bearer {PUBLIC}"})[0] == 202


def test_only_public_operations_answer_here(pair):
    _, _, base, _ = pair
    for path in ("/api/../events", "/events", "/now", "/component/status", "/health", "/api/party"):
        assert call(base, "GET", path)[0] == 404, path
    assert call(base, "POST", "/events", {"v": 1})[0] == 404
    assert call(base, "POST", "/party", {"mode": "open"})[0] == 404
    assert call(base, "DELETE", f"/api/requests/{JD}")[0] in (404, 501)


def test_recent_rss_links_to_the_public_page(pair):
    web, pub, base, _ = pair
    pub.stub.doc = json.loads((vc.EXAMPLES / "api" / "getRecentTracks" / "response.json").read_text())
    play(web)                                        # an identification: public asks the catalog again
    assert wait(lambda: pub.recent)
    code, h, raw = call(base, "GET", "/recent.rss")
    assert code == 200 and rss_errors(raw) == [] and b"https://records.example/" in raw and b"127.0.0.1" not in raw
    assert h["Surrogate-Key"] == "site feed" and "stale-if-error=604800" in h["Surrogate-Control"]


def test_recently_played_is_read_from_the_catalog_not_the_log(pair):
    web, pub, base, _ = pair
    assert wait(lambda: pub.stub.answers)            # asked once at start
    assert pub.fetch_recent() is False and pub.stub.answers[-1] == 304     # unchanged: If-None-Match -> 304
    pub.stub.doc = json.loads((vc.EXAMPLES / "api" / "getRecentTracks" / "response.json").read_text())
    assert pub.fetch_recent() is True and pub.recent[0]["title"] == "Day of the Lords"
    code, _, raw = call(base, "GET", "/recent.rss")
    assert code == 200 and raw.index(b"Day of the Lords") < raw.index(b"Disorder")


def test_play_statistics_come_from_the_catalog_with_an_etag(pair):
    web, pub, base, _ = pair
    assert wait(lambda: pub.plays is not None)
    st, h, body = call(base, "GET", "/api/plays.json")
    assert st == 200 and h["ETag"] == '"p1"' and h["Cache-Control"] == "public, max-age=60"
    vc.validate("plays", json.loads(body))
    assert call(base, "GET", "/api/plays.json", headers={"If-None-Match": '"p1"'})[0] == 304


def test_public_starts_at_nows_seq_without_reading_old_events(pair):
    web, pub, _, _ = pair
    for _ in range(3):
        web.publish({"v": 1, "type": "listeners.changed", "source": "web-api", "data": {"count": 0, "where": []}})
    pub.seq = None
    pub.refresh()                                    # the position comes from /now, not from reading the log
    assert pub.seq == pub.now["seq"] >= 3


def test_a_new_web_api_log_moves_the_position_back(pair):
    """web-api's database was replaced: its seqs start again at 1. The position follows /now down, or the live feed
    (which sends only seqs above it) would say nothing until the new log passed the old one."""
    web, pub, _, _ = pair
    web.publish({"v": 1, "type": "listeners.changed", "source": "web-api", "data": {"count": 0, "where": []}})
    pub.seq = 10**6
    pub.refresh()
    assert pub.seq == pub.now["seq"] < 10**6


def test_cors_only_for_configured_origins(pair):
    _, _, base, _ = pair
    assert call(base, "GET", "/api/now", headers={"Origin": "https://example.github.io"})[1].get("Access-Control-Allow-Origin") == "https://example.github.io"
    assert "Access-Control-Allow-Origin" not in call(base, "GET", "/api/now", headers={"Origin": "https://evil.example"})[1]


# ---------- the site bundle ----------

def test_site_files_carry_surrogate_keys_and_revalidate(pair):
    _, _, base, _ = pair
    code, h, raw = call(base, "GET", "/")
    assert code == 200 and raw == b"<h1>records</h1>" and h["Content-Type"].startswith("text/html")
    assert h["Surrogate-Key"].split() == ["site", "shell", S.file_key("index.html")]
    assert h["Surrogate-Control"] == "max-age=86400, stale-while-revalidate=60, stale-if-error=604800"
    assert h["Cache-Control"] == "public, max-age=60"
    assert call(base, "GET", "/", headers={"If-None-Match": h["ETag"]})[0] == 304
    assert call(base, "GET", "/catalog.json")[1]["Surrogate-Key"].split()[:2] == ["site", "catalog"]


def test_a_cover_carries_its_records_key(pair):
    """Covers are named sha1(record_id)[:12]: a record's new cover keeps the name, so purge it by record."""
    import hashlib
    _, _, base, site = pair
    stem = hashlib.sha1(JD.encode()).hexdigest()[:12]
    (site / "covers" / f"{stem}.jpg").write_bytes(b"\xff\xd8jpeg")
    keys = call(base, "GET", f"/covers/{stem}.jpg")[1]["Surrogate-Key"].split()
    assert keys == ["site", "covers", f"rec-{stem}", S.file_key(f"covers/{stem}.jpg")]
    assert "rec-" not in call(base, "GET", "/covers/jd.jpg")[1]["Surrogate-Key"]      # not a catalog-named cover


def test_stale_directives_follow_the_config(tmp_path):
    assert S.surrogate_control(86400, 0, 0) == "max-age=86400"
    assert S.surrogate_control(300, 30, 0) == "max-age=300, stale-while-revalidate=30"


def test_the_bundle_never_leaks_what_is_beside_it(pair):
    _, _, base, _ = pair
    for path in ("/.git/config", "/../e.sqlite3", "/%2e%2e/e.sqlite3", "/nope.html"):
        assert call(base, "GET", path)[0] == 404, path


class Purger:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def purge(self, keys):
        if self.fail:
            raise RuntimeError("503")
        self.calls.append(list(keys))


def test_a_changed_file_purges_just_its_key(tmp_path):
    root = tmp_path / "site"
    root.mkdir()
    (root / "a.js").write_text("1")
    (root / "b.css").write_text("1")
    p = Purger()
    s = S.Site(str(root), str(tmp_path / "data"), purger=p, log=lambda *a: None)
    assert s.check() == [] and p.calls == []                       # first scan: the baseline
    (root / "a.js").write_text("22")
    os.remove(root / "b.css")
    assert sorted(s.check()) == sorted([S.file_key("a.js"), S.file_key("b.css")]) and len(p.calls) == 1
    assert s.check() == []
    s2 = S.Site(str(root), str(tmp_path / "data"), purger=p, log=lambda *a: None)   # a restart remembers
    (root / "c.html").write_text("new")
    assert s2.check() == [S.file_key("c.html")]


def test_a_failed_purge_is_retried(tmp_path):
    root = tmp_path / "site"
    root.mkdir()
    (root / "a.js").write_text("1")
    p = Purger(fail=True)
    s = S.Site(str(root), str(tmp_path / "data"), purger=p, log=lambda *a: None)
    s.check()
    (root / "a.js").write_text("2")
    assert s.check() == [] and s.purge_error
    p.fail = False
    assert s.check() == [S.file_key("a.js")] and s.purge_error is None


def test_many_changes_purge_the_whole_site(tmp_path):
    root = tmp_path / "site"
    root.mkdir()
    p = Purger()
    s = S.Site(str(root), str(tmp_path / "data"), purger=p, log=lambda *a: None)
    s.check()
    for i in range(S.MAX_KEYS + 1):
        (root / f"{i}.json").write_text("x")
    assert s.check() == ["site"]


def test_fastly_purge_is_one_call_naming_the_keys():
    seen = []

    class R:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout):
        seen.append(req)
        return R()
    S.FastlyPurger("SERVICE", "tok", opener=opener).purge(["f-1", "f-2"])
    S.FastlyPurger("SERVICE", "tok", soft=False, opener=opener).purge(["f-3"])
    soft, hard = seen
    assert soft.full_url == "https://api.fastly.com/service/SERVICE/purge" and soft.get_method() == "POST"
    assert soft.get_header("Surrogate-key") == "f-1 f-2" and soft.get_header("Fastly-key") == "tok"
    assert soft.get_header("Fastly-soft-purge") == "1" and hard.get_header("Fastly-soft-purge") is None
    with pytest.raises(SystemExit):
        S.purger_from({"kind": "fastly", "service_id": "SERVICE", "scan_s": 10, "soft": True}, {})      # no token


def test_pages_model_serves_no_files(tmp_path):
    cfg = vc.load_config({"urls": {"web_api": "http://127.0.0.1:9"}})
    pub = Public(cfg, log=lambda *a: None)
    pub.now = vc.empty_now()
    srv = serve_public(pub, "127.0.0.1:0")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert call(base, "GET", "/")[0] == 404 and call(base, "GET", "/api/now")[0] == 200
        code, _, raw = call(base, "POST", "/api/requests", {"record_id": JD, "title": "x"})
        assert code == 503 and json.loads(raw)["error"]                       # web-api down: said plainly
    finally:
        srv.shutdown()
        srv.server_close()


# ---------- listeners (moved from web-api) ----------

class Host:
    """What Listeners needs of the public component."""
    def __init__(self, **public):
        self.cfg = vc.load_config({"public": {"presence": True, **public}})
        self.events, self._now = [], {"listeners": 0, "where": []}

    def snapshot(self):
        return dict(self._now)

    def publish(self, ev):
        vc.validate("api#/$defs/event_in", ev)
        self.events.append(ev)
        if ev["type"] == "listeners.changed":
            self._now = {"listeners": ev["data"]["count"], "where": ev["data"]["where"]}


class FakeUp(io.BytesIO):
    headers = {"Content-Type": "audio/mpeg", "icy-name": "turntable", "Server": "Icecast"}

    def read1(self, n):
        return self.read(n)


def test_presence_and_relay_count_each_listener_once():
    h = Host()
    lis = L.Listeners(h, geo={"93.184.216.34": {"country": {"iso_code": "US", "names": {"en": "United States"}},
                                                "subdivisions": [{"names": {"en": "New Mexico"}}]}}, asn={},
                      icecast_password="", changed_every_s=0)
    assert lis.beat("93.184.216.34", {"sid": "abcd1234-0001", "ev": "start", "t": "hls"}) == 204
    assert lis.beat("fd00::7", {"sid": "abcd1234-0002", "ev": "hb", "t": "mp3"}) == 204
    assert h.snapshot() == {"listeners": 2, "where": [{"place": "New Mexico", "n": 1}, {"place": "home", "n": 1}]}
    with lis.lock:
        lis.streams[1] = ("abcd1234-0002", "home")
    assert lis.recount() == 2
    lis.beat("93.184.216.34", {"sid": "abcd1234-0001", "ev": "stop", "t": "hls"})
    assert h.snapshot()["listeners"] == 1
    assert all(e["source"] == "public" for e in h.events) and "93.184.216.34" not in json.dumps(h.events)


def test_presence_off_by_default():
    h = Host(presence=False)
    assert L.Listeners(h, geo={}, asn={}, icecast_password="").beat("93.184.216.34", {"sid": "abcd1234", "ev": "hb", "t": "mp3"}) == 404


def test_relay_answers_a_probe_and_streams(pair):
    _, pub, base, _ = pair
    pub.listeners.opener = lambda req, timeout: FakeUp(b"ID3" + b"x" * 5000)
    with urllib.request.urlopen(urllib.request.Request(base + "/live.mp3", headers={"Range": "bytes=0-1"}), timeout=5) as r:
        assert r.status == 206 and r.read() == b"ID"
    with urllib.request.urlopen(base + "/live.mp3?sid=abcd1234-0009", timeout=5) as r:
        assert r.headers["icy-name"] == "turntable" and "Icecast" not in (r.headers.get("Server") or "")
        assert len(r.read()) == 5003


def test_home_and_places():
    assert L.home("127.0.0.1") and L.home("fd7a:115c:a1e0::5") and L.home("fd00::5") and not L.home("93.184.216.34")


def test_the_purge_action_is_what_triggers_a_purge(tmp_path):
    """Decision 79: whoever writes the bundle runs the purge action; nothing polls by default."""
    from needlestack.component import Refused
    from needlestack.public.server import component
    root = tmp_path / "site"
    root.mkdir()
    (root / "catalog.json").write_text("{}")
    cfg = vc.load_config({"urls": {"web_api": "http://127.0.0.1:9"},
                          "public": {"site_dir": str(root), "data": str(tmp_path / "d")}})
    assert cfg["public"]["purge"]["scan_s"] == 0
    p = Purger()
    pub = Public(cfg, purger=p, log=lambda *a: None)
    pub.site.check()                                               # the check at start: the baseline
    act = component(pub).actions["purge"]
    assert act.run() == "nothing changed since the last purge" and p.calls == []
    (root / "catalog.json").write_text('{"albums": []}')
    assert act.run() == "purged 1 key(s)" and p.calls == [[S.file_key("catalog.json")]]
    p.fail = True
    (root / "catalog.json").write_text('{"albums": [1]}')
    with pytest.raises(Refused):
        act.run()
    p.fail = False
    assert act.run() == "purged 1 key(s)"                          # retried on the next trigger
    assert "purge" not in component(Public(cfg, log=lambda *a: None)).actions   # no purger, no action


def test_the_status_port_takes_the_public_token_never_the_admin_token(tmp_path, monkeypatch):
    """The internet-facing process held the install-wide admin token only to guard its own status-port actions (a
    compromise of public handed over the whole install). Its actions now take the public token it holds anyway, and
    whoever runs them sends that one: the console's Components page, `needlestack status public ...`, the
    publisher's purge."""
    import http.client
    from needlestack import cli, component as C
    from needlestack.console.components import Board
    from needlestack.public.server import status_server
    monkeypatch.setenv("NEEDLESTACK_ADMIN_TOKEN", ADMIN)
    root = tmp_path / "site"
    root.mkdir()
    cfg = vc.load_config({"urls": {"web_api": "http://127.0.0.1:9"},
                          "public": {"site_dir": str(root), "data": str(tmp_path / "d")}})
    pub = Public(cfg, public_token=PUBLIC, purger=Purger(), log=lambda *a: None)
    srv = status_server(pub, "127.0.0.1:0")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def act(tok):
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        c.request("POST", "/component/actions/purge", b"", {"Authorization": f"Bearer {tok}"} if tok else {})
        r = c.getresponse()
        return r.status, json.loads(r.read())
    try:
        assert act(ADMIN) == (401, {"error": "public token required"})
        assert act(None)[0] == 401
        assert act(PUBLIC)[0] == 200
        # the callers send the public token to public, the admin token to everyone else
        monkeypatch.setenv("NEEDLESTACK_PUBLIC_TOKEN", PUBLIC)
        assert C.action_token("public", ADMIN) == PUBLIC and C.action_token("catalog", ADMIN) == ADMIN
        assert C.action_token("public", ADMIN, env={}) is None                  # not the admin token as a fallback
        sent = []
        monkeypatch.setattr(C, "run", lambda b, a, tok, timeout=10.0: sent.append((b, a, tok)) or (200, {"message": "ok"}))
        board = Board(vc.load_config({"console": {"components": {"public": base, "catalog": "http://c:1"}}}))
        board.run("public", "purge", ADMIN)
        board.run("catalog", "restart", ADMIN)
        ccfg = vc.load_config({"console": {"components": {"public": base}}})
        cli.status(cli.parser().parse_args(["status", "public", "purge"]), ccfg, ADMIN, io.StringIO(), None)
        assert [t for *_, t in sent] == [PUBLIC, ADMIN, PUBLIC]
    finally:
        srv.shutdown()
    manifest = (Path(S.__file__).parent / "setup.toml").read_text()
    assert "NEEDLESTACK_ADMIN_TOKEN" not in manifest.split("own_env")[1].split("\n")[0]


def test_the_publisher_purges_public_with_the_public_token(monkeypatch, tmp_path):
    from needlestack.publisher import __main__ as M
    got = []
    monkeypatch.setenv("NEEDLESTACK_ADMIN_TOKEN", ADMIN)
    monkeypatch.setenv("NEEDLESTACK_PUBLIC_TOKEN", PUBLIC)
    monkeypatch.setattr(M, "http_purge", lambda url, tok: got.append((url, tok)) or "purged")

    class Stop(Exception):
        pass

    def capture(cfg, purge=None, log=None):
        purge()
        raise Stop
    monkeypatch.setattr(M, "Publisher", capture)
    f = tmp_path / "n.toml"
    f.write_text('[publisher]\npurge = "http://public:8095"\n')
    with pytest.raises(Stop):
        M.main(["--config", str(f)])
    assert got == [("http://public:8095", PUBLIC)]


# ---------- sessions, joins, the listen log, visits (decision 84) ----------
OUT = "93.184.216.34"
NM = {OUT: {"country": {"iso_code": "US", "names": {"en": "United States"}}, "subdivisions": [{"names": {"en": "New Mexico"}}],
            "city": {"names": {"en": "Silver City"}}, "location": {"latitude": 32.77, "longitude": -108.28}},
      "198.51.100.7": {"country": {"iso_code": "CA", "names": {"en": "Canada"}}, "subdivisions": [{"names": {"en": "Ontario"}}]}}


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def rig(tmp_path, clock, **public):
    h = Host(data=str(tmp_path), listen_log=True, **public)
    lines = []
    lis = L.Listeners(h, clock=clock, wall=clock, geo=NM, asn={OUT: {"autonomous_system_number": 64500,
                                                                     "autonomous_system_organization": "Example Net"}},
                      icecast_password="", log=lines.append)
    return h, lis, lines


def logged(lines, event=None):
    out = [json.loads(x) for x in lines if x.startswith("{")]
    return [x for x in out if event is None or x["event"] == event]


def test_an_outside_listener_is_news_once_after_join_s(tmp_path):
    c = Clock()
    h, lis, lines = rig(tmp_path, c)
    lis.beat(OUT, {"sid": "abcd1234-0001", "ev": "start", "t": "hls"}, "Mozilla/5.0")
    lis.beat("fd00::7", {"sid": "abcd1234-0002", "ev": "start", "t": "mp3"}, "VLC")        # home: never news
    lis.tick()
    assert [e for e in h.events if e["type"] == "listener.joined"] == []
    c.t += 21
    lis.beat(OUT, {"sid": "abcd1234-0001", "ev": "hb", "t": "hls"})
    lis.beat("fd00::7", {"sid": "abcd1234-0002", "ev": "hb", "t": "mp3"})
    lis.tick()                                                   # joined: waits batch_s for others
    c.t += 21
    lis.beat(OUT, {"sid": "abcd1234-0001", "ev": "hb", "t": "hls"})
    lis.beat("fd00::7", {"sid": "abcd1234-0002", "ev": "hb", "t": "mp3"})
    got = lis.tick()
    assert got == {"new": 1, "places": ["New Mexico"], "count": 2}
    assert [e["data"] for e in h.events if e["type"] == "listener.joined"] == [got]
    assert OUT not in json.dumps(h.events)                        # never an address in an event
    start = logged(lines, "listen_start")
    assert {x["home"] for x in start} == {True, False}
    out = next(x for x in start if not x["home"])
    assert out["ip"] == OUT and out["city"] == "Silver City" and out["org"] == "Example Net" and out["via"] == "public"
    lis.beat(OUT, {"sid": "abcd1234-0001", "ev": "stop", "t": "hls"})
    c.t += 5
    lis.tick()
    end = logged(lines, "listen_end")
    assert [x["duration_s"] for x in end] == [42.0] and end[0]["start"]      # to its last sighting


def test_the_same_network_back_within_quiet_s_isn_t_news(tmp_path):
    c = Clock()
    h, lis, _ = rig(tmp_path, c, batch_s=0)
    for sid in ("abcd1234-0001", "abcd1234-0003"):
        lis.beat(OUT, {"sid": sid, "ev": "start", "t": "hls"}, "Mozilla/5.0")
        c.t += 21
        lis.beat(OUT, {"sid": sid, "ev": "hb", "t": "hls"})
        lis.tick()
        lis.beat(OUT, {"sid": sid, "ev": "stop", "t": "hls"})
        c.t += 5
        lis.tick()
    assert len([e for e in h.events if e["type"] == "listener.joined"]) == 1
    c.t += 1801
    lis.beat(OUT, {"sid": "abcd1234-0004", "ev": "start", "t": "hls"}, "Mozilla/5.0")
    c.t += 21
    lis.beat(OUT, {"sid": "abcd1234-0004", "ev": "hb", "t": "hls"})
    lis.tick()
    assert len([e for e in h.events if e["type"] == "listener.joined"]) == 2


def test_test_clients_are_never_news(tmp_path):
    c = Clock()
    h, lis, _ = rig(tmp_path, c, batch_s=0)
    lis.beat(OUT, {"sid": "abcd1234-0001", "ev": "start", "t": "hls"}, "Mozilla/5.0 HeadlessChrome/120")
    c.t += 21
    lis.beat(OUT, {"sid": "abcd1234-0001", "ev": "hb", "t": "hls"})
    lis.tick()
    assert [e for e in h.events if e["type"] == "listener.joined"] == []


def test_a_restart_neither_pushes_again_nor_loses_the_start(tmp_path):
    c = Clock()
    h, lis, lines = rig(tmp_path, c, batch_s=0)
    lis.beat(OUT, {"sid": "abcd1234-0001", "ev": "start", "t": "hls"}, "Mozilla/5.0")
    c.t += 21
    lis.beat(OUT, {"sid": "abcd1234-0001", "ev": "hb", "t": "hls"})
    lis.tick()
    assert len(logged(lines, "listen_start")) == 1 and len(h.events) >= 1
    c.t += 10                                                     # restart: a new Listeners on the same state
    h2, lis2, lines2 = rig(tmp_path, c, batch_s=0)
    assert lis2.salt == lis.salt
    lis2.beat(OUT, {"sid": "abcd1234-0001", "ev": "hb", "t": "hls"}, "Mozilla/5.0")
    c.t += 30
    lis2.beat(OUT, {"sid": "abcd1234-0001", "ev": "hb", "t": "hls"})
    lis2.tick()
    assert logged(lines2, "listen_start") == [] and [e for e in h2.events if e["type"] == "listener.joined"] == []


def test_a_session_that_ended_while_down_is_closed_at_its_last_sighting(tmp_path):
    c = Clock()
    _, lis, _ = rig(tmp_path, c)
    lis.beat(OUT, {"sid": "abcd1234-0001", "ev": "start", "t": "hls"}, "Mozilla/5.0")
    lis.tick()
    c.t += 40
    lis.beat(OUT, {"sid": "abcd1234-0001", "ev": "hb", "t": "hls"})
    lis.tick()
    c.t += 3600                                                   # down an hour
    _, lis2, lines2 = rig(tmp_path, c)
    end = logged(lines2, "listen_end")
    assert [(x["duration_s"], x.get("recovered")) for x in end] == [(40.0, True)] and lis2.sessions == {}


def test_the_listen_log_can_go_to_a_syslog_server(tmp_path):
    c = Clock()
    sent = []
    h = Host(data=str(tmp_path), listen_log=True, listen_syslog="logs.example:514", listen_tag="vinyl-listen")
    lis = L.Listeners(h, clock=c, wall=c, geo=NM, asn={}, icecast_password="", log=lambda *a: None,
                      send_syslog=lambda target, tag, line: sent.append((target, tag, json.loads(line)["event"])))
    lis.beat(OUT, {"sid": "abcd1234-0001", "ev": "start", "t": "mp3"}, "VLC")
    lis.tick()
    assert sent == [("logs.example:514", "vinyl-listen", "listen_start")]


def test_no_listen_log_unless_asked(tmp_path):
    c = Clock()
    h = Host(data=str(tmp_path))
    lines = []
    lis = L.Listeners(h, clock=c, wall=c, geo=NM, asn={}, icecast_password="", log=lines.append)
    lis.beat(OUT, {"sid": "abcd1234-0001", "ev": "start", "t": "mp3"}, "VLC")
    lis.tick()
    assert logged(lines) == []


def test_web_api_takes_listener_joined_from_the_public_component(pair):
    web, pub, _, _ = pair
    ok = {"v": 1, "type": "listener.joined", "source": "public", "data": {"new": 1, "places": ["Ontario, CA"], "count": 1}}
    assert call(pub.web, "POST", "/events", ok, {"Authorization": f"Bearer {PUBLIC}"})[0] == 202


def test_a_visit_is_one_private_line_and_never_an_event(tmp_path):
    from needlestack.public.visits import Visits
    lines = []
    v = Visits(vc.load_config({"public": {"visits": True}}), log=lines.append, clock=Clock())
    assert v.visit(OUT, "Mozilla/5.0", {"v": "0f3c2a9e", "p": "/#rec", "r": "https://example.org/" + "x" * 400}) == 204
    assert v.visit("fd7a:115c:a1e0::5", "Mozilla/5.0", {}) == 204
    a, b = [json.loads(x) for x in lines]
    assert (a["event"], a["ip"], a["visitor"], a["path"], a["tailnet"], a["home"]) == ("visit", OUT, "0f3c2a9e", "/#rec", False, False)
    assert len(a["referrer"]) == 300 and b["tailnet"] and b["home"]
    for _ in range(30):
        v.visit("198.51.100.9", "x", {})
    assert len(lines) == 2 + 20                                    # a flood is cut at 20 a minute per address
    assert Visits(vc.load_config({}), log=lines.append).visit(OUT, "x", {}) == 404       # off by default


def test_visits_and_live_files_over_http(tmp_path):
    wcfg = vc.load_config({"web_api": {"db": str(tmp_path / "e.sqlite3")}})
    web = WebApi(wcfg, token=ADMIN, public_token=PUBLIC, catalog=lambda: CAT, log=lambda *a: None)
    ws = serve_web(web, "127.0.0.1:0")
    threading.Thread(target=ws.serve_forever, daemon=True).start()
    lines = []
    pcfg = vc.load_config({"urls": {"web_api": f"http://127.0.0.1:{ws.server_address[1]}"},
                           "public": {"data": str(tmp_path / "pub"), "visits": True}})
    pub = Public(pcfg, public_token=PUBLIC, log=lines.append)
    ps = serve_public(pub, "127.0.0.1:0")
    threading.Thread(target=ps.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{ps.server_address[1]}"
    try:
        assert call(base, "POST", "/api/visit", {"v": "0f3c2a9e", "p": "/", "r": ""})[0] == 204
        assert any('"event": "visit"' in x for x in lines)
        assert call(base, "POST", "/api/visit", {"ip": "1.2.3.4"})[0] == 422
        assert call(base, "GET", "/api/plays.json")[0] == 503          # not read from a catalog yet
    finally:
        for s in (ws, ps):
            s.shutdown()
            s.server_close()
