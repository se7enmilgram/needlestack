"""Review's recordings (decisions 81, 88: the old Unfiled page is part of Review): what the archive hasn't filed, by ear."""
import io

from needlestack.console.client import Api
from test_console import console  # noqa: F401
import needlestack.catalog.console.review as RV


def test_unfiled_page_says_why_and_offers_the_choices(console):  # noqa: F811
    console.login()
    st, _, body = console.req("GET", "/review")
    assert st == 200 and "Too long for its side" in body and "34.1 min of music" in body and "Nothing named it" in body
    assert 'src="/takes/1765900000/audio"' in body and 'action="/takes/1765900000/session"' in body
    assert 'action="/takes/1765900000/file"' in body                                 # labelled with a side: file it anyway
    assert "Its audio exists nowhere else." in body and "A session holds a copy." in body


def test_unfiled_actions_go_to_the_archive(console):  # noqa: F811
    console.login()
    tok = console.csrf()
    st, h, _ = console.req("POST", "/takes/1765900000/session", {"csrf": tok, "title": " A live set "})
    assert st == 303 and h["Location"].startswith("/review")
    assert console.fake.calls[-1][:3] == ("POST", "/takes/1765900000/session", {"title": "A live set"})
    console.req("POST", "/takes/1765900000/file", {"csrf": tok})
    assert console.fake.calls[-1][:2] == ("POST", "/takes/1765900000/file")
    st, h, _ = console.req("POST", "/takes/418/delete", {"csrf": tok, "back": "/review"})
    assert console.fake.calls[-1][:2] == ("DELETE", "/takes/418") and h["Location"].startswith("/review")
    st, h, _ = console.req("POST", "/plays/418/restore", {"csrf": tok, "back": "/review"})
    assert h["Location"].startswith("/review")




def test_take_audio_streams_through_with_ranges(console, monkeypatch):  # noqa: F811
    seen = []

    class Resp(io.BytesIO):
        status = 206
        headers = {"Content-Type": "audio/flac", "Content-Length": "4", "Accept-Ranges": "bytes", "Content-Range": "bytes 4-7/100"}

    def fake_open(req):
        seen.append((req.full_url, req.get_header("Authorization"), req.get_header("Range")))
        return Resp(b"abcd")
    monkeypatch.setattr(Api, "_open", staticmethod(fake_open))
    console.login()
    st, h, body = console.req("GET", "/takes/418/audio", headers={"Range": "bytes=4-7"})
    assert st == 206 and body == "abcd" and h["Content-Range"] == "bytes 4-7/100" and h["Accept-Ranges"] == "bytes"
    assert seen == [("http://archive:8089/takes/418/audio", "Bearer admin-tok", "bytes=4-7")]
    console.req("GET", "/takes/418/audio", headers={"Range": "bytes=0-1, 5-6"})                       # odd ranges aren't passed on
    assert seen[-1][2] is None


def test_the_page_lets_the_player_load_its_audio(console):  # noqa: F811
    console.login()
    _, h, _ = console.req("GET", "/review")
    assert "media-src 'self'" in h["Content-Security-Policy"]          # default-src none blocks <audio> otherwise


def test_an_unidentified_recording_can_be_named_by_ear(console):  # noqa: F811
    console.login()
    _, _, body = console.req("GET", "/review")
    assert 'action="/plays/418/label"' in body and '<datalist id="ns-albums">' in body
    assert 'action="/plays/1765900000/label"' in body                         # labelled wrongly: name it again
    tok = console.csrf()
    st, h, _ = console.req("POST", "/plays/418/label", {"csrf": tok, "record_id": "rg:0d78f9b4-0000-4000-8000-000000000001", "side": "b"})
    assert st == 303 and h["Location"].startswith("/review")
    assert console.fake.calls[-1][:3] == ("POST", "/plays/418/label", {"record_id": "rg:0d78f9b4-0000-4000-8000-000000000001", "side": "B"})


def test_records_with_the_same_name_can_be_told_apart():
    from needlestack.console import pages
    albums = [{"id": "unresolved:link wray|rumble", "artist": "Link Wray", "title": "Rumble"},
              {"id": "discogs:26055802", "artist": "Link Wray", "title": "Rumble"}]
    take = {"take": "9", "why": "unidentified", "recorded": "2026-12-15T02:10:00Z", "seconds": 60.0, "status": "unknown",
            "songs": [], "only_copy": True}
    body = RV.queue([], [take], "c", albums=albums)
    assert "Link Wray – Rumble · discogs 26055802" in body and "Link Wray – Rumble · unresolved link wray|ru" in body


