"""Songs heard in order beat one song's album (decision 63): the recognizer names the compilation a shared recording
is filed under; the run of songs names the original album. Fixtures: Violent Femmes (owned: Add It Up)."""
import json
import re

import pytest

from needlestack.catalog.resolve import in_order
from test_catalog_service import TOKEN, Rig  # noqa: F401
from test_catalog_compilation import heard

DEBUT = "rg:00000000-0000-4000-8000-0000000000f1"
ADD = "rg:c03aba2b-48ad-384b-b48a-de669eeffde7"
SIDE_A = ["Blister in the Sun", "Kiss Off", "Please Do Not Go", "Add It Up", "Confessions"]


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("NEEDLESTACK_ADMIN_TOKEN", TOKEN)
    r = Rig(tmp_path)
    yield r
    r.stop()


def found(rid, title, tracks):
    return {"status": "found", "cover": None, "reason": None, "notes": [],
            "draft": {"id": rid, "artist": "Violent Femmes", "title": title, "year": "1983", "kind": "LP", "rpm": 33,
                      "tracks": [{"n": n, "title": t} for n, t in tracks]}}


COMP = found(ADD, "Add It Up (1981–1993)", [("A1", "Intro"), ("A2", "Blister in the Sun"), ("C1", "Gimme the Car"),
                                             ("D1", "Add It Up"), ("D2", "Kiss Off (live)"), ("D3", "Johnny (live)")])
FIRST = found(DEBUT, "Violent Femmes", [(f"A{i + 1}", t) for i, t in enumerate(SIDE_A)] + [("B1", "Gone Daddy Gone")])


def test_in_order_counts_the_longest_run():
    assert in_order([0, 1, 2]) == 3 and in_order([None, 3, 1, 2]) == 2 and in_order([None, None]) == 0


def test_a_run_of_songs_on_one_side_beats_the_compilation_the_recognizer_named(rig):
    asked = []
    rig.svc.resolver.resolve = lambda choice, heard=(): asked.append(choice) or COMP
    rig.svc.resolver.release_with = lambda artist, titles, single=False: (None, False)
    rig.svc.resolver.albums_with = lambda artist, titles: asked.append(("albums", artist)) or FIRST
    heard(rig, 11, [("Violent Femmes", t, "Add It Up (1981–1993)") for t in SIDE_A])
    rig.svc.consider(11)
    assert ("albums", "Violent Femmes") in asked
    assert rig.svc.store.get(DEBUT)["status"] in ("candidate", "confirmed")
    assert [r["id"] for r in rig.svc.store.list("candidate") if r["id"] == ADD] == []


def test_the_named_album_stays_when_it_carries_every_song(rig):
    rig.svc.resolver.resolve = lambda choice, heard=(): FIRST
    looked = []
    rig.svc.resolver.release_with = lambda *a, **k: looked.append(1) or (None, False)
    rig.svc.resolver.albums_with = lambda *a, **k: looked.append(2)
    heard(rig, 12, [("Violent Femmes", t, "Violent Femmes") for t in SIDE_A[:3]])
    rig.svc.consider(12)
    assert looked == [] and rig.svc.store.get(DEBUT)


ALBUMS = json.dumps({"release-groups": [
    {"id": "00000000-0000-4000-8000-0000000000f2", "title": "Hallowed Ground", "primary-type": "Album", "first-release-date": "1984",
     "artist-credit": [{"name": "Violent Femmes"}]},
    {"id": "00000000-0000-4000-8000-0000000000f1", "title": "Violent Femmes", "primary-type": "Album", "first-release-date": "1983",
     "artist-credit": [{"name": "Violent Femmes"}]},
    {"id": "c03aba2b-48ad-384b-b48a-de669eeffde7", "title": "Add It Up (1981–1993)", "primary-type": "Album",
     "secondary-types": ["Compilation"], "first-release-date": "1993", "artist-credit": [{"name": "Violent Femmes"}]},
    {"id": "00000000-0000-4000-8000-0000000000f3", "title": "Something Else", "primary-type": "Album", "first-release-date": "1990",
     "artist-credit": [{"name": "Another Band"}]}]}).encode()


def test_artist_albums_are_the_artists_own_oldest_first(rig):
    rig.net.overrides = [(re.compile(r"musicbrainz\.org/ws/2/release-group\?query=artist"), (200, {}, ALBUMS))]
    got = rig.svc.resolver.sources["musicbrainz"].artist_albums("Violent Femmes")
    assert [h["title"] for h in got] == ["Violent Femmes", "Hallowed Ground"]      # no compilation, no other artist


def test_albums_with_picks_the_album_carrying_the_most_songs_in_order(rig):
    r = rig.svc.resolver
    mb = r.sources["musicbrainz"]
    mb.artist_albums = lambda artist, most=12: [{"ref": "rg:hallowed"}, {"ref": DEBUT}, {"ref": "rg:later"}]
    drafts = {"rg:hallowed": [("A1", "Country Death Song"), ("A2", "Kiss Off")], DEBUT: FIRST["draft"]["tracks"]}
    tried = []
    mb.draft = lambda ref, heard=(): tried.append(ref) or {"tracks": [{"n": n, "title": t} for n, t in drafts.get(ref, [])]
                                                           if ref != DEBUT else drafts[DEBUT]}
    r.resolve = lambda choice, heard=(): FIRST if choice == {"ref": DEBUT} else None
    assert r.albums_with("Violent Femmes", SIDE_A) is FIRST
    assert tried == ["rg:hallowed", DEBUT]                                      # all five found: no need to look further
