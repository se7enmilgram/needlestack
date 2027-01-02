"""The console (decision 45): only contract operations, local-only, logged-in, CSRF-protected."""
import contextlib
import http.client
import io
import json
import re
import threading
import urllib.parse
from pathlib import Path

import pytest

import needlestack.contracts as vc
from needlestack import cli
from needlestack.console import parts as P, server as S
from needlestack.console.client import Api
from needlestack.console.guard import Backoff, Guard, Sessions
import needlestack.webapi.console as W
import needlestack.archive.sessions_console as SC

EX = vc.EXAMPLES
OPS = {o["id"]: o for o in vc.operations()}
CLI_FOR = {"setParty": "party", "fillRequest": "fill", "dropRequest": "drop", 
           "answerReview": "review", "lookupRecord": "lookup", "setCover": "cover", "setLengths": "lengths", "addRecord": "add", "updateRecord": "edit", "deleteRecord": "remove", **{o: "intake" for o in ("updateIntake", "fileIntake", "mergeIntake", "dismissIntake", "rotateIntakeItem", "readIntakeItem", "splitIntakeItem", "retryIntakePhoto")},
           "hostRequest": "request", "shareSession": "session", "unshareSession": "session", "startSession": "session", "stopSession": "session", "deleteSession": "session",
           "pinTake": "take", "unpinTake": "take", "deleteTake": "take", "saveTakeSession": "take", "fileTake": "take", "unfileTake": "take", "restorePlay": "restore", "labelPlay": "label", "joinPlays": "join", "rejectPlay": "discard"}


# ---------- the console only speaks the contract ----------

def test_every_action_is_one_admin_operation_with_a_cli_command():
    cmds = set(cli.parser()._subparsers._group_actions[0].choices)
    for pat, (op_id, *_rest) in P.routes("ACTIONS").items():
        assert OPS[op_id]["access"] == "admin", op_id
        assert CLI_FOR[op_id] in cmds, f"{op_id}: the console can't do what the CLI can't"
        path = re.sub(r"\(\?P<(\w+)>[^)]*\)", r"{\1}", pat)
        assert OPS[op_id]["path"].replace("{id}", "{id}") in (path, path.replace("/drop", ""), path.replace("/delete", "")), (op_id, path)


def test_views_are_reads():
    for op_id in P.routes("VIEWS").values():
        assert OPS[op_id]["method"] == "GET" and (OPS[op_id]["access"] in ("lan", "public") or OPS[op_id]["component"] == "sessions")
    for op_id in P.routes("DOWNLOADS").values():
        assert OPS[op_id]["method"] == "GET" and OPS[op_id]["response"] is None


def test_api_refuses_unknown_operations_and_invalid_bodies():
    api = Api({"web_api": "http://x"}, "t", call=lambda *a, **k: (200, None))
    with pytest.raises(KeyError):
        api("rebootEverything")
    with pytest.raises(vc.ContractError):
        api("fillRequest", {"how": "automatic"}, id="r1")


# ---------- guard ----------

def test_guard_allowlist_proxies_and_funnel():
    g = Guard(["198.51.100.0/24", "192.0.2.0/24"], ["127.0.0.1/32"])
    assert g.client("198.51.100.7", {}) == "198.51.100.7"
    assert g.client("203.0.113.20", {}) is None                       # the guest network isn't listed
    assert g.client("::ffff:198.51.100.7", {}) == "198.51.100.7"
    assert g.client("198.51.100.7", {"X-Forwarded-For": "198.51.100.8"}) is None        # forwarded, not by our proxy
    assert g.client("127.0.0.1", {"X-Forwarded-For": "192.0.2.2"}) == "192.0.2.2"
    assert g.client("127.0.0.1", {"X-Forwarded-For": "233.252.0.9"}) is None      # proxy, but a public client
    assert g.client("127.0.0.1", {"Tailscale-Funnel-Request": "?1", "X-Forwarded-For": "192.0.2.2"}) is None


def test_named_ranges():
    from needlestack.console.guard import NAMED
    g = Guard(["loopback", "private"])
    v4 = NAMED["private"][:3]
    assert [n.prefixlen for n in v4] == [8, 12, 16] and all(n.is_private for n in NAMED["private"])
    import ipaddress
    assert g.client(str(ipaddress.IPv4Address((10 << 24) + 5)), {})          # an address in the first block
    assert g.client("127.0.0.1", {}) and g.client("::1", {}) and g.client("fd12::1", {})
    assert g.client("198.51.100.7", {}) is None and g.client("172.32.0.1", {}) is None
    assert vc.load_config({})["console"]["allow"] == ["loopback", "private"]


def test_sessions_survive_a_restart_slide_and_keep_only_hashes(tmp_path):
    import os
    now = [1000.0]
    f = tmp_path / "sessions.json"
    s = Sessions(hours=1, clock=lambda: now[0], path=f)
    sid = s.create()
    assert sid not in f.read_text() and oct(os.stat(f).st_mode & 0o777) == "0o600"   # a hash on disk, not the cookie
    again = Sessions(hours=1, clock=lambda: now[0], path=f)                          # a restart
    assert again.get(sid) and not again.get(sid).get("renew")
    now[0] += 2000                                                                   # past half its life: renewed
    assert again.get(sid).pop("renew") is True
    now[0] += 3000                                                                   # 5000 s after login, 3000 after use
    assert Sessions(hours=1, clock=lambda: now[0], path=f).get(sid)
    again.drop(sid)
    assert Sessions(hours=1, clock=lambda: now[0], path=f).get(sid) is None          # logged out stays out
    f.write_text("not json")
    assert Sessions(hours=1, path=f).get(sid) is None                                # a bad file: nobody logged in