# ---------- decision 82: back-to-back recordings of one side, joined ----------
PAV = {"id": "rg:261b884c-b560-4cb1-bc3c-de192a3d6f69", "artist": "Luciano Pavarotti", "title": "O Holy Night",
       "tracks": [{"n": "A1", "title": "Cantique Noël (O Holy Night)"}, {"n": "A2", "title": "Pietà Signore"},
                  {"n": "A3", "title": "Panis Angelicus"}, {"n": "A4", "title": "Qual'ciglio Candido (Parola Quinta)"},
                  {"n": "A5", "title": "Ave Maria"}, {"n": "B1", "title": "Agnus Dei"}]}
PA = "Luciano Pavarotti, National Philharmonic Orchestra & Kurt Herbert Adler"


def _take(take, start, end, songs, why="waiting"):
    return {"take": take, "why": why, "recorded": start, "ended": end, "seconds": 300.0, "status": "pending",
            "record_id": None, "side": None, "songs": [s for _, s in songs], "only_copy": True,
            "marks": [{"t": t, "title": s, "artist": PA} for t, s in songs]}


SPLIT = [_take("510", "2026-12-24T23:26:03Z", "2026-12-24T23:28:11Z", [(-147.0, "O Holy Night")]),
         _take("511", "2026-12-24T23:27:51Z", "2026-12-24T23:40:22Z", [(-2.0, "Pietà, Signore"), (490.0, "Panis Angelicus, Op. 12/v")]),
         _take("512", "2026-12-24T23:40:05Z", "2026-12-24T23:44:45Z", []),
         _take("513", "2026-12-24T23:44:43Z", "2026-12-24T23:48:51Z", [(-8.0, "Ave Maria, D. 839 (Arr. Gamley)")]),
         _take("529", "2026-12-25T07:49:53Z", "2026-12-25T07:54:40Z", [(-4.0, "Gesù Bambino")])]


def test_back_to_back_takes_whose_songs_fit_one_side_are_offered_as_one():
    from needlestack.identifier import joins
    got = joins.suggest(SPLIT, [PAV])
    assert got == [{"takes": ["510", "511", "512", "513"], "record_id": PAV["id"], "side": "A",
                    "record": "Luciano Pavarotti – O Holy Night",
                    "songs": ["O Holy Night", "Pietà, Signore", "Panis Angelicus, Op. 12/v", "Ave Maria, D. 839 (Arr. Gamley)"]}]
    assert [len(c) for c in joins.chains(SPLIT)] == [4]                      # 529 came hours later: not part of it


def test_takes_that_don_t_fit_one_side_aren_t_offered():
    from needlestack.identifier import joins
    wrong = [dict(SPLIT[0]), dict(SPLIT[1], marks=[{"t": 0.0, "title": "Agnus Dei", "artist": PA}])]   # A1 then B1
    assert joins.suggest(wrong, [PAV]) == []
    assert joins.suggest(SPLIT[:2], []) == []                                # nothing in the catalog


def test_the_unfiled_page_offers_the_join_and_sends_it(console):  # noqa: F811
    console.fake.incoming = {"takes": [dict(SPLIT[0], why="set_aside", status="set_aside")] + SPLIT[1:]}
    console.con._catalog = (None, None)
    import time as _t
    console.con._catalog = (_t.time(), [PAV])
    console.login()
    _, _, body = console.req("GET", "/review")
    assert "With the next 3 recording(s) this fits" in body and 'action="/plays/510/join"' in body
    assert 'name="plays" value="511,512,513"' in body and "join them there" in body
    assert "Bring the play back" in body                                      # one choice among the card's others
    tok = console.csrf()
    st, h, _ = console.req("POST", "/plays/510/join", {"csrf": tok, "plays": "511,512,513", "record_id": PAV["id"], "side": "a"})
    assert st == 303 and h["Location"].startswith("/review")
    assert console.fake.calls[-1][:3] == ("POST", "/plays/510/join", {"plays": [511, 512, 513], "record_id": PAV["id"], "side": "A"})


def test_any_take_can_be_joined_with_the_next_by_hand(console):  # noqa: F811
    console.fake.incoming = {"takes": [dict(t, marks=[], songs=[]) for t in SPLIT[:2]]}
    console.login()
    _, _, body = console.req("GET", "/review")
    assert 'action="/plays/510/join"' in body and 'name="plays" value="511"' in body and "Join with the next recording" in body


def test_a_run_of_pending_plays_isn_t_a_card_with_one_choice(console):  # noqa: F811
    import time as _t
    console.fake.incoming = {"takes": SPLIT}
    console.con._catalog = (_t.time(), [PAV])
    console.login()
    _, _, body = console.req("GET", "/review")
    assert "this fits" not in body and 'name="plays" value="511,512,513"' not in body   # the store joins those itself


