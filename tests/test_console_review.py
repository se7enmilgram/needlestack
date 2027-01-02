"""The console's Review page (every question and heard record, ranked, decisions 57/88) and cover picker, components faked from the fixtures."""
import io
import urllib.parse

import pytest

from needlestack import cli
from needlestack.console import pages
from needlestack.console import parts as P, server as S
import test_console as T
from test_console import console, fixture  # noqa: F401  (the HTTP rig)
import needlestack.catalog.console.review as RV

REVIEW = {"items": [
    {"id": "q-7", "kind": "what_record", "prompt": "Something played at 16:01. What was it?", "play_id": 418,
     "when": "2026-12-21T23:01:22Z", "duration_s": 309.0, "heard": ["Call Me the Breeze", "Call the Doctor"],
     "candidates": [{"record_id": "rg:a5e655a1-acd0-3d4d-982a-4ab5281db04c", "artist": "J.J. Cale", "title": "Naturally",
                     "owned": True, "cover": "covers/0d78f9b40000.jpg", "side": "A", "score": 0.82,
                     "reasons": ["2 of 2 heard songs on side A, in order", "already yours"]},
                    {"record_id": "local:77", "artist": "J.J. Cale", "title": "Okie <i>", "owned": False, "score": 0.2,
                     "reasons": ["not in your catalog yet"]}]},
    {"id": "cand-local:77", "kind": "candidate", "prompt": "Heard J.J. Cale – Okie. Is it yours?", "heard": ["Crying"],
     "evidence": ["Crying is on Okie"],
     "candidates": [{"record_id": "local:77", "artist": "J.J. Cale", "title": "Okie", "owned": False, "score": 0.5, "reasons": []}]}]}
COVERS = fixture("api", "listCoverOptions", "response.json")


def _fake(self, base, method, path, body=None, token=None, timeout=20):
    if path == "/review":
        self.calls.append((method, path, body, token))
        return 200, REVIEW
    if path.startswith("/review/"):
        self.calls.append((method, path, body, token))
        return 200, {"id": path.split("/")[2], "answer": body["answer"],
                     **({"record": {"record_id": "local:77", "artist": "J.J. Cale", "title": "Okie"}} if body.get("record") else {})}
    if path.endswith("/covers"):
        self.calls.append((method, path, body, token))
        return 200, COVERS
    if path.endswith("/cover") and method == "POST":
        self.calls.append((method, path, body, token))
        return 200, fixture("api", "setCover", "response.json")
    return _orig(self, base, method, path, body, token, timeout)


_orig = T.FakeComponents.__call__


@pytest.fixture(autouse=True)
def fake_review(monkeypatch):
    monkeypatch.setattr(T.FakeComponents, "__call__", _fake)


def test_new_routes_are_contract_operations_the_cli_can_do_too():
    T.test_every_action_is_one_admin_operation_with_a_cli_command()
    for op_id in P.routes("PICKERS").values():
        assert T.OPS[op_id]["method"] == "GET" and T.OPS[op_id]["access"] == "admin"


def test_review_page_ranks_with_reasons_one_click_answers_and_escapes(console):  # noqa: F811
    console.login()
    st, h, body = console.req("GET", "/review")
    assert st == 200 and "img-src 'self' https: data:" in h["Content-Security-Policy"]
    assert '<span class="badge">3</span>' in body                                # the nav says how many wait: 2 recordings + 1 record question
    assert "2 of 2 heard songs on side A, in order" in body and "82%" in body and "Okie &lt;i&gt;" in body
    assert 'action="/review/q-7/answer"' in body and 'name="record_id" value="rg:a5e655a1-acd0-3d4d-982a-4ab5281db04c"' in body
    assert 'src="/covers/0d78f9b40000.jpg"' in body and "This one (adds it)" in body
    assert 'action="/review/cand-local%3A77/answer"' in body and "Mine – add it" in body and 'value="not_mine"' in body
    assert 'href="/records/rg%3Aa5e655a1-acd0-3d4d-982a-4ab5281db04c/covers"' in body
    assert 'href="/questions"' not in body and 'href="/candidates"' not in body   # merged into Review