def test_sessions_and_backoff_are_safe_across_request_threads(tmp_path):
    """Each console request is a thread: Sessions wrote one shared temp file unlocked (a second writer's replace
    found it gone) and Backoff read a count, then wrote it back (parallel wrong tries were lost)."""
    import threading
    import time as _t

    def slow():                                   # a thread switch between reading and writing
        _t.sleep(0.0005)
        return 1000.0
    s = Sessions(hours=1, clock=slow, path=tmp_path / "sessions.json")
    b = Backoff(limit=10 ** 6, lock_s=10 ** 6, clock=slow)
    errors = []

    def work():
        try:
            for _ in range(40):
                s.drop(s.create())
                b.fail("net")
        except Exception as e:                    # noqa: BLE001 - any failure is the finding
            errors.append(e)
    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and b._f["net"][0] == 8 * 40


def test_sessions_expire_and_backoff_locks():
    now = [1000.0]
    s = Sessions(hours=1, clock=lambda: now[0])
    sid = s.create()
    assert s.get(sid) and Sessions.csrf_ok(s.get(sid), s.get(sid)["csrf"]) and not Sessions.csrf_ok(s.get(sid), "x")
    now[0] += 3601
    assert s.get(sid) is None
    t = [0.0]
    b = Backoff(limit=2, lock_s=60, clock=lambda: t[0])
    b.fail("a"); b.fail("a")
    assert b.blocked("a") and not b.blocked("b")
    t[0] = 61
    assert not b.blocked("a")


# ---------- end to end over HTTP, components faked from the contract fixtures ----------

def fixture(*parts):
    return json.loads((EX.joinpath(*parts)).read_text())


class FakeComponents:
    def __init__(self):
        self.calls, self.fill_status = [], 200
        self.now = fixture("now", "party.json")
        self.now["requests"][1]["artist"] = "<script>alert(1)</script>"
        self.sessions = fixture("api", "listSessions", "response.json")
        self.sessions["sessions"][1]["chapters"][1]["title"] = "<b>Galaxy</b>"
        jd = fixture("api", "getRecord", "response.json")
        jd["tracks"] = [{"n": "A1", "title": "Disorder", "len": 209.4, "heard": True},
                        {"n": "A2", "title": "Day of the Lords", "len": 288.0, "heard": True},
                        {"n": "A3", "title": "Candidate", "heard": False},
                        {"n": "B1", "title": "Shadowplay", "len": 233.1, "heard": False}]
        self.records = {jd["id"]: jd}
        self.incoming = fixture("api", "listIncoming", "response.json")
        self.incoming["takes"][1]["take"] = "418"                  # the unnamed play q-21 on Review has a recording
        self.incoming["takes"][1].pop("saving")

    def __call__(self, base, method, path, body=None, token=None, timeout=20):
        self.calls.append((method, path, body, token))
        if path == "/review" and method == "GET":
            return 200, {"items": []}                              # Review's questions: none (test_console_review has some)
        if path.startswith("/plays?"):
            return 200, fixture("api", "listPlays", "response.record.json")
        if path.startswith("/takes?"):
            return 200, fixture("api", "listTakes", "response.json")
        if path == "/incoming":
            return 200, self.incoming
        if path.startswith("/takes/") and path.endswith("/session"):
            return 202, fixture("api", "saveTakeSession", "response.json")
        if path.startswith("/takes/") and path.endswith("/file"):
            return 200, fixture("api", "fileTake", "response.json")
        if path.startswith("/takes/"):
            op = "pinTake" if method == "POST" else "unpinTake" if path.endswith("/pin") else "deleteTake"
            return 200, fixture("api", op, "response.json")
        if path.startswith("/plays/") and path.endswith("/reject"):
            return 200, fixture("api", "rejectPlay", "response.json")
        if path.startswith("/plays/") and path.endswith("/join"):
            return 200, fixture("api", "joinPlays", "response.json")
        if path.startswith("/plays/") and path.endswith("/label"):
            return 200, fixture("api", "labelPlay", "response.json")
        if path.startswith("/plays/") and path.endswith("/restore"):
            return 200, fixture("api", "restorePlay", "response.json")
        if path == "/now":
            return 200, self.now
        if path == "/catalog.json":
            return 200, fixture("api", "getCatalog", "response.json")
        if path.startswith("/records/") and method == "DELETE":
            return 200, {"record_id": urllib.parse.unquote(path.split("/")[2]), "artist": "Joy Division", "title": "Unknown Pleasures"}
        if path.startswith("/records/"):
            rid = urllib.parse.unquote(path.split("/")[2])
            return (200, self.records[rid]) if rid in self.records else (404, {"error": "no such record"})
        if path.endswith("/fill"):
            return (self.fill_status, {"id": path.split("/")[2], "reason": "from_archive" if body["how"] == "archive" else "played"}
                    if self.fill_status == 200 else {"error": "no archived take"})
        if path == "/party/requests":
            return 201, {"id": body["record_id"], "artist": "Joy Division", "title": "Unknown Pleasures",
                         "record_id": body["record_id"], "at": 1765400090.0, "votes": 1}
        if path == "/party":
            return 200, {"active": True, "mode": body.get("mode", "auto"), **({"prep": body["prep"]} if "prep" in body else {})}
        if path == "/sessions" and method == "GET":
            return 200, self.sessions
        if path == "/sessions" and method == "POST":
            return 201, fixture("api", "startSession", "response.json")
        if path == "/sessions/current/stop":
            return 200, fixture("api", "stopSession", "response.json")
        if method == "DELETE":
            return 200, fixture("api", "deleteSession", "response.json")
        return 200, {"id": path.split("/")[2], "reason": "dropped"}


