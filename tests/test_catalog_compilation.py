"""A play of songs by several artists is a compilation (Various Artists, the album the recognizer named for the most
artists, full name); a guess none of the heard songs is on is never made; the search you choose from is loose.
Fixtures: Heavy Metal: Music from the Motion Picture (owned)."""
import json
import re

import pytest

from needlestack.catalog import service as SV
from test_catalog_service import TOKEN, Rig  # noqa: F401

HM = "Heavy Metal (Music From the Motion Picture)"
HM_RG = "rg:1d247c61-91af-37e4-9ba3-f1629cd1dc81"


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("NEEDLESTACK_ADMIN_TOKEN", TOKEN)
    r = Rig(tmp_path)
    yield r
    r.stop()


def heard(rig, pid, songs):
    for i, (artist, title, album) in enumerate(songs):
        body = {"v": 1, "seq": pid * 10 + i, "ts": "2026-12-23T23:57:43Z", "type": "track.identified", "source": "test",
                "data": {"play_id": pid, "index": i, "track": {"artist": artist, "title": title, "album": album},
                         "method": "recognizer", "evidence": []}}
        rig.svc.store.db.execute("INSERT INTO feed(seq, type, play_id, body) VALUES (?,?,?,?)",
                                 (pid * 10 + i, "track.identified", pid, json.dumps(body)))


def draft(tracks, title=HM.replace(" (", ": ").rstrip(")"), artist="Various Artists"):
    return {"status": "found", "cover": None, "reason": None, "notes": [],
            "draft": {"id": HM_RG, "artist": artist, "title": title, "year": "1981", "kind": "LP", "rpm": 33,
                      "tracks": [{"n": f"A{i + 1}", "title": t} for i, t in enumerate(tracks)]}}


def test_several_artists_are_looked_up_as_a_compilation_by_the_album_named_for_most_of_them(rig):
    asked = []
    rig.svc.resolver.resolve = lambda choice, heard=(): asked.append(choice) or draft(["Heavy Metal", "Veteran of the Psychic Wars", "Open Arms"])
    heard(rig, 7, [("Sammy Hagar", "Heavy Metal", HM),
                   ("Blue Öyster Cult", "Veteran of the Psychic Wars", "Fire of Unknown Origin"),   # its own album too
                   ("Journey", "Open Arms", HM)])
    rig.svc.consider(7)
    assert asked[0] == {"artist": "Various Artists", "title": HM}           # the full name: parentheses are the title
    assert rig.svc.store.get(HM_RG)["status"] in ("candidate", "confirmed")


def test_one_artists_album_wins_when_that_artist_has_most_of_the_songs(rig):
    asked = []
    rig.svc.resolver.resolve = lambda choice, heard=(): asked.append(choice) or draft(["Veteran of the Psychic Wars", "Burnin' for You"],
                                                                                       title="Fire of Unknown Origin", artist="Blue Öyster Cult")
    heard(rig, 8, [("Blue Öyster Cult", "Veteran of the Psychic Wars", "Fire of Unknown Origin"),
                   ("Blue Öyster Cult", "Burnin' for You", "Fire of Unknown Origin"), ("Journey", "Open Arms", HM)])
    rig.svc.consider(8)
    assert asked[0]["artist"] == "Blue Öyster Cult"


def test_no_guess_when_none_of_the_heard_songs_is_on_the_record(rig):
    rig.svc.resolver.resolve = lambda choice, heard=(): draft(["Something Else Entirely"], title="Stoned & Dethroned", artist="Sammy Hagar")
    heard(rig, 9, [("Sammy Hagar", "Heavy Metal", "Stoned and Dethroned"), ("Journey", "Open Arms", HM)])
    rig.svc.consider(9)
    assert rig.svc.store.list("candidate") == []


def test_the_album_named_for_the_most_artists():
    h = [("a", "Sammy Hagar", HM, None), ("b", "Blue Öyster Cult", "Fire of Unknown Origin", None),
         ("c", "Blue Öyster Cult", "Fire of Unknown Origin", None), ("d", "Journey", HM, None)]
    assert SV._album_named(h, various=True) == HM
    assert SV._album_named(h[1:3], various=False) == "Fire of Unknown Origin"
    assert SV._album_named([("a", "x", None, None)], various=False) is None


VA_SEARCH = json.dumps({"release-groups": [
    {"id": "1d247c61-91af-37e4-9ba3-f1629cd1dc81", "title": "Heavy Metal: Music From the Motion Picture", "primary-type": "Album",
     "secondary-types": ["Soundtrack"], "first-release-date": "1981-07", "score": 100,
     "artist-credit": [{"name": "Various Artists", "joinphrase": ""}]},
    {"id": "00000000-0000-4000-8000-0000000000aa", "title": "Heavy Metal 2000", "primary-type": "Album", "score": 90,
     "first-release-date": "2000", "artist-credit": [{"name": "Various Artists", "joinphrase": ""}]}]}).encode()


def test_the_search_you_choose_from_finds_titles_with_a_subtitle_and_discogs_various(rig):
    rig.net.overrides = [(re.compile(r"musicbrainz\.org/ws/2/release-group\?query="), (200, {}, VA_SEARCH))]
    mb = rig.svc.resolver.sources["musicbrainz"]
    assert mb.search("Various Artists", "Heavy Metal") == []                # automatic: same title only
    code, _, out = rig.call("GET", "/sources/search?artist=Various+Artists&title=Heavy+Metal", op="searchSources")
    titles = [o["title"] for o in out["options"] if o["source"] == "musicbrainz"]
    assert code == 200 and titles[0] == "Heavy Metal: Music From the Motion Picture" and "Heavy Metal 2000" in titles        # the original first
    rig.svc.resolver.sources["discogs"].search("Various Artists", "Heavy Metal")
    assert any("database/search" in u and "artist=Various&" in u for u, _ in rig.net.calls)   # Discogs credits "Various"


def test_your_compilations_are_listed_only_when_the_title_matches(rig):
    rig.net.overrides = [(re.compile(r"musicbrainz\.org/ws/2/release-group\?query="), (200, {}, VA_SEARCH))]
    for rid, title in (("local:91", "FM: The Original Movie Soundtrack"), ("local:92", "Heavy Metal: Music From the Motion Picture")):
        rig.svc.store.add({"id": rid, "artist": "Various Artists", "title": title, "tracks": [{"n": "A1", "title": "x"}]})
    _, _, out = rig.call("GET", "/sources/search?artist=Various+Artists&title=Heavy+Metal", op="searchSources")
    assert [o["record_id"] for o in out["options"] if o["source"] == "catalog"] == ["local:92"]
