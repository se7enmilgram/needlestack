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
        assert st == 200 and "Sessions" not in nav and all(x in nav for x in ("Review", "Library", "Intake", "Components"))
        assert "Requests" not in nav                          # no public and requests off: nothing could make one


def test_requests_only_with_party_requests_on_or_public(tmp_path):
    with rig(tmp_path, MINIMAL) as c:
        st, h, _ = c.req("POST", "/login", {"passphrase": "open sesame"})
        assert h["Location"] == "/review"                     # home: not an empty Requests page
        c.cookie = h["Set-Cookie"].split(";")[0]
        assert c.req("GET", "/requests")[0] == 404 and c.req("GET", "/requests.live")[0] == 404
    with rig(tmp_path, MINIMAL, web_api={"requests": True}) as c:
        c.login()
        st, _, body = c.req("GET", "/requests")
        assert st == 200 and "Requests" in _nav(body)
    with rig(tmp_path, {**MINIMAL, "public": "http://public:8095"}) as c:
        h = c.login()
        assert h["Location"] == "/requests" and c.req("GET", "/requests")[0] == 200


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


# ---------- added by hand, tracks typed (lookups off: manual entry) ----------

def _with(monkeypatch, extra):
    import test_console as T
    orig = T.FakeComponents.__call__

    def fake(self, base, method, path, body=None, token=None, timeout=20):
        got = extra(self, method, path, body)
        if got is not None:
            self.calls.append((method, path, body, token))
            return got
        return orig(self, base, method, path, body, token, timeout)
    monkeypatch.setattr(T.FakeComponents, "__call__", fake)


def test_add_a_record_by_hand(tmp_path, monkeypatch):
    answers = [(201, {"record_id": "local:7", "artist": "Mountain", "title": "Twin Peaks"}),
               (409, {"error": "already in the catalog as local:3"}), (422, {"error": "side A: no tracks"})]
    _with(monkeypatch, lambda self, method, path, body: answers.pop(0) if (method, path) == ("POST", "/records") else None)
    with rig(tmp_path, MINIMAL) as c:
        c.login()
        _, _, lib = c.req("GET", "/library")
        assert "Add a record by hand" in lib and 'name="side_A"' in lib and 'name="side_B"' in lib
        assert lib.index("More sides") < lib.index('name="side_C"') and 'name="side_D"' in lib
        tok = c.csrf()
        form = {"csrf": tok, "manual": "1", "artist": "Mountain", "title": "Twin Peaks", "kind": "LP", "year": "1974",
                "side_A": "A1. Never in My Life 3:45\nTheme for an Imaginary Western", "side_B": "", "side_C": " "}
        st, h, _ = c.req("POST", "/records", form)
        sent = c.fake.calls[-1][2]
        assert sent == {"artist": "Mountain", "title": "Twin Peaks", "kind": "LP", "year": "1974",
                        "sides": [{"side": "A", "text": "A1. Never in My Life 3:45\nTheme for an Imaginary Western"}]}
        assert not vc.errors("api#/$defs/add_record", sent)
        assert st == 303 and h["Location"].startswith("/library/record?id=local%3A7&msg=Added")
        _, h, _ = c.req("POST", "/records", form)
        assert "err=1" in h["Location"] and "already%20in%20the%20catalog" in h["Location"]
        _, h, _ = c.req("POST", "/records", form)
        assert h["Location"].startswith("/library?err=1&msg=422") and "no%20tracks" in h["Location"]


def test_edit_a_sides_tracks_on_the_record_page(tmp_path):
    with rig(tmp_path, MINIMAL) as c:
        c.login()
        q = urllib.parse.quote(JD, safe="")
        _, _, body = c.req("GET", "/library/record?id=" + q)
        assert "Type side A&#x27;s tracks" in body and "Type side B&#x27;s tracks" in body and "Type a side that isn&#x27;t here" in body
        was = "A1. Disorder 3:29\nA2. Day of the Lords 4:48\nA3. Candidate"
        assert was.replace("\n", "&#10;") in body or was in body
        tok = c.csrf()
        back = "/library/record?id=" + q
        form = {"csrf": tok, "back": back, "tracks_side": "A", "tracks_was": was, "tracks_text": was + "\nA4. Insight 4:29"}
        st, h, _ = c.req("POST", f"/records/{q}", form)
        method, path, sent, _ = c.fake.calls[-1]
        assert (method, sent) == ("PATCH", {"tracks": [{"side": "A", "text": was + "\nA4. Insight 4:29"}]})
        assert st == 303 and "Side%20A" in h["Location"] and h["Location"].startswith(back)
        n = len(c.fake.calls)
        _, h, _ = c.req("POST", f"/records/{q}", {**form, "tracks_text": was})
        assert "Nothing%20changed" in h["Location"] and len(c.fake.calls) == n          # unchanged: nothing sent


