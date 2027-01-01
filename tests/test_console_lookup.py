"""Lookups on the console (decision 73): Review cards look a record up by its songs or by a photo of it, and show what
was found, one click each; Intake cards file by picking. Components faked from the contract fixtures."""
import copy
import json

import pytest

import test_console as T
from test_console import console, fixture  # noqa: F401  (the HTTP rig)

GY = "rg:80df0f1b-4ce7-348a-aa1b-0d31ebff111a"
LOOKUPS = fixture("api", "listLookups", "response.json")
INTAKE = fixture("api", "listIntake", "response.json")
REVIEW = {"items": [
    {"id": "q-12", "kind": "what_record", "prompt": "Something played at 12:02. What was it?", "play_id": 41,
     "heard": ["Candle in the Wind", "Bennie and the Jets"], "candidates": [], "lookup": LOOKUPS["lookups"][0]},
    {"id": "q-13", "kind": "what_record", "prompt": "Something played at 12:40. What was it?", "play_id": 42, "heard": [], "candidates": []},
    {"id": "q-14", "kind": "which_side", "prompt": "Which side?", "play_id": 43, "heard": ["Grey Seal"], "candidates": []}]}


def _intake():
    page = copy.deepcopy(INTAKE)
    rec = copy.deepcopy(page["records"][0])
    rec.update({"id": 31, "status": "open", "review": "q-13", "artist": "Elton <John>", "catno": "DJLPD 1001"})
    rec.pop("result", None)
    rec.pop("filed_at", None)
    page["records"].append(rec)
    page["photos"].append({"id": 88, "at": "2026-12-27T19:00:00Z", "status": "reading", "review": "q-13"})
    return page


def _fake(self, base, method, path, body=None, token=None, timeout=20):
    self.calls.append((method, path, body, token))
    if path == "/review":
        return 200, REVIEW
    if path == "/lookups" and method == "GET":
        return 200, LOOKUPS
    if path == "/lookups":
        return 202, {**LOOKUPS["lookups"][0], "status": "running", "options": [], "for": body["for"], "item": body["item"]}
    if path == "/intake" and method == "GET":
        return 200, _intake()
    if path.endswith("/file"):
        return 200, {**INTAKE["records"][-1], "id": 31, "status": "filed", "review": "q-13",
                     "result": {"record_id": GY, "status": "confirmed", "artist": "Elton John", "title": "Goodbye Yellow Brick Road",
                                "matched": True, "review": "q-13"}}
    if path == "/intake/photos":
        return 202, {"photo_id": 89, "status": "queued", "reader": "fake"}
    return _orig(self, base, method, path, body, token, timeout)


_orig = T.FakeComponents.__call__


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    monkeypatch.setattr(T.FakeComponents, "__call__", _fake)


def test_a_review_card_shows_what_the_lookup_found_and_one_click_answers(console):  # noqa: F811
    console.login()
    st, _, body = console.req("GET", "/review")
    assert st == 200 and "Found 1" in body and "2 songs heard" in body and "1 from the other side" in body
    assert "2 of 2 songs from the other side too" in body and ("That&#x27;s the one (adds it)" in body or "That's the one (adds it)" in body)
    card = body.split("Something played at 12:02")[1].split("Something played at 12:40")[0]
    assert 'action="/review/q-12/answer"' in card and f'name="ref" value="{GY}"' in card and 'name="side" value="A"' in card
    assert 'class="opt best"' in card and "Look it up again" in card and "🔎" not in card and 'data-review="q-12"' in card
    fresh = body.split("Something played at 12:40")[1]
    assert "🔎 Look it up" not in fresh.split("Which side?")[0]                    # nothing heard: only the camera
    which = body.split("Which side?")[1]
    assert "Look it up" not in which and "Photo of it" not in which                # a named play: just the side
    tok = console.csrf()
    st, h, _ = console.req("POST", "/lookups", {"csrf": tok, "item": "q-12"})
    assert st == 303 and h["Location"].startswith("/review?msg=Looking")
    assert ("POST", "/lookups", {"for": "review:q-12", "item": "q-12"}) in [(m, p, b) for m, p, b, _ in console.fake.calls]


def test_a_photo_taken_from_review_is_shown_read_and_picking_files_it_for_the_item(console):  # noqa: F811
    LOOKUPS["lookups"].append({**LOOKUPS["lookups"][1], "for": "review:q-13", "item": "q-13"})
    try:
        console.login()
        _, _, body = console.req("GET", "/review")
        card = body.split("Something played at 12:40")[1].split("Which side?")[0]
        assert 'value="Elton &lt;John&gt;"' in card and 'action="/intake/31"' in card and 'name="from" value="review"' in card
        assert "Reading the photo…" in card and "data-busy" in card                    # another photo still being read
        q13 = next(i for i in REVIEW["items"] if i["id"] == "q-13")
        q13["lookup"] = LOOKUPS["lookups"][-1]
        _, _, body = console.req("GET", "/review.live")
        card = body.split("Something played at 12:40")[1].split("Which side?")[0]
        assert 'action="/intake/31/file"' in card and 'name="ref" value="mb:00c29cb4-7411-3932-ae77-10db473c9de9"' in card
        assert "catalog number DJLPD 1001" in card and "<html" not in body
        st, h, _ = console.req("POST", "/intake/31/file", {"csrf": console.csrf(), "ref": GY, "played_side": "a", "from": "review"})
        assert st == 303 and h["Location"].startswith("/review?msg=Answered")
        assert ("POST", "/intake/31/file", {"ref": GY, "played_side": "A"}) in [(m, p, b) for m, p, b, _ in console.fake.calls]
    finally:
        LOOKUPS["lookups"].pop()
        next(i for i in REVIEW["items"] if i["id"] == "q-13").pop("lookup", None)


