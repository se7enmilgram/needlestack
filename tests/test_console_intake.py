"""The console's Intake page: photos sent as they are, records to check, one intake operation per form."""
import io
import json
import re
import urllib.parse

import pytest

from needlestack import cli
from needlestack.intake import console as I
from needlestack.console import parts as P, server as S
import test_console as T
from test_console import console, fixture  # noqa: F401  (the HTTP rig)

PAGE = fixture("api", "listIntake", "response.json")
PAGE["records"][0]["artist"] = "<b>Ian Dury</b>"


def _fake(self, base, method, path, body=None, token=None, timeout=20):
    if path.startswith("/intake"):
        self.calls.append((method, path, body, token))
        if path == "/intake":
            return 200, PAGE
        if path.endswith("/file"):
            return 200, fixture("api", "fileIntake", "response.json")
        if "/retry" in path:
            return 202, fixture("api", "retryIntakePhoto", "response.json")
        if path.endswith("/read"):
            return 202, fixture("api", "readIntakeItem", "response.json")
        return 200, fixture("api", "updateIntake", "response.json")
    return _orig(self, base, method, path, body, token, timeout)


_orig = T.FakeComponents.__call__


@pytest.fixture(autouse=True)
def fake_intake(monkeypatch):
    monkeypatch.setattr(T.FakeComponents, "__call__", _fake)


def test_intake_page_lists_records_to_check_and_whats_filed(console):  # noqa: F811
    console.login()
    st, _, body = console.req("GET", "/intake")
    assert st == 200 and 'href="/intake"' in body and 'capture="environment"' in body and "&lt;b&gt;Ian Dury" in body
    assert 'src="/intake/crops/11-r0.jpg" alt="" loading="lazy" data-zoom=""' in body   # the magnifier opens it
    assert body.count('id="nszoom"') == 1
    assert 'src="/intake/crops/11-r0.jpg"' in body and 'name="title_15" value="Common as Muck"' in body
    assert 'formaction="/intake/7/file"' in body and 'action="/intake/items/15/rotate"' in body and 'action="/intake/7/merge"' in body
    assert "data-busy" in body                                      # a photo is still being read: the page polls
    assert "Filed this week" in body and "made from the labels" in body
    _, _, frag = console.req("GET", "/intake.live")
    assert "<html" not in frag and "To check (2)" in frag


def test_a_record_form_saves_or_files_what_it_shows(console):  # noqa: F811
    console.login()
    tok = console.csrf()
    form = {"csrf": tok, "artist": "Ian Dury and the Blockheads", "title": "", "kind": '7"', "label": "Stiff", "catno": "BUY 50",
            "shelf": "45s crate", "side_11": "A", "title_11": "Reasons to Be Cheerful, Part 3", "side_15": "b", "title_15": "Common as Muck"}
    st, h, _ = console.req("POST", "/intake/7", form)
    assert st == 303 and h["Location"].startswith("/intake?msg=Saved")
    body = {"artist": "Ian Dury and the Blockheads", "title": None, "label": "Stiff", "catno": "BUY 50", "shelf": "45s crate", "kind": '7"',
            "sides": [{"item": 11, "side": "A", "title": "Reasons to Be Cheerful, Part 3"}, {"item": 15, "side": "B", "title": "Common as Muck"}]}
    assert console.fake.calls[-1][:3] == ("PATCH", "/intake/7", body)
    st, h, _ = console.req("POST", "/intake/7/file", form)
    assert [c[:3] for c in console.fake.calls if c[0] == "POST"][-1] == ("POST", "/intake/7/file", body)
    assert "Added%20to%20your%20records" in h["Location"]
    console.req("POST", "/intake/items/15/rotate", {"csrf": tok, "by": "90"})
    assert console.fake.calls[-1][:3] == ("POST", "/intake/items/15/rotate", {"by": 90})
    console.req("POST", "/intake/7/merge", {"csrf": tok, "with": "9"})
    assert console.fake.calls[-1][:3] == ("POST", "/intake/7/merge", {"with": 9})
    _, h, _ = console.req("POST", "/intake/7/merge", {"csrf": tok, "with": ""})
    assert "err=1" in h["Location"]                                 # never reaches the component


