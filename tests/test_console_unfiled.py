"""The console's Unfiled page and Review's player (decision 81): recordings the archive hasn't filed, by ear."""
import io

from needlestack.console.client import Api
from test_console import console  # noqa: F401


def test_unfiled_page_says_why_and_offers_the_choices(console):  # noqa: F811
    console.login()
    st, _, body = console.req("GET", "/unfiled")
    assert st == 200 and "Too long for its side" in body and "34.1 min of music" in body and "Nothing named it" in body
    assert 'src="/takes/1765900000/audio"' in body and 'action="/takes/1765900000/session"' in body
    assert 'action="/takes/1765900000/file"' in body                                 # labelled with a side: file it anyway
    assert "Its audio exists nowhere else." in body and "A session holds a copy." in body
    assert '<a href="/unfiled">Unfiled</a>' in body


def test_unfiled_actions_go_to_the_archive(console):  # noqa: F811
    console.login()
    tok = console.csrf()
    st, h, _ = console.req("POST", "/takes/1765900000/session", {"csrf": tok, "title": " A live set "})
    assert st == 303 and h["Location"].startswith("/unfiled")
    assert console.fake.calls[-1][:3] == ("POST", "/takes/1765900000/session", {"title": "A live set"})
    console.req("POST", "/takes/1765900000/file", {"csrf": tok})
    assert console.fake.calls[-1][:2] == ("POST", "/takes/1765900000/file")
    st, h, _ = console.req("POST", "/takes/418/delete", {"csrf": tok, "back": "/unfiled"})
    assert console.fake.calls[-1][:2] == ("DELETE", "/takes/418") and h["Location"].startswith("/unfiled")
    st, h, _ = console.req("POST", "/plays/418/restore", {"csrf": tok, "back": "/unfiled"})
    assert h["Location"].startswith("/unfiled")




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
    _, h, _ = console.req("GET", "/unfiled")
    assert "media-src 'self'" in h["Content-Security-Policy"]          # default-src none blocks <audio> otherwise


def test_an_unidentified_recording_can_be_named_by_ear(console):  # noqa: F811
    console.login()
    _, _, body = console.req("GET", "/unfiled")
    assert 'action="/plays/418/label"' in body and '<datalist id="ns-albums">' in body
    assert 'action="/plays/1765900000/label"' in body                         # labelled wrongly: name it again
    tok = console.csrf()
    st, h, _ = console.req("POST", "/plays/418/label", {"csrf": tok, "record_id": "rg:0d78f9b4-0000-4000-8000-000000000001", "side": "b"})
    assert st == 303 and h["Location"].startswith("/unfiled")
    assert console.fake.calls[-1][:3] == ("POST", "/plays/418/label", {"record_id": "rg:0d78f9b4-0000-4000-8000-000000000001", "side": "B"})


def test_records_with_the_same_name_can_be_told_apart():
    from needlestack.console import pages
    albums = [{"id": "unresolved:link wray|rumble", "artist": "Link Wray", "title": "Rumble"},
              {"id": "discogs:26055802", "artist": "Link Wray", "title": "Rumble"}]
    take = {"take": "9", "why": "unidentified", "recorded": "2026-12-15T02:10:00Z", "seconds": 60.0, "status": "unknown",
            "songs": [], "only_copy": True}
    body = pages.unfiled([take], "c", albums=albums)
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
    _, _, body = console.req("GET", "/unfiled")
    assert "With the next 3 recording(s) this fits" in body and 'action="/plays/510/join"' in body
    assert 'name="plays" value="511,512,513"' in body and "join them there" in body
    assert "Bring the play back" in body                                      # one choice among the card's others
    tok = console.csrf()
    st, h, _ = console.req("POST", "/plays/510/join", {"csrf": tok, "plays": "511,512,513", "record_id": PAV["id"], "side": "a"})
    assert st == 303 and h["Location"].startswith("/unfiled")
    assert console.fake.calls[-1][:3] == ("POST", "/plays/510/join", {"plays": [511, 512, 513], "record_id": PAV["id"], "side": "A"})


def test_any_take_can_be_joined_with_the_next_by_hand(console):  # noqa: F811
    console.fake.incoming = {"takes": [dict(t, marks=[], songs=[]) for t in SPLIT[:2]]}
    console.login()
    _, _, body = console.req("GET", "/unfiled")
    assert 'action="/plays/510/join"' in body and 'name="plays" value="511"' in body and "Join with the next recording" in body


def test_a_run_of_pending_plays_isn_t_a_card_with_one_choice(console):  # noqa: F811
    import time as _t
    console.fake.incoming = {"takes": SPLIT}
    console.con._catalog = (_t.time(), [PAV])
    console.login()
    _, _, body = console.req("GET", "/unfiled")
    assert "this fits" not in body and 'name="plays" value="511,512,513"' not in body   # the store joins those itself