# every component with a console part, configured (decision 111: only configured components appear)
ALL_URLS = {"web_api": "http://web-api:8080", "catalog": "http://catalog:8081", "intake": "http://intake:8085",
            "sessions": "http://sessions:8083", "archive": "http://archive:8089", "prints": "http://prints:8087",
            "public": "http://public:8095"}


@pytest.fixture
def console(tmp_path):
    with rig(tmp_path) as c:
        yield c


@contextlib.contextmanager
def rig(tmp_path, urls=None, tweak=None, **raw):
    """A console over faked components: every part configured, or only `urls`; tweak(cfg) before it starts."""
    fake = FakeComponents()
    cfg = vc.load_config({"console": {"allow": ["127.0.0.0/8"], "plan_file": str(tmp_path / "plan.json")},
                          "urls": ALL_URLS if urls is None else urls, **raw})
    if tweak:
        tweak(cfg)
    con = S.Console(cfg, Api(cfg["urls"], "admin-tok", call=fake), "open sesame")
    con.board._probe_all = lambda t: {n: {"heartbeat": False, "ms": 0, "status": None, "error": "faked"} for n in t}
    srv = S.serve(con, "127.0.0.1:0")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]

    class C:
        cookie = None
        server_port = port

        def req(self, method, path, form=None, headers=None):
            h = dict(headers or {})
            if self.cookie:
                h["Cookie"] = self.cookie
            body = urllib.parse.urlencode(form) if form is not None else None
            if body is not None:
                h["Content-Type"] = "application/x-www-form-urlencoded"
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request(method, path, body, h)
            r = c.getresponse()
            return r.status, dict(r.getheaders()), r.read().decode()

        def login(self):
            st, h, _ = self.req("POST", "/login", {"passphrase": "open sesame"})
            assert st == 303
            self.cookie = h["Set-Cookie"].split(";")[0]
            return h

        def csrf(self):
            _, _, body = self.req("GET", "/components")          # every console has it
            return re.search(r'name="csrf" value="([^"]+)"', body).group(1)
    c = C()
    c.fake, c.con = fake, con
    try:
        yield c
    finally:
        srv.shutdown()


def test_nothing_without_logging_in(console):
    st, h, _ = console.req("GET", "/requests")
    assert st == 303 and h["Location"] == "/login"
    st, _, _ = console.req("POST", "/requests/r1/drop", {"csrf": "x"})
    assert st == 303 and console.fake.calls == []


def test_login_cookie_and_backoff(console):
    st, _, body = console.req("POST", "/login", {"passphrase": "nope"})
    assert st == 401 and "not it" in body
    h = console.login()
    assert "HttpOnly" in h["Set-Cookie"] and "SameSite=Strict" in h["Set-Cookie"]
    console.cookie = None
    for _ in range(5):
        console.req("POST", "/login", {"passphrase": "nope"})
    st, _, _ = console.req("POST", "/login", {"passphrase": "open sesame"})
    assert st == 429                                              # even the right one, while locked


def test_the_cookie_is_secure_behind_a_trusted_https_proxy(tmp_path):
    with rig(tmp_path, console={"allow": ["127.0.0.0/8"], "trusted_proxies": ["127.0.0.0/8"],
                                "plan_file": str(tmp_path / "plan.json")}) as c:
        h = c.login()
        assert "Secure" not in h["Set-Cookie"]                    # plain HTTP: a Secure cookie would never come back
        st, h, _ = c.req("POST", "/login", {"passphrase": "open sesame"},
                         {"X-Forwarded-Proto": "https", "X-Forwarded-For": "127.0.0.9"})
        assert st == 303 and h["Set-Cookie"].endswith("; Secure")
    g = Guard(["private"], ["198.51.100.0/24"])
    assert g.https("198.51.100.1", {"X-Forwarded-Proto": "https"})
    assert not g.https("203.0.113.5", {"X-Forwarded-Proto": "https"})   # not our proxy: not believed
    assert not g.https("198.51.100.1", {"X-Forwarded-Proto": "http"})


def test_a_rebinding_name_is_refused_before_the_login(console):
    """DNS rebinding: a page at rebind.evil.example points its name at the console's address, logs in (the browser
    is on the allow list) and reads /components, CSRF token included. The console answers only names no outsider
    can point here, and says which key lets a name in."""
    for path in ("/login", "/components", "/health"):
        st, _, body = console.req("GET", path, headers={"Host": "rebind.evil.example:8090"})
        assert st == 403 and "[http] allowed_hosts" in body and "rebind.evil.example" in body, path
    st, h, _ = console.req("POST", "/login", {"passphrase": "open sesame"}, {"Host": "rebind.evil.example"})
    assert st == 403 and "Set-Cookie" not in h
    console.login()
    st, _, body = console.req("GET", "/components", headers={"Host": "rebind.evil.example"})
    assert st == 403 and 'name="csrf"' not in body
    for ok in ("127.0.0.1:8090", "[::1]:8090", "turntable", "turntable.local", "console.lan", "web-api:8080"):
        st, _, _ = console.req("GET", "/components", headers={"Host": ok})
        assert st == 200, ok


def test_a_proxied_name_is_answered_once_listed(tmp_path):
    cons = {"allow": ["127.0.0.0/8"], "trusted_proxies": ["127.0.0.0/8"], "plan_file": str(tmp_path / "plan.json")}
    with rig(tmp_path, console=cons) as c:
        st, _, _ = c.req("GET", "/login", headers={"Host": "console.example.org"})
        assert st == 403
        # a proxy that sends its upstream's address as Host: the name it was asked for still counts
        st, _, _ = c.req("GET", "/login", headers={"Host": "127.0.0.1:8090", "X-Forwarded-Host": "console.example.org",
                                                    "X-Forwarded-For": "127.0.0.9"})
        assert st == 403
    with rig(tmp_path, console=cons, http={"allowed_hosts": ["console.example.org"]}) as c:
        for h in ({"Host": "console.example.org"},
                  {"Host": "127.0.0.1:8090", "X-Forwarded-Host": "console.example.org", "X-Forwarded-For": "127.0.0.9"}):
            st, _, _ = c.req("GET", "/login", headers=h)
            assert st == 200, h
    # X-Forwarded-Host from a peer that isn't a trusted proxy is not believed (nor needed: Host is checked)
    g = Guard(["private"], ["198.51.100.0/24"])
    assert g.trusted("198.51.100.1") and not g.trusted("203.0.113.5")