# ---------- accept what's labelled, clear out what nothing identified ----------
def _u(take, why, rid=None, side=None, songs=(), start="2026-12-20T10:00:00Z", end="2026-12-20T10:05:00Z", only=True):
    return {"take": take, "why": why, "recorded": start, "ended": end, "seconds": 300.0,
            "status": {"set_aside": "set_aside", "unidentified": "unknown"}.get(why, "pending"),
            "record_id": rid, "side": side, "songs": list(songs), "marks": [{"t": 1.0, "title": s} for s in songs],
            "only_copy": only}


MIX = [_u("1", "set_aside", PAV["id"], "A", ["Agnus Dei"], "2026-12-20T09:00:00Z", "2026-12-20T09:10:00Z"),
       _u("2", "overlong", PAV["id"], "B", ["Agnus Dei"], "2026-12-20T11:00:00Z", "2026-12-20T11:40:00Z"),
       _u("3", "unidentified", start="2026-12-20T13:00:00Z", end="2026-12-20T13:05:00Z"),
       _u("4", "waiting", start="2026-12-20T15:00:00Z", end="2026-12-20T15:05:00Z", only=False),
       _u("5", "waiting", songs=["O Holy Night"], start="2026-12-20T17:00:00Z", end="2026-12-20T17:05:00Z"),
       _u("6", "waiting", start="2026-12-20T17:05:30Z", end="2026-12-20T17:09:00Z"),       # right after 5: a piece
       _u("7", "set_aside", start="2026-12-20T19:00:00Z", end="2026-12-20T19:05:00Z")]     # set aside, unnamed


def test_a_guests_record_is_accepted_like_any_other():
    """Accept all: a take labelled with a guest's record (visitor) fits its side like one of yours."""
    from needlestack.identifier import joins
    yours, guests = [dict(PAV, kind="LP")], [dict(PAV, kind="LP", visitor=True)]
    assert [t["take"] for t in joins.accept_all(MIX, yours)] == [t["take"] for t in joins.accept_all(MIX, guests)] == ["1"]

def test_what_accepting_does_and_what_a_flush_takes():
    from needlestack.identifier import joins
    assert [(t["take"], joins.acceptable(t)) for t in MIX if joins.acceptable(t)] == [("1", "restore"), ("2", "file")]
    live_set = dict(MIX[0], seconds=2046.0, music_s=2046.0)        # 2026-12-21: a set that ended on a 7"
    assert joins.acceptable(live_set, lambda rid, side: 600.0) is None
    assert joins.acceptable(MIX[0], lambda rid, side: 600.0) == "restore"
    assert [t["take"] for t in joins.flushable(MIX)] == ["3", "4"]       # not 6 (next to 5), not 7 (a person's choice)


def test_the_unfiled_page_accepts_all_and_flushes_in_one_go(console):  # noqa: F811
    import time as _t
    console.fake.incoming = {"takes": MIX}
    console.con._catalog = (_t.time(), [PAV])
    console.login()
    _, _, body = console.req("GET", "/review")
    assert "1 set aside but labelled with a record and side" in body and "Accept all 1" in body   # decision 88: restores only
    assert "Accept as Luciano Pavarotti – O Holy Night side A" in body and 'action="/plays/1/restore"' in body
    assert "File under Luciano Pavarotti – O Holy Night side B now" in body
    assert "2 nothing identified" in body and "Move these 2 to the trash" in body and "1 exist nowhere else" in body
    assert "Bring the play back" in body                                  # take 7: set aside, unnamed
    tok = console.csrf()
    n = len(console.fake.calls)
    st, h, _ = console.req("POST", "/review/accept", {"csrf": tok, "takes": "1,2,3"})
    assert st == 303 and "Accepted%201" in h["Location"]
    sent = [c[:2] for c in console.fake.calls[n:] if c[0] == "POST"]
    assert sent == [("POST", "/plays/1/restore")]          # 2 files by hand, on its own card; 3 isn't labelled
    n = len(console.fake.calls)
    st, h, _ = console.req("POST", "/review/trash-unidentified", {"csrf": tok, "takes": "3,6,7"})  # 4 wasn't on the page
    assert st == 303 and "Moved%201" in h["Location"]
    assert [c[:2] for c in console.fake.calls[n:] if c[0] == "DELETE"] == [("DELETE", "/takes/3")]


def test_bulk_actions_need_the_form_token(console):  # noqa: F811
    console.login()
    st, _, _ = console.req("POST", "/review/trash-unidentified", {"csrf": "nope", "takes": "3"})
    assert st == 403


