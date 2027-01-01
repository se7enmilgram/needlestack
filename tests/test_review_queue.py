"""Decision 88: Review is one queue (a recording's archive card and the question about its play together), cards you
acted on stay hidden while the change works through, and any filed take can be unfiled."""
import html
import json
import re

import needlestack.contracts as vc
from needlestack.archive import server
from needlestack.archive.keeper import Keeper
import needlestack.catalog.console as CP
from needlestack.catalog.console.decided import HIDE_S, Decided
from needlestack.identifier import joins
from test_archive import kept
from test_archive_server import NOW, RID, arch, svc_for  # noqa: F401
from test_console import console  # noqa: F401
import pytest
import test_console as T
import test_console_review as TR
import needlestack.catalog.console.review as RV


@pytest.fixture(autouse=True)
def fake_review(monkeypatch):
    monkeypatch.setattr(T.FakeComponents, "__call__", TR._fake)


def body_of(console, path="/review"):
    st, _, body = console.req("GET", path)
    assert st == 200
    return html.unescape(body)


def test_a_recording_and_the_question_about_it_are_one_card(console):  # noqa: F811
    console.login()
    body = body_of(console)
    assert body.count('src="/takes/418/audio"') == 1                       # q-7 is about play 418: one card
    card = next(c for c in body.split('<div class="card">') if 'src="/takes/418/audio"' in c)
    assert 'action="/review/q-7/answer"' in card and 'action="/takes/418/session"' in card
    assert "Records heard that aren't in your catalog" in body                # the candidate: a record question


def test_every_card_names_its_take(console):  # noqa: F811
    console.login()
    body = body_of(console)
    card = next(c for c in body.split('<div class="card">') if 'src="/takes/418/audio"' in c)
    assert "take 418" in card


def test_a_candidate_card_names_its_take_and_says_not_mine_removes_it():
    from needlestack.console import pages
    it = {"id": "cand-x", "kind": "candidate", "prompt": "Is A - B yours?", "heard": ["Song"], "heard_on": 3,
          "candidates": [], "evidence": ["Song is on B"]}
    out = html.unescape(RV.review_card(it, "tok"))
    assert "heard on take 3" in out and "Not mine – remove it" in out and "Removes this card now" in out


def test_there_is_no_unfiled_page(console):  # noqa: F811
    console.login()
    assert console.req("GET", "/unfiled")[0] == 404
    assert '<a href="/unfiled">' not in body_of(console)


def test_acting_hides_the_card_until_it_happens_then_marks_it(console, monkeypatch):  # noqa: F811
    console.login()
    tok = console.csrf()
    st, h, _ = console.req("POST", "/review/q-7/answer", {"csrf": tok, "answer": "guest"})
    assert st == 303 and h["Location"].startswith("/review")
    body = body_of(console)
    assert 'src="/takes/418/audio"' not in body.split("Recently decided")[1]                # hidden: no player, no choices
    assert "Recently decided" in body and "Show it again" in body
    d = console.con.decided
    at = d.get("rec:418")["at"]
    d.clock = lambda: at + HIDE_S + 60                                     # half an hour on, still there
    body = body_of(console)
    assert 'src="/takes/418/audio"' in body and "It hasn't happened yet" in body
    console.fake.incoming = {"takes": [t for t in console.fake.incoming["takes"] if t["take"] != "418"]}
    monkeypatch.setattr(TR, "REVIEW", {"items": TR.REVIEW["items"][1:]})   # and the question is answered: done
    body_of(console)
    assert d.get("rec:418") is None


def test_show_it_again_puts_the_card_back(console):  # noqa: F811
    console.login()
    tok = console.csrf()
    console.req("POST", "/takes/418/session", {"csrf": tok})
    assert "Show it again" in body_of(console)
    st, h, _ = console.req("POST", "/decided/forget", {"csrf": tok, "key": "rec:418,item:q-7"})
    assert st == 303 and "card%20is%20back" in h["Location"]
    assert 'action="/takes/418/session"' in body_of(console)
    assert console.req("POST", "/decided/forget", {"csrf": "nope", "key": "rec:418"})[0] == 403


def test_the_badge_counts_what_review_shows(console):  # noqa: F811
    console.login()
    n = CP.review_count(console.con, fresh=True)
    console.req("POST", "/takes/418/session", {"csrf": console.csrf()})
    assert CP.review_count(console.con, ) == n - 1