def test_login_backoff_counts_an_ipv6_64_as_one(tmp_path):
    with rig(tmp_path, console={"allow": ["::/0"], "trusted_proxies": ["127.0.0.0/8"],
                                "plan_file": str(tmp_path / "plan.json")}) as c:
        for i in range(5):                                        # five addresses, one /64
            c.req("POST", "/login", {"passphrase": "nope"}, {"X-Forwarded-For": f"2001:db8:1:2::{i + 1:x}"})
        st, _, _ = c.req("POST", "/login", {"passphrase": "open sesame"}, {"X-Forwarded-For": "2001:db8:1:2::99"})
        assert st == 429
        st, _, _ = c.req("POST", "/login", {"passphrase": "open sesame"}, {"X-Forwarded-For": "2001:db8:1:3::1"})
        assert st == 303                                          # another network isn't locked out


def test_requests_page_shows_the_queue_escaped(console):
    console.login()
    st, h, body = console.req("GET", "/requests")
    assert st == 200 and "Unknown Pleasures" in body and "Play from archive" not in body   # on hold: no playback yet
    assert "<script>alert(1)</script>" not in body and "&lt;script&gt;" in body
    assert "frame-ancestors 'none'" in h["Content-Security-Policy"] and h["Cache-Control"] == "no-store"
    st, _, frag = console.req("GET", "/requests.live")
    assert st == 200 and "<html" not in frag and "Unknown Pleasures" in frag


def test_fill_from_archive_calls_the_operation_with_the_admin_token(console):
    console.login()
    tok = console.csrf()
    st, h, _ = console.req("POST", "/requests/r2/fill", {"csrf": tok, "how": "archive"})
    assert st == 303 and "from%20the%20archive" in h["Location"]   # the route stays for when playback exists
    assert ("POST", "/requests/r2/fill", {"how": "archive"}, "admin-tok") in console.fake.calls


def test_no_archived_take_is_explained(console):
    console.login()
    console.fake.fill_status = 409
    st, h, _ = console.req("POST", "/requests/r2/fill", {"csrf": console.csrf(), "how": "archive"})
    assert "err=1" in h["Location"] and "No%20archived%20recording" in h["Location"]


def test_csrf_and_origin(console):
    console.login()
    st, _, _ = console.req("POST", "/requests/r2/drop", {"csrf": "forged"})
    assert st == 403
    st, _, _ = console.req("POST", "/requests/r2/drop", {"csrf": console.csrf()}, {"Origin": "http://evil.example"})
    assert st == 403
    st, _, _ = console.req("POST", "/requests/r2/drop", {"csrf": console.csrf()},
                           {"Origin": "null", "Sec-Fetch-Site": "cross-site"})
    assert st == 403
    assert not any(p.endswith("/r2") for _, p, *_ in console.fake.calls)


def test_a_real_browser_login_passes_the_origin_check(console):
    # what a browser sends for a same-site form POST (regression: Referrer-Policy no-referrer made browsers send
    # Origin: null, and every login from a real browser was refused)
    st, h, _ = console.req("POST", "/login", {"passphrase": "open sesame"},
                           {"Origin": "null", "Sec-Fetch-Site": "same-origin"})
    assert st == 303 and "ns_console=" in h.get("Set-Cookie", "")
    st, h, _ = console.req("GET", "/login")
    assert h.get("Referrer-Policy") == "same-origin"


def test_an_invalid_form_never_reaches_a_component(console):
    console.login()
    st, h, _ = console.req("POST", "/party", {"csrf": console.csrf(), "mode": "always"})
    assert "err=1" in h["Location"] and not any(m == "POST" for m, *_ in console.fake.calls)


def test_outside_the_allowlist_it_is_not_there(console):
    console.con.guard = Guard(["198.51.100.0/24"])
    st, _, body = console.req("GET", "/login")
    assert st == 404 and "console" not in body.lower()
    console.con.guard = Guard(["127.0.0.0/8"])
    st, _, _ = console.req("GET", "/login", headers={"X-Forwarded-For": "198.51.100.2"})
    assert st == 404                                              # forwarded without a trusted proxy


def test_times_are_shown_in_the_site_timezone():
    from needlestack.console import pages
    now = {"party": True, "requests_mode": "auto", "party_ends": 1765400000, "requests": []}   # 20:53:20 UTC
    assert "ends 20:53" in W.requests_live(now, "c")
    assert "ends 13:53" in W.requests_live(now, "c", "America/Denver")


def test_sessions_page_shows_the_recording_and_the_finished_ones_escaped(console):
    console.login()
    st, _, body = console.req("GET", "/sessions")
    assert st == 200 and "Stop session" in body and "Saturday night" in body and "/sessions.live" in body
    assert "&lt;b&gt;Galaxy&lt;/b&gt;" in body and "<b>Galaxy</b>" not in body
    assert 'href="/sessions/20261219-201500/audio"' in body and 'href="/sessions/20261219-201500/cue"' in body
    get = [c for c in console.fake.calls if c[1] == "/sessions"][-1]
    assert get[0] == "GET" and get[3] == "admin-tok"                       # an admin read: the token goes along
    console.fake.sessions = {"recording": None, "sessions": []}
    st, _, body = console.req("GET", "/sessions")
    assert "Start recording" in body and "/sessions.live" not in body and "No finished sessions" in body