def test_lookups_off_as_the_catalog_says_in_its_status(tmp_path, monkeypatch):
    """The config says lookups on, the catalog's own status says off: the console believes the catalog."""
    st = component.Component("catalog", lambda: ("green", "3 records",
                                                [("lookups", "off: nothing is looked up, records are added by hand")])).status()
    _with(monkeypatch, lambda self, method, path, body: (200, fixture("api", "searchSources", "response.json"))
          if path.startswith("/sources/search") else None)
    with rig(tmp_path, MINIMAL) as c:
        c.con.board._probe_all = lambda t: {n: {"heartbeat": True, "ms": 1, "status": st, "error": None} for n in t}
        c.login()
        _, _, body = c.req("GET", "/find?item=q-1&artist=Mountain")
        assert "Searches your records" in body and "paste" not in body and "unavailable" not in body
        _, _, lib = c.req("GET", "/library")
        assert "Add a record…" not in lib and "Add a record by hand" in lib
        import needlestack.catalog.console.review as RV
        it = {"id": "q-1", "kind": "what_record", "prompt": "What was this?", "heard": ["Song"], "candidates": []}
        card = RV.review_card(it, "tok", lookups=False)
        assert "Look it up" not in card and "MusicBrainz" not in card


def test_intake_lp_tracks_typed_and_filed_as_printed(tmp_path, monkeypatch):
    page = fixture("api", "listIntake", "response.json")
    lp = next(r for r in page["records"] if r["kind"] == "LP")
    lp["status"], lp["tracks"] = "open", [{"side": "A", "text": "Call Me the Breeze 2:39"}]
    lp["sides"] = [{**s, "status": "read"} if s.get("status") == "reading" else s for s in lp["sides"]]

    def extra(self, method, path, body):
        if path == "/intake" and method == "GET":
            return 200, page
        if path.startswith("/intake/"):
            return 200, fixture("api", "fileIntake" if path.endswith("/file") else "updateIntake", "response.json")
    _with(monkeypatch, extra)

    def off(cfg):
        cfg["catalog"]["lookups"] = []
    with rig(tmp_path, MINIMAL, tweak=off) as c:
        c.login()
        _, _, body = c.req("GET", "/intake")
        assert 'name="tracks_A"' in body and "Call Me the Breeze 2:39</textarea>" in body and 'name="tracks_D"' in body
        assert f'name="ref" value="printed" formaction="/intake/{lp["id"]}/file"' in body and "Add to my records (now)" not in body
        tok = c.csrf()
        form = {"csrf": tok, "artist": "J.J. Cale", "title": "Naturally", "kind": "LP", "ref": "printed",
                "tracks_A": "Call Me the Breeze 2:39\nCall the Doctor", "tracks_B": "Magnolia 3:24", "tracks_C": "", "tracks_D": ""}
        c.req("POST", f"/intake/{lp['id']}/file", form)
        sent = next(b for m, p, b, _ in reversed(c.fake.calls) if p == f"/intake/{lp['id']}/file")
        assert sent["ref"] == "printed" and sent["tracks"] == [{"side": "A", "text": "Call Me the Breeze 2:39\nCall the Doctor"},
                                                               {"side": "B", "text": "Magnolia 3:24"}]
        assert not vc.errors("api#/$defs/intake_update", sent)
        c.req("POST", f"/intake/{lp['id']}", {**form, "tracks_A": "", "tracks_B": ""})
        assert next(b for m, p, b, _ in reversed(c.fake.calls) if p == f"/intake/{lp['id']}")["tracks"] is None                                # emptied: cleared