def test_review_answers_go_through_answer_review(console):  # noqa: F811
    console.login()
    tok = console.csrf()
    st, h, _ = console.req("POST", "/review/q-7/answer", {"csrf": tok, "answer": "record", "record_id": "local:77", "side": "a"})
    assert st == 303 and "/review?" in h["Location"]
    console.req("POST", "/review/cand-local%3A77/answer", {"csrf": tok, "answer": "not_mine"})
    calls = [(m, p, b) for m, p, b, _ in console.fake.calls if m == "POST"]
    assert ("POST", "/review/q-7/answer", {"answer": "record", "record": {"record_id": "local:77", "side": "A"}}) in calls
    assert ("POST", "/review/cand-local%3A77/answer", {"answer": "not_mine"}) in calls
    _, h, _ = console.req("POST", "/review/q-7/answer", {"csrf": tok, "answer": "maybe"})
    assert "err=1" in h["Location"]                                              # never reaches the catalog


def test_cover_picker_lists_options_and_picks_one_by_id(console):  # noqa: F811
    console.login()
    rid = "rg%3A0d78f9b4-0000-4000-8000-000000000001"
    st, _, body = console.req("GET", f"/records/{rid}/covers")
    assert st == 200 and "Front (the album)" in body and 'value="caa-release-group-0"' in body and "in use" in body
    assert 'referrerpolicy="no-referrer"' in body
    st, h, _ = console.req("POST", f"/records/{rid}/cover", {"csrf": console.csrf(), "option": "caa-release-group-0"})
    assert st == 303 and h["Location"].startswith("/review?msg=")                 # done: back where you came from
    assert "Cover set: Joy Division" in urllib.parse.unquote(h["Location"]) and "picking one takes you back to Review" in body
    assert ("POST", f"/records/{rid}/cover", {"option": "caa-release-group-0"}) in [(m, p, b) for m, p, b, _ in console.fake.calls]
    _, h, _ = console.req("POST", f"/records/{rid}/cover", {"csrf": console.csrf(), "option": "https://evil.example/x.jpg"})
    assert "err=1" in h["Location"] and h["Location"].startswith(f"/records/{rid}/covers?")   # failed: stay and pick again


def test_working_through_records_without_a_cover_moves_on_after_each_pick(console):  # noqa: F811
    console.login()
    _, _, body = console.req("GET", "/review")
    assert 'href="/nocover/next"' in body and 'href="/records/local%3A7/covers?from=nocover"' in body
    _, h, _ = console.req("GET", "/nocover/next")
    assert h["Location"] == "/records/local%3A7/covers?from=nocover"           # Mountain, then Various (list order)
    _, _, page = console.req("GET", h["Location"])
    assert "Skip – next record" in page and 'name="from" value="nocover"' in page and "2 without a cover" in page
    _, h, _ = console.req("GET", "/nocover/next?after=local%3A7")              # skipped
    assert h["Location"] == "/records/discogs%3A123456/covers?from=nocover"
    st, h, _ = console.req("POST", "/records/local%3A7/cover", {"csrf": console.csrf(), "option": "caa-release-group-0", "from": "nocover"})
    assert st == 303 and h["Location"].startswith("/nocover/next?after=local%3A7&msg=Cover")
    _, h, _ = console.req("GET", "/nocover/next?after=discogs%3A123456&msg=Cover%20set.")
    assert h["Location"].startswith("/review?msg=") and "last record without a cover" in urllib.parse.unquote(h["Location"])