def test_start_stop_and_delete_session_from_the_console(console):
    console.login()
    tok = console.csrf()
    st, h, _ = console.req("POST", "/sessions", {"csrf": tok, "title": "  Friday  "})
    assert st == 303 and "Recording" in urllib.parse.unquote(h["Location"])
    assert console.fake.calls[-1][:3] == ("POST", "/sessions", {"title": "Friday"})
    console.req("POST", "/sessions", {"csrf": tok, "title": ""})
    assert console.fake.calls[-1][:3] == ("POST", "/sessions", {})
    console.req("POST", "/sessions/current/stop", {"csrf": tok})
    assert console.fake.calls[-1][:2] == ("POST", "/sessions/current/stop")
    console.req("POST", "/sessions/20261219-201500/delete", {"csrf": tok})
    assert console.fake.calls[-1][:2] == ("DELETE", "/sessions/20261219-201500")
    n = len(console.fake.calls)
    assert console.req("POST", "/sessions/../../x/delete", {"csrf": tok})[0] == 404 and len(console.fake.calls) == n


def test_session_downloads_stream_through_with_the_token(console, monkeypatch):
    seen = []

    class Resp(io.BytesIO):
        status = 200
        headers = {"Content-Type": "audio/mpeg", "Content-Length": "6", "Content-Disposition": "attachment; filename*=UTF-8''Sat.mp3"}

    def fake_open(req):
        seen.append((req.full_url, req.get_header("Authorization")))
        return Resp(b"ID3abc")
    monkeypatch.setattr(Api, "_open", staticmethod(fake_open))
    assert console.req("GET", "/sessions/20261219-201500/audio")[0] == 303      # not logged in: to the login page
    assert not seen
    console.login()
    st, h, body = console.req("GET", "/sessions/20261219-201500/audio")
    assert st == 200 and body == "ID3abc" and h["Content-Type"] == "audio/mpeg" and "Sat.mp3" in h["Content-Disposition"]
    assert seen == [("http://sessions:8083/sessions/20261219-201500/audio", "Bearer admin-tok")]
    assert console.req("GET", "/sessions/nope/audio")[0] == 404


def test_side_times_from_track_lengths():
    from needlestack.console import pages
    lp = [{"n": "A1", "len": 200}, {"n": "A2", "len": 190.4}, {"n": "B1", "len": 300}, {"n": "B2"}]
    assert pages.side_times(lp) == [("A", 390.4, True), ("B", 300.0, False)]
    assert pages.side_times([{"n": "A", "len": 181}, {"n": "B", "len": 175}]) == [("A", 181.0, True), ("B", 175.0, True)]
    assert pages.side_times([{"n": "1-1", "len": 60}, {"n": "1-2", "len": 60}, {"n": "2-1", "len": 90}]) == \
        [("disc 1", 120.0, True), ("disc 2", 90.0, True)]
    assert pages.side_times([{"n": "1", "len": 100}, {"n": "2", "len": 50}]) == [("total", 150.0, True)]
    assert pages.side_times([{"n": "AA 1"}, {"n": "AA 2"}]) == [("AA", None, False)]
    line = pages.sides_line(pages.side_times(lp) + [("C", None, False)])
    assert "side A 6:30" in line and "side B 5:00+" in line and "side C ?" in line


def test_requests_show_each_sides_time_and_the_catalog_is_asked_once(console):
    rec = fixture("api", "getRecord", "response.json")
    rec["tracks"] = [{"n": "A1", "title": "One", "len": 250, "heard": False}, {"n": "B1", "title": "Two", "len": 245, "heard": False}]
    asked = []
    orig = console.fake.__call__

    def call(base, method, path, body=None, token=None, timeout=20):
        if path.startswith("/records/") and method == "DELETE":
            return 200, {"record_id": urllib.parse.unquote(path.split("/")[2]), "artist": "Joy Division", "title": "Unknown Pleasures"}
        if path.startswith("/records/"):
            asked.append(path)
            return 200, rec
        return orig(base, method, path, body, token, timeout)
    console.con.api._call = call
    console.login()
    _, _, body = console.req("GET", "/requests")
    assert body.count("side A 4:10") == 1 and "side B 4:05" in body
    n = len(asked)
    assert asked == ["/records/rg%3A0d78f9b4-0000-4000-8000-000000000001"]    # the one request naming a record
    console.req("GET", "/requests.live")
    assert len(asked) == n                                                    # cached between refreshes


def test_where_a_record_is_shelved_reads_like_the_public_page():
    from needlestack.console import pages
    albums = [{"id": "a", "title": "Left", "shelf": "Post-punk", "shelf_pos": 1},
              {"id": "b", "title": "Mid <b>", "shelf": "Post-punk", "shelf_pos": 2},
              {"id": "c", "title": "Right", "shelf": "Post-punk", "shelf_pos": 3},
              {"id": "d", "title": "Alone", "shelf": "45s crate", "shelf_pos": 1},
              {"id": "e", "title": "Loose", "shelf": None, "shelf_pos": None}]
    by = {a["id"]: a for a in albums}
    assert pages.where(by["b"], albums) == "Post-punk · between <i>Left</i> and <i>Right</i>"
    assert pages.where(by["a"], albums) == "Post-punk · before <i>Mid &lt;b&gt;</i> (start of shelf)"
    assert pages.where(by["c"], albums) == "Post-punk · after <i>Mid &lt;b&gt;</i> (end of shelf)"
    assert pages.where(by["d"], albums) == "45s crate"
    assert pages.where(by["e"], albums) is None and pages.where(None, albums) is None


