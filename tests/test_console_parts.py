"""Decision 111: the console is a shell around each configured component's own part. Only what this install has
appears (nav, pages, cards contributed to other parts' pages, the Components page); a part that isn't loaded has no
routes; a component with its outside lookups off renders that way."""
import re
import urllib.parse

import needlestack.contracts as vc
from needlestack import cli, component
from needlestack.console import parts as P
from test_console import ALL_URLS, fixture, rig

# a minimal install (one Pi, local only): no sessions, no archive
MINIMAL = {k: ALL_URLS[k] for k in ("web_api", "catalog", "prints", "intake")}
JD = fixture("api", "getRecord", "response.json")["id"]


def _nav(body):
    return re.findall(r'<nav>(.*?)</nav>', body)[0]


def _no_probes(c):
    c.con.board._probe_all = lambda t: {n: {"heartbeat": False, "ms": 0, "status": None, "error": "test"} for n in t}


def test_only_configured_parts_load_and_the_nav_says_so(tmp_path):
    with rig(tmp_path, MINIMAL) as c:
        assert set(c.con.parts) == {"web-api", "catalog", "prints", "intake"}
        c.login()
        st, _, body = c.req("GET", "/review")
        nav = _nav(body)
        assert st == 200 and "Sessions" not in nav and all(x in nav for x in ("Requests", "Review", "Library", "Intake", "Components"))


def test_review_without_the_archive_has_no_archive_banner_or_cards(tmp_path):
    with rig(tmp_path, MINIMAL) as c:
        c.login()
        _, _, body = c.req("GET", "/review")
        assert "archive didn" not in body and "/takes/" not in body and "Keep as a session" not in body
        assert not any(p == "/incoming" or p.startswith("/takes") for _, p, *_ in c.fake.calls)   # never asked
        _, _, frag = c.req("GET", "/review.live")
        assert "archive didn" not in frag


def test_a_record_page_shows_only_the_fingerprint_stores_block(tmp_path):
    with rig(tmp_path, MINIMAL) as c:
        c.login()
        st, _, body = c.req("GET", "/library/record?id=" + urllib.parse.quote(JD, safe=""))
        assert st == 200 and "<b>Plays</b>" in body and "archive didn" not in body and "/pin" not in body
        assert "recordings = the archive" not in body
        assert not any(p.startswith("/takes") for _, p, *_ in c.fake.calls)


def test_the_components_page_lists_only_what_is_configured(tmp_path):
    with rig(tmp_path, MINIMAL) as c:
        _no_probes(c)
        c.login()
        _, _, body = c.req("GET", "/components")
        cards = set(re.findall(r'id="c-([a-z-]+)"', body))
        assert cards == {"web-api", "catalog", "prints", "intake", "console"}


def test_a_part_for_an_unconfigured_component_has_no_routes(tmp_path):
    with rig(tmp_path, MINIMAL) as c:
        c.login()
        tok = c.csrf()
        assert c.req("GET", "/sessions")[0] == 404 and c.req("GET", "/sessions/20261210-190000/audio")[0] == 404
        assert c.req("GET", "/takes/418/audio")[0] == 404
        for path in ("/sessions", "/takes/418/pin", "/review/accept"):
            assert c.req("POST", path, {"csrf": tok})[0] == 404, path
        assert not any(p.startswith(("/sessions", "/takes")) for _, p, *_ in c.fake.calls)


def test_a_configured_sessions_component_has_its_page(tmp_path):
    with rig(tmp_path, {**MINIMAL, "sessions": ALL_URLS["sessions"]}) as c:
        c.login()
        st, _, body = c.req("GET", "/sessions")
        assert st == 200 and "Sessions" in _nav(body) and ("Start a listening session" in body or "Stop session" in body)


def test_the_console_list_is_honoured_exactly(tmp_path):
    """Setup writes [console] components: only those appear, whatever [urls] says."""
    with rig(tmp_path, ALL_URLS, console={"allow": ["127.0.0.0/8"], "plan_file": str(tmp_path / "plan.json"),
                                          "components": {"catalog": "http://catalog:8081", "identifier": "http://pi:8082"}}) as c:
        assert set(c.con.parts) == {"catalog"} and set(c.con.board.targets) == {"catalog", "identifier"}
        st, h, _ = c.req("POST", "/login", {"passphrase": "open sesame"})
        assert h["Location"] == "/review"                              # home = the first page there is
        c.cookie = h["Set-Cookie"].split(";")[0]
        _, _, body = c.req("GET", "/library")
        assert "Requests" not in _nav(body) and "Intake" not in _nav(body)
        assert c.req("GET", "/requests")[0] == 404 and c.req("GET", "/intake")[0] == 404


def test_lookups_off_find_searches_your_records_only(tmp_path, monkeypatch):
    import test_console as T
    orig = T.FakeComponents.__call__

    def fake(self, base, method, path, body=None, token=None, timeout=20):
        if path.startswith("/sources/search"):
            return 200, fixture("api", "searchSources", "response.json")
        return orig(self, base, method, path, body, token, timeout)
    monkeypatch.setattr(T.FakeComponents, "__call__", fake)

    def off(cfg):
        cfg["catalog"]["lookups"] = []                              # [catalog] lookups = []: no outbound lookups
    with rig(tmp_path, MINIMAL, tweak=off) as c:
        c.login()
        _, _, body = c.req("GET", "/find?item=q-1&artist=Mountain")
        assert "Searches your records" in body and "paste" not in body and "MusicBrainz" not in body
        assert "Nantucket Sleighride" in body and "Climbing!" not in body     # yours only, nothing from outside
        _, _, lib = c.req("GET", "/library")
        assert "Add a record…" not in lib
        _, _, rec = c.req("GET", "/library/record?id=" + urllib.parse.quote(JD, safe=""))
        assert 'name="release"' not in rec


def test_every_part_keeps_to_its_own_component():
    """A part's actions and downloads are its own component's operations (the fingerprint store's play buttons and
    the archive's take buttons never cross), and no route is claimed twice."""
    ops = {o["id"]: o for o in vc.operations()}
    seen = {}
    own = {"web-api": {"web-api"}, "catalog": {"catalog"}, "intake": {"intake"}, "sessions": {"sessions"},
           "archive": {"archive"}, "prints": {"prints"}}
    for name, p in P.every().items():
        for table in ("ACTIONS", "DOWNLOADS", "GET", "POST", "UPLOAD"):
            for pat, v in getattr(p, table, {}).items():
                assert pat not in seen, (pat, name, seen.get(pat))
                seen[pat] = name
                op = v[0] if table == "ACTIONS" else v if table == "DOWNLOADS" else None
                if op:
                    assert ops[op]["component"] in own[name], (name, op)


def test_cli_status_asks_only_the_configured_components(tmp_path):
    import io
    import pytest
    cfg = tmp_path / "n.toml"
    cfg.write_text('[urls]\ncatalog = "http://c:1"\nstream = "http://s:1/stream.mp3"\n')
    asked = []
    fake = lambda t: asked.append(set(t)) or {n: {"heartbeat": False, "ms": 1, "status": None, "error": "x"} for n in t}   # noqa: E731
    a = cli.parser().parse_args(["--config", str(cfg), "status"])
    cli.status(a, vc.load_config(str(cfg)), None, io.StringIO(), None, probe_all=fake)
    assert asked == [{"catalog"}]
    assert component.configured(vc.load_config(str(cfg))) == {"catalog": "http://c:1"}
    with pytest.raises(ValueError, match="no components configured"):
        cli.status(a, vc.load_config({}), None, io.StringIO(), None, probe_all=fake)