def test_covers_are_proxied_from_the_catalog(console, monkeypatch):  # noqa: F811
    seen = {}

    class R(io.BytesIO):
        status, headers = 200, {"Content-Type": "image/jpeg", "Content-Length": "4"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_open(req):
        seen["url"] = req.full_url
        return R(b"JPEG")                       # (the rig decodes bodies as text)

    monkeypatch.setattr(S.Api, "_open", staticmethod(fake_open))
    console.login()
    st, h, body = console.req("GET", "/covers/0d78f9b40000.jpg")
    assert st == 200 and h["Content-Type"] == "image/jpeg" and seen["url"].endswith("/covers/0d78f9b40000.jpg")
    assert console.req("GET", "/covers/..%2Fsecret")[0] == 404


def test_cli_review_lists_ranked_guesses_and_answers_the_nth(monkeypatch):
    sent = []

    def call(base, method, path, body=None, token=None, timeout=900):
        sent.append((method, path, body))
        if method == "GET":
            return 200, REVIEW
        return 200, {"id": "q-7", "answer": "record", "record": {"record_id": "local:77", "artist": "J.J. Cale", "title": "Okie"}}

    monkeypatch.setattr(cli, "call", call)
    monkeypatch.setenv("NEEDLESTACK_ADMIN_TOKEN", "t")
    out = io.StringIO()
    assert cli.main(["review"], out=out) == 0
    assert "1. J.J. Cale - Naturally, side A  82%" in out.getvalue() and "2 to review" in out.getvalue()
    assert cli.main(["review", "q-7", "2"], out=io.StringIO()) == 0
    assert sent[-1] == ("POST", "/review/q-7/answer", {"answer": "record", "record": {"record_id": "local:77"}})
    cli.main(["review", "cand-local:77", "not-mine"], out=io.StringIO())
    assert sent[-1][2] == {"answer": "not_mine"}


def test_review_plays_the_recording_of_an_unnamed_play(console):  # noqa: F811
    console.login()
    _, _, body = console.req("GET", "/review")
    assert 'src="/takes/418/audio"' in body and body.count("<audio") == 2          # one per recording (418 + the overlong take)


def test_which_side_items_are_side_buttons_naming_the_record():
    from needlestack.catalog.console import _record
    it = {"id": "q-8", "kind": "which_side", "play_id": 41, "prompt": "Which side?", "heard": [],
          "candidates": [{"record_id": "local:12", "artist": "Smokey Robinson", "title": "Theme from Big Time", "owned": True,
                          "score": 0.9, "reasons": []}],
          "sides": [{"side": "A", "title": "Theme from Big Time"}, {"side": "B", "title": "Theme from Big Time (instrumental?)"}]}
    html = RV.review_card(it, "tok")
    assert html.count('name="record_id" value="local:12"') == 2 and 'name="side" value="B"' in html
    assert 'placeholder="Album"' not in html and 'action="/review/q-8/answer"' in html
    assert _record({"answer": "record", "record_id": "local:12", "side": "b"}) == \
        {"answer": "record", "record": {"record_id": "local:12", "side": "B"}}


def test_an_auto_added_record_is_confirmed_in_one_click():
    it = {"id": "q-5", "kind": "confirm_record", "play_id": 72, "heard": [],
          "prompt": "Added The Notorious B.I.G. - Ready to Die automatically (4 songs in tracklist order (B1-B5)). Right?",
          "candidates": [{"record_id": "rg:5afcfeac-118a-35e6-af0d-35ec9003354d", "artist": "The Notorious B.I.G.",
                          "title": "Ready to Die", "owned": True, "score": 0.9, "reasons": []}]}
    html = RV.review_card(it, "tok")
    yes = html.split(">This one<")[0].rsplit("<form", 1)[1]
    assert 'name="answer" value="record"' in yes and 'name="record_id" value="rg:5afcfeac-118a-35e6-af0d-35ec9003354d"' in yes
    assert 'name="artist"' not in yes                                          # no typing for a right answer
    for a in ("undo", "guest"):
        assert f'name="answer" value="{a}"' in html
    assert "It was something else" in html and 'name="artist" placeholder="Artist" required' in html


def test_a_guests_record_card_offers_the_same_pickers_and_says_what_each_does():
    it = {**REVIEW["items"][0], "lookup": {"status": "done", "options": [
        {"ref": "rg:found", "artist": "J.J. Cale", "title": "Troubadour", "score": 0.6, "source": "musicbrainz", "reasons": []},
        {"ref": "rg:a5e655a1-acd0-3d4d-982a-4ab5281db04c", "record_id": "rg:a5e655a1-acd0-3d4d-982a-4ab5281db04c",
         "artist": "J.J. Cale", "title": "Naturally", "score": 0.8, "source": "catalog", "reasons": []}]}}
    import html as H
    out = RV.review_card(it, "tok")
    g = out.split('<details class="guest">')[1].split("</details>")[0]
    txt = H.unescape(g)
    assert "A guest's: J.J. Cale – Okie <i>" in txt and 'name="record_id" value="local:77"' in g   # a guess not yours
    assert "A guest's: J.J. Cale – Troubadour" in txt and 'name="ref" value="rg:found"' in g       # a lookup's find
    assert "Naturally" not in txt                                          # yours: a guest's answer would refuse it
    assert 'href="/find?item=q-7&amp;guest=1"' in g
    assert 'name="answer" value="guest"' in g and 'placeholder="Guest\'s artist" required' in g
    assert "Label it as the guest's record" in txt and "Just note it: no record" in txt
    assert "within 5 minutes" in txt and "exported to Plex" in txt         # what naming it does, and when
    assert "won't reach Plex unless a record is given" in txt              # ... and what not naming it does
    inner = RV.review_card(it, "tok", inner=True)                          # inside a recording's card: typing it in too
    assert "Label it as the guest's record" in inner


def test_a_confirm_cards_guest_answer_marks_the_added_record_or_names_another():
    it = {"id": "q-5", "kind": "confirm_record", "play_id": 72, "heard": [], "prompt": "Added X - Y automatically. Right?",
          "candidates": [{"record_id": "rg:y", "artist": "X", "title": "Y", "owned": True, "score": 0.9, "reasons": []}]}
    import html as H
    g = H.unescape(RV.review_card(it, "tok").split('<details class="guest">')[1].split("</details>")[0])
    assert "It's this one, a guest's" in g and "Keeps it in the catalog as a guest's record now" in g
    assert "Just note it" not in g and "A guest's: X – Y" not in g


def test_which_side_and_candidate_cards_have_no_guest_record_picker():
    side = {"id": "q-8", "kind": "which_side", "prompt": "Which side?", "heard": [], "sides": [{"side": "A", "title": "a"}],
            "candidates": [{"record_id": "local:12", "artist": "A", "title": "B", "owned": True, "score": 1, "reasons": []}]}
    assert '<details class="guest">' not in RV.review_card(side, "tok")
    assert '<details class="guest">' not in RV.review_card(REVIEW["items"][1], "tok")


def test_a_guests_record_answer_from_the_console(console):  # noqa: F811
    console.login()
    tok = console.csrf()
    st, h, _ = console.req("POST", "/review/q-7/answer", {"csrf": tok, "answer": "guest", "artist": " J.J. Cale ",
                                                         "title": "Okie", "side": "b"})
    assert st == 303 and "guest" in urllib.parse.unquote_plus(h["Location"])
    console.req("POST", "/review/q-7/answer", {"csrf": tok, "answer": "guest", "ref": "rg:found"})
    console.req("POST", "/review/q-7/answer", {"csrf": tok, "answer": "guest"})
    calls = [b for m, p, b, _ in console.fake.calls if m == "POST" and p == "/review/q-7/answer"]
    assert calls == [{"answer": "guest", "record": {"artist": "J.J. Cale", "title": "Okie", "side": "B"}},
                     {"answer": "guest", "record": {"ref": "rg:found"}}, {"answer": "guest"}]

