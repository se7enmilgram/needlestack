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