def test_review_photos_carry_the_item_and_intake_leaves_them_out(console, monkeypatch):  # noqa: F811
    console.login()
    tok = console.csrf()
    sent = []
    monkeypatch.setattr(console.con.api, "send_raw", lambda op, data, ctype, query=None, **k: sent.append((op, query)) or
                        (202, {"photo_id": 89, "status": "queued", "reader": "fake"}))
    import http.client
    c = http.client.HTTPConnection("127.0.0.1", console.server_port, timeout=5)
    c.request("POST", "/intake/photos?review=q-13", b"\xff\xd8\xff photo",
              {"Cookie": console.cookie, "Content-Type": "image/jpeg", "X-CSRF-Token": tok})
    r = c.getresponse()
    assert r.status == 202 and sent == [("uploadIntakePhoto", {"review": "q-13"})]
    _, _, body = console.req("GET", "/intake")
    assert "Elton &lt;John&gt;" not in body and "Finding labels in 1 photo…" in body   # the review photo is on Review's card


def test_found_covers_magnify_and_an_intake_card_can_search_for_another(console):  # noqa: F811
    from needlestack.catalog.console import find
    from needlestack.console import pages
    from needlestack.intake import console as intake
    assert pages.big_image("https://coverartarchive.org/release/x/1-250.jpg") == "https://coverartarchive.org/release/x/1-1200.jpg"
    assert pages.big_image("https://i.discogs.com/abc/h:150/w:150.jpg") == "https://i.discogs.com/abc/h:150/w:150.jpg"
    rec = {"id": 31, "status": "open", "kind": '7"', "at": "2026-12-27T19:00:00Z", "artist": "Elton John", "sides": []}
    lk = {**LOOKUPS["lookups"][1], "options": [{**o, "thumb": "https://coverartarchive.org/release/x/1-250.jpg"}
                                                 for o in LOOKUPS["lookups"][1]["options"]]}
    out = intake.record_card(rec, "tok", [rec], lk=lk)
    assert 'data-zoom="https://coverartarchive.org/release/x/1-1200.jpg"' in out
    assert "search MusicBrainz / Discogs yourself" in out and "/find?intake=31" in out.replace("&amp;", "&")
    res = {"artist": "Elton John", "title": "Grey Seal", "options": [
        {"ref": "discogs:123", "source": "discogs", "artist": "Elton John", "title": "Grey Seal", "url": "https://www.discogs.com/release/123"},
        {"ref": GY, "record_id": GY, "source": "catalog", "artist": "Elton John", "title": "Goodbye Yellow Brick Road"}]}
    page = find.find_page(res, "tok", intake=31)
    assert page.count('action="/intake/31/file"') == 3                              # two picks and the pasted link
    assert 'name="ref" value="discogs:123"' in page and f'name="ref" value="{GY}"' in page and "← Intake" in page
    console.login()
    st, _, body = console.req("GET", "/find?intake=31")
    assert st == 200 and 'name="intake" value="31"' in body


def test_an_intake_card_files_by_picking_from_its_lookup():
    rec = {"id": 31, "status": "open", "kind": "LP", "at": "2026-12-27T19:00:00Z", "artist": "Elton John", "sides": []}
    lk = LOOKUPS["lookups"][1]
    from needlestack.intake import console as intake
    html = intake.record_card(rec, "tok", [rec], lk=lk)
    assert 'action="/intake/31/file"' in html and 'name="ref" value="mb:00c29cb4-7411-3932-ae77-10db473c9de9"' in html
    assert "Add to my records (now)" not in html and "add it now, as printed" not in html      # an LP: no record from the sleeve alone
    assert "paste a MusicBrainz / Discogs link" in html
    single = {**rec, "kind": '7"', "sides": [{"item": 5, "photo": 1, "type": "label", "status": "read", "rotation": 0, "title": "Grey Seal"}]}
    assert "add it now, as printed" in intake.record_card(single, "tok", [single], lk=lk) or \
        "add it now, as printed" in intake.record_card(single, "tok", [single], lk=lk)
    assert "Add to my records (now)" in intake.record_card(rec, "tok", [rec])               # no lookup: the old button
    running = {**lk, "status": "running", "options": []}
    assert "data-busy" in intake.record_card(rec, "tok", [rec], lk=running)