def test_requests_say_where_each_record_is_shelved_and_the_catalog_is_read_once(console):
    cat = fixture("api", "getCatalog", "response.json")
    asked = []
    orig = console.fake.__call__

    def call(base, method, path, body=None, token=None, timeout=20):
        if path == "/catalog.json":
            asked.append(path)
            return 200, cat
        return orig(base, method, path, body, token, timeout)
    console.con.api._call = call
    console.login()
    _, _, body = console.req("GET", "/requests")
    assert "📍 Post-punk" in body                                   # the fixture's one shelved, requested record
    console.req("GET", "/requests.live")
    assert asked == ["/catalog.json"]                                 # cached between refreshes


def test_on_deck_is_shown_above_the_queue_and_can_be_taken_back():
    from datetime import datetime, timezone
    from needlestack.console import pages
    now = vc.examples("now")["on-deck"]
    html = W.requests_live(now, "c", "UTC", where={"r2": "Post-punk"})
    since = datetime.fromtimestamp(now["on_deck"]["at"], timezone.utc).strftime("%H:%M")
    assert "On deck:</b> Joy Division – Unknown Pleasures" in html and f"since {since}" in html
    assert html.index("On deck") < html.index("Stayin")                      # above the queue
    assert "📍 Post-punk" in html and "Not putting it on" in html
    assert "Play from archive" not in html                                    # on hold until archive playback exists
    assert "ll put it on" in html


# ---------- the set planner (console-local, private) ----------

JD = "rg:0d78f9b4-0000-4000-8000-000000000001"


def test_plan_timing_full_partial_and_untimed_tracks():
    from needlestack.webapi.planner import plan_items
    tracks = {"x:1": [{"n": "A1", "title": "a", "len": 200}, {"n": "A2", "title": "b"}, {"n": "A3", "title": "c", "len": 100},
                      {"n": "B1", "title": "d", "len": 300}, {"n": "B2", "title": "e", "len": 10}]}
    items = [{"request_id": "r1", "record_id": "x:1", "side": "A", "from": "A1", "to": "A3", "artist": "X", "title": "Y"},
             {"request_id": "r2", "record_id": "x:1", "side": "B", "from": "B1", "to": "B1", "artist": "X", "title": "Y"}]
    p = plan_items(items, tracks, 1000, changeover_s=60)
    a, b = p["items"]
    assert [r["at"] for r in a["rows"]] == [1000, 1200, 1380] and [r["est"] for r in a["rows"]] == [False, True, False]
    assert a["total"] == 480 and a["est"] == 1 and a["end"] == 1480
    assert b["start"] == 1540 and b["total"] == 300 and [r["n"] for r in b["rows"]] == ["B1"]      # partial side
    assert p["total"] == 840 and p["end"] == 1840 and p["tracks"] == 4 and p["est"] == 1


def test_a_range_never_crosses_sides_or_runs_backwards():
    from needlestack.webapi.planner import side_of, span
    ts = [{"n": "A1"}, {"n": "A2"}, {"n": "B1"}, {"n": "1-1"}]
    assert [t["n"] for t in span(ts, "A", "A1", "A2")] == ["A1", "A2"]
    assert span(ts, "A", "A1", "B1") is None and span(ts, "A", "A2", "A1") is None and span(ts, "B", "A1", "A1") is None
    assert (side_of("AA 2"), side_of("1-3"), side_of("7")) == ("AA", "disc 1", "total")


def test_plan_store_orders_edits_in_place_prunes_and_persists(tmp_path):
    from needlestack.webapi.planner import PlanStore
    s = PlanStore(tmp_path / "p.json")
    for r in ("a", "b", "c"):
        s.put({"request_id": r, "side": "A", "from": "A1", "to": "A1"})
    s.put({"request_id": "a", "side": "B", "from": "B1", "to": "B2"})            # Edit keeps its place
    assert [x["request_id"] for x in s.items()] == ["a", "b", "c"] and s.items()[0]["side"] == "B"
    s.move("c", -1)
    s.move("a", -1)                                                              # already first: stays
    assert [x["request_id"] for x in s.items()] == ["a", "c", "b"]
    assert s.prune({"a", "b"}) == ["c"]
    assert [x["request_id"] for x in PlanStore(tmp_path / "p.json").items()] == ["a", "b"]   # survives a restart
    s.clear()
    assert PlanStore(tmp_path / "p.json").items() == [] and PlanStore("").items() == []


def _plan(console, **form):
    return console.req("POST", "/plan/add", {"csrf": console.csrf(), "request_id": "r2", "side": "A", "from": "A1", "to": "A2", **form})


def test_planning_moves_a_request_to_the_planned_column_and_never_writes_to_a_component(console):
    console.login()
    _, _, body = console.req("GET", "/requests")
    assert "Plan songs…" in body and 'action="/plan/add"' in body and "data-len=" in body
    assert "Nothing planned" in body
    st, h, _ = _plan(console)
    assert st == 303 and "Planned" in urllib.parse.unquote(h["Location"]) and "err=1" not in h["Location"]
    _, _, frag = console.req("GET", "/requests.live")
    queue, planned = frag.split('<div class="cols">')[1].split("<h3>Planned")
    assert "Unknown Pleasures" not in queue and "Stayin" in queue                  # out of the queue …
    assert "Unknown Pleasures" in planned and "Disorder" in planned and "Day of the Lords" in planned   # … into the plan
    assert "Candidate" not in planned.split("<details>")[0] and "total 8:17" in planned                 # 209.4 + 288
    assert "I&#x27;ll put these on" in planned
    assert all(m == "GET" for m, *_ in console.fake.calls)                       # planning is console-only
    assert {p for _, p, *_ in console.fake.calls} <= {"/now", "/catalog.json", "/review", "/incoming", f"/records/{urllib.parse.quote(JD, safe='')}"}


