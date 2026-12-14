"""Decision 50: Discogs names a single by its songs when MusicBrainz can't (searched per song, both on one release)."""
import json
import re

import needlestack.contracts as vc
from fakes.feed import FakeFeed
from fakes.http import FixtureTransport
from needlestack.catalog.http import Http
from needlestack.catalog.resolve import Resolver
from needlestack.catalog.service import CatalogService
from needlestack.catalog.store import CatalogStore
from test_catalog_singles import Evening, Labels, emitted


def release(rid, title, artist, tracks, fmt=('7"', "45 RPM", "Single")):
    return {"id": rid, "title": title, "year": 1976, "artists": [{"name": artist}],
            "formats": [{"name": "Vinyl", "qty": "1", "descriptions": list(fmt)}],
            "tracklist": [{"position": n, "type_": "track", "title": t, "duration": "3:40"} for n, t in tracks],
            "images": []}


def search(*ids, items=None):
    return {"pagination": {"items": len(ids) if items is None else items, "pages": 1},
            "results": [{"id": i} for i in ids]}


def make(tmp_path, releases, by_track, lookups=("musicbrainz", "discogs"), token="t"):
    """releases: {id: release json}; by_track: {song word: search json}."""
    def discogs(url):
        m = re.search(r"/releases/(\d+)", url)
        if m:
            r = releases.get(int(m.group(1)))
            return (200, {}, json.dumps(r).encode()) if r else 404
        if "type=master" in url:
            return 200, {}, json.dumps(search()).encode()
        word = next((w for w in by_track if w in url), None)
        return 200, {}, json.dumps(by_track[word] if word else search()).encode()
    net = FixtureTransport(overrides=[(r"api\.discogs\.com", discogs), (".", 503)])
    cfg = vc.load_config({"catalog": {"db": str(tmp_path / "c.sqlite3"), "covers": str(tmp_path / "covers"),
                                      "commit_rule": "handful", "lookups": list(lookups)}, "site": {"timezone": "UTC"}})
    store = CatalogStore(cfg["catalog"]["db"])
    http = Http("x", store, transport=net, sleep=lambda s: None)
    out, labels = FakeFeed(), Labels()
    svc = CatalogService(cfg, store=store, resolver=Resolver(cfg["catalog"], http=http, store=store, discogs_token=token,
                                                              covers_dir=tmp_path / "covers"),
                         outbox_send=out.publish, label_send=labels)
    return svc, out, labels, net


FRIENDS = release(1400262, "That's What Friends Are For", "Deniece Williams",
                  [("A", "That's What Friends Are For"), ("B", "Watching Over")])
COMPILATION = release(77, "Greatest Hits", "Deniece Williams",
                      [("A1", "Free"), ("A2", "Watching Over"), ("B1", "That's What Friends Are For"), ("B2", "Silly")],
                      fmt=("LP", "Compilation"))


def test_both_sides_name_the_discogs_single_with_its_printed_sides(tmp_path):
    svc, out, labels, _ = make(tmp_path, {1400262: FRIENDS, 999: release(999, "Free", "Deniece Williams",
                                                                          [("A", "Free"), ("B", "Watching Over")])},
                               {"Watching": search(999, 1400262), "Friends": search(1400262)})
    ev = Evening(svc)
    ev.play(1, "Watching Over", "Deniece Williams")                    # the B side played first
    ev.play(2, "That's What Friends Are For", "Deniece Williams")
    [r] = svc.store.list()
    assert r["id"] == "discogs:1400262" and r["kind"] == '7"'
    assert [(t["n"], t["title"]) for t in r["tracks"]] == [("A", "That's What Friends Are For"), ("B", "Watching Over")]
    assert [e["rule"] for e in emitted(svc, out, "record.committed")] == ["both_sides"]
    assert [(pid, b["side"]) for pid, b in labels.calls] == [(1, "B"), (2, "A")]       # as printed, not play order


def test_songs_on_different_discogs_records_are_not_one_single(tmp_path):
    shoo = release(5, "Shoo Doo Fu Fu Ooh!", "Lenny Williams", [("A", "Shoo Doo Fu Fu Ooh!"), ("B", "Please Don't Go")])
    choosing = release(6, "Choosing You", "Lenny Williams", [("A", "Choosing You"), ("B", "Problem Solver")])
    svc, out, _, _ = make(tmp_path, {5: shoo, 6: choosing}, {"Shoo": search(5), "Problem": search(6)})
    ev = Evening(svc)
    ev.play(1, "Shoo Doo Fu Fu Ooh!", "Lenny Williams")
    ev.play(2, "Problem Solver", "Lenny Williams")
    assert svc.store.list() == [] and emitted(svc, out, "record.committed") == []
    cands = {r["id"]: r["title"] for r in svc.store.list("candidate")}               # each side: its own record
    assert cands == {"discogs:5": "Shoo Doo Fu Fu Ooh!", "discogs:6": "Choosing You"}


def test_a_compilation_lp_carrying_both_songs_is_not_the_single(tmp_path):
    svc, _, _, _ = make(tmp_path, {77: COMPILATION}, {"Watching": search(77), "Friends": search(77)})
    ev = Evening(svc)
    ev.play(1, "That's What Friends Are For", "Deniece Williams")
    ev.play(2, "Watching Over", "Deniece Williams")
    [r] = svc.store.list()
    assert r["id"].startswith("local:")                                 # from what was heard, as before


def test_a_lone_side_gets_a_discogs_candidate_never_a_commit(tmp_path):
    svc, out, _, _ = make(tmp_path, {1400262: FRIENDS}, {"Watching": search(1400262)})
    Evening(svc).play(1, "Watching Over", "Deniece Williams")
    assert svc.store.list() == [] and emitted(svc, out, "record.committed") == []
    [c] = svc.store.list("candidate")
    assert c["id"] == "discogs:1400262" and c["heard"] == ["Watching Over"]
    assert "Discogs" in c["evidence"][0]


def test_without_discogs_in_lookups_no_discogs_request(tmp_path):
    svc, _, _, net = make(tmp_path, {1400262: FRIENDS}, {"Watching": search(1400262), "Friends": search(1400262)},
                          lookups=("musicbrainz",))
    ev = Evening(svc)
    ev.play(1, "Watching Over", "Deniece Williams")
    ev.play(2, "That's What Friends Are For", "Deniece Williams")
    assert svc.store.list()[0]["id"].startswith("local:")
    assert not any("discogs" in u for u, _ in net.calls)


def test_without_a_token_discogs_is_skipped_quietly(tmp_path):
    svc, _, _, net = make(tmp_path, {1400262: FRIENDS}, {"Watching": search(1400262)}, token=None)
    Evening(svc).play(1, "Watching Over", "Deniece Williams")
    assert svc.store.list("candidate") == [] and not any("discogs" in u for u, _ in net.calls)