def test_the_cli_accepts_and_flushes_like_the_console(monkeypatch):
    import io
    from needlestack import cli
    sent = []

    def call(base, method, path, body=None, token=None, timeout=900):
        if path == "/incoming":
            return 200, {"takes": MIX}
        if path == "/catalog.json":
            return 200, {"albums": [PAV]}
        if path == "/review":                            # decision 98: a play Review asks about is never flushed
            return 200, {"items": [{"id": "q-1", "kind": "what_record", "play_id": 99}]}
        sent.append((base, method, path))
        return 200, {}
    monkeypatch.setattr(cli, "call", call)
    monkeypatch.setenv("NEEDLESTACK_ADMIN_TOKEN", "t")
    out = io.StringIO()
    assert cli.main(["unfiled", "--accept"], out=out) == 0 and "accepted 1 of 1" in out.getvalue()
    assert [(m, p) for _, m, p in sent] == [("POST", "/plays/1/restore")]   # as the console: 2 (too long) by hand
    sent.clear()
    out = io.StringIO()
    assert cli.main(["unfiled", "--flush"], out=out) == 0 and "deleted 2 of 2" in out.getvalue()
    assert [(m, p) for _, m, p in sent] == [("DELETE", "/takes/3"), ("DELETE", "/takes/4")]


def test_every_unfiled_choice_says_what_it_does_and_when(console):  # noqa: F811
    import re
    import time as _t
    console.fake.incoming = {"takes": MIX}
    console.con._catalog = (_t.time(), [PAV])
    console.login()
    _, _, body = console.req("GET", "/review")
    body = body[body.index("recording(s) to sort"):body.index("</main>")]   # the page, not the nav bar or the magnifier
    rows = re.findall(r'<div class="row">(<form.*?</form>)<span class="muted">([^<]+)</span></div>', body, re.S)
    buttons = re.findall(r"<button[^>]*>([^<]+)</button>", body)
    explained = {re.search(r"<button[^>]*>([^<]+)</button>", f).group(1) for f, _ in rows}
    assert set(buttons) <= explained                                              # no button without its sentence
    for _, note in rows:
        assert re.search(r"\bnow\b|within 5 minutes|a minute or two", note), note      # ... and its timescale


def test_a_decided_take_says_so_and_offers_nothing(console):  # noqa: F811
    import time as _t
    done = dict(MIX[0], coming={"what": "file", "record_id": PAV["id"], "side": "A"})
    console.fake.incoming = {"takes": [done, MIX[2]]}
    console.con._catalog = (_t.time(), [PAV])
    console.login()
    _, _, body = console.req("GET", "/review")
    import html
    body = html.unescape(body)
    assert "Decided: filed under Luciano Pavarotti – O Holy Night side A at the archive keeper's next run" in body
    assert 'action="/plays/1/restore"' not in body and "labelled with a record and side" not in body


def test_incomplete_sides_can_all_be_deleted(console):  # noqa: F811
    import time as _t
    cut = dict(_u("8", "incomplete", PAV["id"], "A", ["O Holy Night"]), short={"why": "18.3 min of music, the side is 25.0"})
    console.fake.incoming = {"takes": [cut] + MIX[2:3]}
    console.con._catalog = (_t.time(), [PAV])
    console.login()
    _, _, body = console.req("GET", "/review")
    assert "1 incomplete side(s)" in body and "Part of a side" in body and "18.3 min of music" in body
    assert "File under Luciano Pavarotti – O Holy Night side A now anyway" in body
    n = len(console.fake.calls)
    st, h, _ = console.req("POST", "/review/trash-incomplete", {"csrf": console.csrf(), "takes": "8,3"})
    assert st == 303 and "Moved%201" in h["Location"]
    assert [c[:2] for c in console.fake.calls[n:] if c[0] == "DELETE"] == [("DELETE", "/takes/8")]


def test_accept_all_refuses_without_the_catalog_in_the_cli_and_the_console(monkeypatch, console):  # noqa: F811
    import io
    from needlestack import cli
    sent = []

    def call(base, method, path, body=None, token=None, timeout=900):
        if path == "/incoming":
            return 200, {"takes": MIX}
        if path == "/catalog.json":
            raise cli.Unreachable("catalog: connection refused")
        sent.append((method, path))
        return 200, {}
    monkeypatch.setattr(cli, "call", call)
    monkeypatch.setenv("NEEDLESTACK_ADMIN_TOKEN", "t")
    out = io.StringIO()
    assert cli.main(["unfiled", "--accept"], out=out) == 1
    assert "the catalog didn't answer" in out.getvalue() and sent == []
    import time as _t
    console.fake.incoming = {"takes": MIX}
    console.con._catalog = (_t.time(), None)              # the catalog can't be read
    console.login()
    n = len(console.fake.calls)
    st, h, _ = console.req("POST", "/review/accept", {"csrf": console.csrf(), "takes": "1"})
    assert st == 303 and "Nothing%20accepted" in h["Location"]
    assert not [c for c in console.fake.calls[n:] if c[0] == "POST"]