def test_a_skipped_candidate_comes_back_without_a_mark():
    now = [1000.0]
    d = Decided("/nonexistent/decided.json", clock=lambda: now[0])
    d._save = lambda: None
    d.add(["item:cand-x"], "Skipped.", quiet=True)
    d.add(["rec:5", "item:q-1"], "Named.")
    assert d.hidden("item:cand-x") and d.hidden("item:q-1") and d.hidden("rec:5")
    now[0] += HIDE_S + 1
    assert not d.hidden("item:cand-x") and d.stale("item:cand-x") is None and d.stale("rec:5")
    d.settle({"rec:5"})
    assert d.get("item:q-1") is None and d.get("rec:5")


def test_accept_all_leaves_too_long_recordings_to_their_own_cards(console):  # noqa: F811
    import time as _t
    from test_console_review_takes import MIX, PAV
    console.fake.incoming = {"takes": MIX}
    console.con._catalog = (_t.time(), [PAV])
    console.login()
    body = body_of(console)
    assert "1 set aside but labelled with a record and side" in body and "Accept all 1" in body
    assert "Too-long recordings aren't included" in body
    long_ = dict(MIX[1], seconds=2900.0, music_s=2900.0)
    console.fake.incoming = {"takes": [long_]}
    body = body_of(console)
    assert "more than any vinyl side holds" in body and "longer than any vinyl side" in body


def test_every_filed_take_can_be_told_it_isnt_this_record(console):  # noqa: F811
    console.login()
    rid = json.loads((vc.EXAMPLES / "api" / "listTakes" / "response.json").read_text())["record_id"]
    st, _, body = console.req("GET", "/library/record?id=" + rid)
    assert st == 200 and body.count("Not this record…") >= 2               # the master too
    take = re.search(r'action="/takes/([^/"]+)/unfile"', body).group(1)
    st, h, _ = console.req("POST", f"/takes/{take}/unfile", {"csrf": console.csrf(), "then": "session",
                                                             "back": "/library/record?id=" + rid})
    assert st == 303 and console.fake.calls[-1][:3] == ("POST", f"/takes/{take}/unfile", {"then": "session"})


# ---------- the archive side ----------

def test_unfile_sets_the_play_aside_then_moves_the_master_back(arch, tmp_path):  # noqa: F811
    asked = []
    s = svc_for(arch)
    s.reject = lambda play, why: asked.append((play, why)) or (True, "200")
    assert s.pinTake("2")[0] == 200
    code, b = s.unfileTake("2", {"then": "review"})
    assert code == 200 and b["unfiled"] and b["record_id"] == RID and not vc.errors("api#/$defs/take_changed", b)
    assert asked == [("2", f"not {RID} side A: unfiled by hand")]
    assert not (arch / "masters" / "local_1" / "A" / "pin.json").exists() and (arch / "incoming" / "take-2.json").exists()
    m = json.loads((arch / "incoming" / "take-2.json").read_text())
    assert m["status"] == "set_aside" and m["unfiled"]["record_id"] == RID
    code, page = s.listIncoming()
    t = next(x for x in page["takes"] if x["take"] == "2")
    assert t["why"] == "set_aside" and t["unfiled"]["side"] == "A" and joins.acceptable(t) is None
    assert not vc.errors("api#/$defs/incoming_page", page)
    Keeper(arch).run(now=NOW, index={"2": {"status": "set_aside", "record_id": RID, "side": "A"}})
    assert kept(arch)["2"] is None and (arch / "incoming" / "take-2.json").exists()       # the keeper leaves it there


def test_nothing_moves_when_the_fingerprint_store_says_no(arch):  # noqa: F811
    s = svc_for(arch)
    s.reject = lambda play, why: (False, "404 no play 2")
    assert s.unfileTake("2")[0] == 502 and kept(arch)["2"] == "best"
    s.reject = None
    assert s.unfileTake("2")[0] == 503
    s.reject = lambda play, why: (True, "")
    assert s.unfileTake("nope")[0] == 404


def test_unfile_then_delete(arch):  # noqa: F811
    s = svc_for(arch)
    s.reject = lambda play, why: (True, "")
    code, b = s.unfileTake("1", {"then": "delete"})
    assert code == 200 and b["deleted"] and not (arch / "incoming" / "take-1.json").exists()


def test_the_request_contract():
    assert not vc.errors("api#/$defs/take_unfile_request", {"then": "session", "title": "45s"})
    assert vc.errors("api#/$defs/take_unfile_request", {"then": "shred"})
    assert server.ArchiveService.__init__.__code__.co_varnames[:5] == ("self", "cfg", "clock", "encode", "reject")