def test_photos_are_sent_as_they_are_with_the_session_and_csrf(console, monkeypatch):  # noqa: F811
    seen = {}

    def send_raw(self, op_id, data, ctype, **params):
        seen.update(op=op_id, n=len(data), ctype=ctype)
        return 202, {"photo_id": 4, "status": "queued", "reader": "openai_compat"}
    monkeypatch.setattr(S.Api, "send_raw", send_raw)
    st, _, _ = console.req("POST", "/intake/photos", None, {"X-CSRF-Token": "x"})
    assert st == 403                                                # not logged in
    console.login()
    tok = console.csrf()
    st, h, body = _raw(console, "/intake/photos", b"\xff\xd8\xff\xe0fakejpeg", "image/jpeg", tok)
    assert st == 202 and json.loads(body)["photo_id"] == 4 and seen == {"op": "uploadIntakePhoto", "n": 12, "ctype": "image/jpeg"}
    assert _raw(console, "/intake/photos", b"x", "image/jpeg", "wrong")[0] == 403
    assert _raw(console, "/intake/photos?csrf=" + urllib.parse.quote(tok), b"x", "image/jpeg")[0] == 403   # never the URL
    from needlestack.intake import console as IC
    assert "?csrf=" not in IC.JS and "X-CSRF-Token" in IC.JS                           # the page sends the header


def _raw(console, path, data, ctype, csrf=None):  # noqa: F811
    """POST a raw body to the rig's console (its req() form-encodes)."""
    import http.client
    c = http.client.HTTPConnection("127.0.0.1", console.server_port, timeout=5)
    c.request("POST", path, data, {"Content-Type": ctype, "Cookie": console.cookie or "",
                                   **({"X-CSRF-Token": csrf} if csrf else {})})
    r = c.getresponse()
    return r.status, dict(r.getheaders()), r.read().decode()


def test_routes_are_intake_operations_the_cli_can_do_too():
    for pat, (op_id, *_r) in P.routes("ACTIONS").items():
        if op_id.endswith("Intake") or "Intake" in op_id:
            assert T.OPS[op_id]["component"] == "intake"
    assert T.OPS[P.routes("DOWNLOADS")[r"/intake/crops/(?P<file>[0-9]+-r[0-9]{1,3}\.jpg)"]]["component"] == "intake"


def test_cli_intake_list_edit_and_file(monkeypatch):
    sent = []

    def call(base, method, path, body=None, token=None, timeout=900):
        sent.append((base, method, path, body))
        if path == "/intake":
            return 200, PAGE
        return 200, fixture("api", "fileIntake" if path.endswith("/file") else "updateIntake", "response.json")
    monkeypatch.setattr(cli, "call", call)
    out = io.StringIO()
    assert cli.main(["intake"], out=out) == 0
    assert "7  open    7\"" in out.getvalue() and "[15] B: Common as Muck" in out.getvalue() and "2 to check" in out.getvalue()
    assert cli.main(["intake", "edit", "7", "--catno", "BUY 50", "--side", "15=B:Common as Muck", "--side", "11=A"], out=io.StringIO()) == 0
    assert sent[-1] == ("http://intake:8085", "PATCH", "/intake/7", {"catno": "BUY 50", "sides": [{"item": 15, "side": "B", "title": "Common as Muck"},
                                                                                                  {"item": 11, "side": "A"}]})
    out = io.StringIO()
    assert cli.main(["intake", "file", "7"], out=out) == 0 and "added to your records" in out.getvalue()
    assert sent[-1][1:] == ("POST", "/intake/7/file", None)