def test_untimed_tracks_count_three_minutes(console):
    console.login()
    _plan(console, to="A3")
    _, _, frag = console.req("GET", "/requests.live")
    planned = frag.split("<h3>Planned")[1]
    assert "≈11:17" in planned and "1 at 3:00" in planned and "≈3:00" in planned    # 497.4 + 180


def test_a_range_across_sides_or_for_a_request_not_waiting_is_refused(console):
    console.login()
    st, h, _ = _plan(console, to="B1")
    assert "err=1" in h["Location"] and "never%20crosses%20sides" in h["Location"]
    st, h, _ = _plan(console, request_id="r9")
    assert "err=1" in h["Location"] and console.con.plan.items() == []
    st, h, _ = _plan(console, request_id="r1")                                     # not a catalog record
    assert "err=1" in h["Location"] and "No%20track%20list" in h["Location"]


def test_ill_put_these_on_is_todays_fill_and_the_item_drops_off_once_played(console):
    console.login()
    _plan(console)
    n = len(console.fake.calls)
    st, h, _ = console.req("POST", "/requests/r2/fill", {"csrf": console.csrf(), "how": "turntable"})
    assert ("POST", "/requests/r2/fill", {"how": "turntable"}, "admin-tok") in console.fake.calls[n:]
    r2 = console.fake.now["requests"].pop(0)                                       # the request goes on deck …
    console.fake.now["on_deck"] = {k: v for k, v in r2.items() if k != "votes"}
    _, _, frag = console.req("GET", "/requests.live")
    assert "▶ on deck" in frag and "Disorder" in frag and "put these on" not in frag
    assert [x["request_id"] for x in console.con.plan.items()] == ["r2"]
    console.fake.now["on_deck"] = None                                             # … and the identifier recognises it
    _, _, frag = console.req("GET", "/requests.live")
    assert console.con.plan.items() == [] and "Disorder" not in frag


def test_declined_requests_and_records_gone_from_the_catalog_drop_off_but_not_while_the_party_is_off(console):
    console.login()
    _plan(console)
    console.fake.now = {**console.fake.now, "party": False, "requests": []}
    console.req("GET", "/requests.live")
    assert len(console.con.plan.items()) == 1                                      # queue hidden, not gone
    console.fake.now = {**console.fake.now, "party": True, "requests": [r for r in fixture("now", "party.json")["requests"] if r["id"] != "r2"]}
    console.req("GET", "/requests.live")
    assert console.con.plan.items() == []                                          # declined
    console.fake.now = fixture("now", "party.json")
    _plan(console)
    console.fake.records.clear()
    console.con._tracks.clear()
    console.req("GET", "/requests.live")
    assert console.con.plan.items() == []                                          # its record left the catalog


def test_reorder_edit_back_to_queue_and_clear(console):
    console.fake.now["requests"][1]["record_id"] = JD                              # a second request for a known record
    console.login()
    _plan(console)
    _plan(console, request_id="r1", side="B", **{"from": "B1", "to": "B1"})
    order = lambda: [x["request_id"] for x in console.con.plan.items()]
    assert order() == ["r2", "r1"]
    tok = console.csrf()
    console.req("POST", "/plan/r1/up", {"csrf": tok})
    assert order() == ["r1", "r2"]
    _, _, frag = console.req("GET", "/requests.live")
    planned = frag.split("<h3>Planned")[1]
    assert planned.index("Shadowplay") < planned.index("Disorder")
    assert "+ 1:00" not in planned and "a minute is allowed between records" in planned
    _plan(console, to="A1")                                                        # Edit keeps the place
    assert order() == ["r1", "r2"] and console.con.plan.items()[1]["to"] == "A1"
    console.req("POST", "/plan/r2/remove", {"csrf": tok})
    assert order() == ["r1"]
    console.req("POST", "/plan/clear", {"csrf": tok})
    assert order() == []
    assert console.req("POST", "/plan/r1/up", {"csrf": "forged"})[0] == 403
    assert not any(m == "POST" for m, *_ in console.fake.calls)


def test_plan_routes_are_not_api_operations():
    for pat in __import__("needlestack.webapi.console").webapi.console.POST:
        path = re.sub(r"\(\?P<(\w+)>[^)]*\)", r"{\1}", pat)
        assert not any(o["path"].startswith(path.split("{")[0]) for o in OPS.values()), path


def test_drag_reorder_sets_the_whole_order_and_ignores_strangers(tmp_path):
    from needlestack.webapi.planner import PlanStore
    s = PlanStore(tmp_path / "p.json")
    for r in ("a", "b", "c", "d"):
        s.put({"request_id": r})
    assert s.reorder(["c", "a", "zz", "c"])                                    # duplicates and unknown ids ignored
    assert [x["request_id"] for x in PlanStore(tmp_path / "p.json").items()] == ["c", "a", "b", "d"]   # rest keep order
    assert not s.reorder(["zz"])


def test_the_planned_list_can_be_dragged_on_a_desktop(console):
    console.fake.now["requests"][1]["record_id"] = JD
    console.login()
    _plan(console)
    _plan(console, request_id="r1", side="B", **{"from": "B1", "to": "B1"})
    _, _, page = console.req("GET", "/requests")
    assert 'class="plist"' in page and 'data-rid="r2"' in page and 'class="grip"' in page
    assert "/plan/order" in page and "window.nsDrag||" in page                # the refresh waits for a drag
    tok = console.csrf()
    st, h, _ = console.req("POST", "/plan/order", {"csrf": tok, "ids": json.dumps(["r1", "r2"])})
    assert st == 303 and "err=1" not in h["Location"]
    assert [x["request_id"] for x in console.con.plan.items()] == ["r1", "r2"]
    _, h, _ = console.req("POST", "/plan/order", {"csrf": tok, "ids": "r2,r1"})
    assert "err=1" in h["Location"] and [x["request_id"] for x in console.con.plan.items()] == ["r1", "r2"]
    assert console.req("POST", "/plan/order", {"csrf": "forged", "ids": json.dumps(["r2", "r1"])})[0] == 403
    assert not any(m == "POST" for m, *_ in console.fake.calls)


