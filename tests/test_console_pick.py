"""The console: picking a record yourself on /find (searchSources -> answerReview) and choosing track lengths on
/library/lengths (listLengthOptions -> setLengths). Decision 61. Components faked from the fixtures."""
import urllib.parse

import pytest

import test_console as T
from test_console import console, fixture  # noqa: F401  (the HTTP rig)
from test_console_review import REVIEW

SEARCH = fixture("api", "searchSources", "response.json")
LENGTHS = fixture("api", "listLengthOptions", "response.json")
RID = LENGTHS["record_id"]


def _fake(self, base, method, path, body=None, token=None, timeout=20):
    if path == "/review" or path.startswith("/review/"):
        self.calls.append((method, path, body, token))
        if path == "/review":
            return 200, REVIEW
        return 200, {"id": path.split("/")[2], "answer": body["answer"],
                     **({"record": {"record_id": RID, "artist": "Mountain", "title": "Climbing!"}} if body["answer"] == "record" else {})}
    if path.startswith("/sources/search"):
        self.calls.append((method, path, body, token))
        return 200, SEARCH
    if path.endswith("/lengths"):
        self.calls.append((method, path, body, token))
        if method == "GET":
            return 200, LENGTHS
        return 200, fixture("api", "setLengths", "response.json")
    if path == "/records" and method == "POST":
        self.calls.append((method, path, body, token))
        return 201, {"record_id": RID, "artist": "Mountain", "title": "Climbing!"}
    if path.startswith("/records/") and method == "GET":
        return 200, {**fixture("api", "updateRecord", "response.json"), "id": RID}
    return _orig(self, base, method, path, body, token, timeout)


_orig = T.FakeComponents.__call__


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    monkeypatch.setattr(T.FakeComponents, "__call__", _fake)


def test_every_review_card_links_to_find_with_the_artist(console):  # noqa: F811
    console.login()
    _, _, body = console.req("GET", "/review")
    assert 'href="/find?item=cand-local%3A77&amp;artist=J.J.+Cale"' in body and "It was a record that isn't in your catalog" in body


def test_find_searches_then_one_click_answers_with_the_ref_or_your_record(console):  # noqa: F811
    console.login()
    st, _, body = console.req("GET", "/find?item=cand-local%3A77&artist=Mountain&title=Climbing%21")
    assert st == 200 and "That&#x27;s the one (adds it)" in body and 'name="ref" value="discogs-master:12345"' in body
    assert 'name="record_id" value="rg:00000000-0000-4000-8000-000000000001"' in body and ">yours<" in body
    assert 'href="https://musicbrainz.org/release-group/00000000-0000-4000-8000-000000000002"' in body
    q = [p for m, p, b, _ in console.fake.calls if p.startswith("/sources/search")]
    assert q and urllib.parse.parse_qs(urllib.parse.urlsplit(q[-1]).query) == {"artist": ["Mountain"], "title": ["Climbing!"]}
    st, _, body = console.req("GET", "/find?item=cand-local%3A77")                 # no artist yet: just the forms
    assert st == 200 and "paste a MusicBrainz / Discogs link" in body
    tok = console.csrf()
    st, h, _ = console.req("POST", "/review/cand-local%3A77/answer", {"csrf": tok, "answer": "record", "ref": " https://www.discogs.com/master/12345 ", "side": "b"})
    assert st == 303 and "/review?" in h["Location"]
    posts = [(p, b) for m, p, b, _ in console.fake.calls if m == "POST"]
    assert ("/review/cand-local%3A77/answer", {"answer": "record", "record": {"ref": "https://www.discogs.com/master/12345", "side": "B"}}) in posts


def test_find_for_a_guests_record_answers_guest_and_leaves_yours_out(console):  # noqa: F811
    console.login()
    st, _, body = console.req("GET", "/find?item=q-7&guest=1&artist=Mountain&title=Climbing%21")
    assert st == 200 and "Find the guest's record" in body and 'name="guest" value="1"' in body
    assert 'name="answer" value="guest"' in body and 'name="ref" value="discogs-master:12345"' in body
    assert 'name="record_id" value="rg:00000000-0000-4000-8000-000000000001"' not in body and "within 5 minutes" in body
    st, _, body = console.req("GET", "/find?item=q-7&artist=Mountain&title=Climbing%21")
    assert 'name="answer" value="guest"' not in body


def test_lengths_page_shows_each_option_and_fills_or_replaces(console):  # noqa: F811
    console.login()
    st, _, body = console.req("GET", "/library/lengths?id=" + urllib.parse.quote(RID, safe=""))
    assert st == 200 and "From your plays" in body and "MusicBrainz · 1970 US Vinyl" in body
    assert "Fill missing (1)" in body and "Replace (" in body and "This is my pressing" in body and "(2 plays)" in body
    st, h, _ = console.req("POST", "/records/" + urllib.parse.quote(RID, safe="") + "/lengths", {"csrf": console.csrf(), "option": "plays", "mode": "fill"})
    assert st == 303 and h["Location"].startswith("/library/lengths?id=") and "track+length" in h["Location"].replace("%20", "+")
    posts = [(p, b) for m, p, b, _ in console.fake.calls if m == "POST"]
    assert (f"/records/{urllib.parse.quote(RID, safe='')}/lengths", {"option": "plays", "mode": "fill"}) in posts
    _, _, ed = console.req("GET", "/library/record?id=" + urllib.parse.quote(RID, safe=""))
    assert "Track lengths…" in ed


def test_add_a_record_from_the_library(console):  # noqa: F811
    console.login()
    _, _, lib = console.req("GET", "/library")
    assert 'href="/find"' in lib and "Add a record" in lib
    st, _, body = console.req("GET", "/find?artist=Mountain&title=Climbing%21")
    assert st == 200 and "<h3>Add a record</h3>" in body and 'action="/records"' in body
    assert 'name="url" value="https://www.discogs.com/master/12345"' in body and "yours: open it" in body
    st, h, _ = console.req("POST", "/records", {"csrf": console.csrf(), "url": "https://www.discogs.com/master/12345"})
    assert st == 303 and h["Location"].startswith("/library/record?id=")
    posts = [(p, b) for m, p, b, _ in console.fake.calls if m == "POST"]
    assert ("/records", {"url": "https://www.discogs.com/master/12345"}) in posts