# ---------- adding a request as the host ----------

def test_add_a_request_from_the_catalog_as_the_host(console):
    console.login()
    _, _, page = console.req("GET", "/requests")
    assert 'action="/party/requests"' in page and 'list="ns-albums"' in page and 'data-id="rg:' in page
    assert page.index("Add a request") < page.index('<div id="live">')          # outside the refresh: typing survives
    st, h, _ = console.req("POST", "/party/requests", {"csrf": console.csrf(), "record_id": JD, "pick": "x"})
    assert st == 303 and "Added%20to%20the%20queue" in h["Location"]
    assert console.fake.calls[-1][:3] == ("POST", "/party/requests", {"record_id": JD})
    n = len(console.fake.calls)
    _, h, _ = console.req("POST", "/party/requests", {"csrf": console.csrf(), "record_id": ""})
    assert "err=1" in h["Location"] and not any(m == "POST" for m, *_ in console.fake.calls[n:])   # nothing picked
    console.fake.now = {**console.fake.now, "party": False, "requests": []}
    _, _, page = console.req("GET", "/requests")
    assert "Add a request" not in page                                              # only while requests are taken


def test_requests_that_leave_the_queue_can_be_re_added_in_one_click(console):
    console.login()
    console.req("GET", "/requests.live")
    console.fake.now = {**console.fake.now, "requests": console.fake.now["requests"][1:]}   # Joy Division played
    _, _, frag = console.req("GET", "/requests.live")
    gone = frag.split("Recently closed")[1]
    assert "Unknown Pleasures" in gone and f'name="record_id" value="{JD}"' in gone and "Re-add" in gone
    assert "Stayin" not in gone                                                      # still open
    console.fake.now = fixture("now", "party.json")                                  # back in the queue
    _, _, frag = console.req("GET", "/requests.live")
    assert "Recently closed" not in frag


def test_buttons_on_the_requests_page_update_in_place():
    from needlestack.console import pages
    assert "addEventListener('submit'" in pages.PLAN_JS and "'.live'" in pages.PLAN_JS and "nsToast" in pages.PLAN_JS


# ---------- prep mode ----------

def test_prep_mode_toggle_on_the_party_card(console):
    from needlestack.console import pages
    off = W.requests_live({"party": True, "requests_mode": "auto", "requests": []}, "c")
    assert "Prep: off" in off and 'name="prep" value="on"' in off and "Prep mode:" not in off
    on = W.requests_live({"party": True, "requests_mode": "auto", "requests": [], "prep": True}, "c")
    assert "Prep: on" in on and 'name="prep" value="off"' in on and "Prep mode: playing records" in on
    console.login()
    st, h, _ = console.req("POST", "/party", {"csrf": console.csrf(), "prep": "on"})
    assert st == 303 and "Prep%20mode%20on" in h["Location"]
    assert console.fake.calls[-1][:3] == ("POST", "/party", {"prep": True})
    console.req("POST", "/party", {"csrf": console.csrf(), "prep": "off"})
    assert console.fake.calls[-1][:3] == ("POST", "/party", {"prep": False})
    console.req("POST", "/party", {"csrf": console.csrf(), "mode": "open"})
    assert console.fake.calls[-1][:3] == ("POST", "/party", {"mode": "open"})


# ---------- session share links ----------

def test_share_links_on_the_sessions_page():
    from needlestack.console import pages
    s = fixture("api", "listSessions", "response.json")
    done = [x for x in s["sessions"] if x["status"] == "done"][0]
    html = SC.sessions({**s, "recording": None, "sessions": [{**done, "share": None}]}, "c", share_base="https://example.org/")
    assert "Make a share link" in html and f'action="/sessions/{done["id"]}/share"' in html
    sh = {"token": "q3Zx8bT1nV4mW7pL2sK9dA", "path": "/s/q3Zx8bT1nV4mW7pL2sK9dA", "created": "2026-12-21T23:30:00Z"}
    html = SC.sessions({**s, "recording": None, "sessions": [{**done, "share": sh}]}, "c", share_base="https://example.org/")
    assert 'value="https://example.org/s/q3Zx8bT1nV4mW7pL2sK9dA"' in html and "Stop sharing" in html
    assert f'action="/sessions/{done["id"]}/share/delete"' in html


def test_share_and_unshare_call_the_sessions_operations(console):
    console.login()
    tok = console.csrf()
    console.req("POST", "/sessions/20261219-201500/share", {"csrf": tok})
    assert console.fake.calls[-1][:2] == ("POST", "/sessions/20261219-201500/share")
    console.req("POST", "/sessions/20261219-201500/share/delete", {"csrf": tok})
    assert console.fake.calls[-1][:2] == ("DELETE", "/sessions/20261219-201500/share")


def test_a_login_used_late_in_its_life_gets_its_cookie_again(console):
    console.login()
    (entry,) = console.con.sessions._s.values()
    import time as _t
    entry["until"] = _t.time() + 60                                   # nearly over
    st, h, _ = console.req("GET", "/")
    assert "Max-Age=%d" % console.con.sessions.ttl in h.get("Set-Cookie", "")
    st, h, _ = console.req("GET", "/")
    assert "Set-Cookie" not in h                                      # once
