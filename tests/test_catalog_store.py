"""catalog component: store (migrations, contract-checked writes), positions, catalog.json builder."""
import json
from pathlib import Path

import pytest

import needlestack.contracts as vc
from needlestack.catalog.build import build_catalog
from needlestack.catalog.plays import plays_from_events
from needlestack.catalog.positions import norm, positions
from needlestack.catalog.store import MIGRATIONS, CatalogStore, Exists, NotFound
from needlestack.testkit import scenario

ROOT = Path(__file__).resolve().parents[1]
T0 = 1765400000.0


@pytest.fixture
def store():
    return CatalogStore(clock=lambda: T0)


@pytest.fixture
def filled(store):
    for a in scenario.catalog()["albums"]:
        store.add_album(a)
    return store


def rec(**kw):
    return {"id": "local:1", "artist": "Someone", "title": "Something", "tracks": [{"n": "A1", "title": "One"}], **kw}


# ---------- migrations ----------

def test_fresh_store_is_at_latest_version(store):
    assert store.version == len(MIGRATIONS)


def test_reopen_is_idempotent(tmp_path):
    p = str(tmp_path / "c.sqlite3")
    a = CatalogStore(p)
    a.add(rec())
    b = CatalogStore(p)
    assert b.version == len(MIGRATIONS) and b.get("local:1")["title"] == "Something"


# ---------- writes are contract-checked ----------

def test_round_trip(store):
    r = store.add(rec(year="1999", shelf="Rock", genres=["Rock"]))
    assert r["tracks"] == [{"n": "A1", "title": "One", "len": None}] and r["genres"] == ["Rock"] and r["rpm"] == 33


def test_singles_default_to_45(store):
    assert store.add(rec(id="single:5eed00000002", kind='7"'))["rpm"] == 45


def test_duplicate_id(store):
    store.add(rec())
    with pytest.raises(Exists):
        store.add(rec())


@pytest.mark.parametrize("bad", [{"kind": "cassette"}, {"rpm": 16}, {"year": "99"}, {"tracks": []},
                                 {"tracks": [{"n": "A1", "title": "x"}, {"n": "A1", "title": "y"}]},
                                 {"tracks": [{"n": "side a 1", "title": "x"}]}, {"id": "Abbey Road"}])
def test_contract_violations_are_refused_and_nothing_is_written(store, bad):
    with pytest.raises(vc.ContractError):
        store.add(rec(**bad))
    assert store.list() == []


def test_update_and_failed_update_rolls_back(store):
    store.add(rec())
    assert store.update("local:1", shelf="Post-punk", shelf_pos=3.0)["shelf"] == "Post-punk"
    with pytest.raises(vc.ContractError):
        store.update("local:1", kind="cassette")
    with pytest.raises(vc.ContractError):
        store.update("local:1", status="rejected")             # not an editable field
    assert store.get("local:1")["kind"] == "LP"


def test_choose_pressing_replaces_tracks(store):
    store.add(rec())
    r = store.update("local:1", release="mb:5a1b2c3d-0000-4000-8000-00000000abcd",
                     tracks=[{"n": "A1", "title": "One"}, {"n": "B1", "title": "Two", "len": 200.0}])
    assert r["release"].startswith("mb:") and [t["n"] for t in r["tracks"]] == ["A1", "B1"]


def test_delete_cascades(store):
    store.add(rec())
    assert store.delete("local:1")["record_id"] == "local:1"
    with pytest.raises(NotFound):
        store.get("local:1")
    assert store.db.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 0


def test_candidates_are_separate(store):
    store.add(rec(id="rg:0d78f9b4-0000-4000-8000-000000000002", evidence=["3 songs in order"], heard=["Run Wild"]),
              status="candidate")
    assert store.list() == [] and len(store.list("candidate")) == 1
    store.set_status("rg:0d78f9b4-0000-4000-8000-000000000002", "confirmed")
    assert len(store.list()) == 1


def test_cache(store):
    assert store.cache_get("https://x") is None
    store.cache_put("https://x", "{}")
    assert store.cache_get("https://x") == "{}" and store.cache_get("https://x", max_age_s=-1) is None


# ---------- positions ----------

def test_norm():
    assert norm("b5") == "B5" and norm("A1") == "A1" and norm("7") == "7" and norm("ONE 2") == "ONE 2"


def media(*discs):
    return [{"tracks": [{"number": n, "position": i + 1, "title": f"{d}/{n}"} for i, n in enumerate(ns)]}
            for d, ns in enumerate(discs, 1)]


@pytest.mark.parametrize("discs,want", [
    ((["A1", "A2", "B1"],), ["A1", "A2", "B1"]),                                 # one LP, side letters
    ((["A1", "B1"], ["C1", "D1"]), ["A1", "B1", "C1", "D1"]),                     # double LP, letters unique already
    ((["1", "2", "3"], ["1", "2"]), ["1-1", "1-2", "1-3", "2-1", "2-2"]),         # discs numbered separately
    ((["1", "2"], ["3", "4"]), ["1", "2", "3", "4"]),                             # numbered straight through
    ((["a1", "b1"],), ["A1", "B1"]),                                              # lower-case side letters
    ((["A", "B"],), ["A", "B"]),                                                  # a single
])
def test_positions(discs, want):
    assert [t["n"] for t in positions(media(*discs))] == want


def test_disc_restart_without_prefix_is_caught_by_semantics():
    doc = json.loads((ROOT / "contracts/examples/catalog-semantics/invalid/per-disc-restart.json").read_text())
    assert vc.is_valid("catalog", doc) and vc.semantic_errors("catalog", doc)


# ---------- catalog.json ----------

def test_build_matches_the_scaffold_catalog(filled):
    doc = build_catalog(filled, generated="2026-12-10")
    want = scenario.catalog()
    strip = lambda d: [{k: v for k, v in a.items() if k != "tracks"} | {"tracks": [{k: v for k, v in t.items() if v is not None} for t in a["tracks"]]} for a in d["albums"]]
    assert strip(doc) == strip(want) and doc["count"] == want["count"]


def test_build_fills_play_fields_from_plays(filled):
    evening = [{"seq": i, **e} for i, e in enumerate(scenario.evening(), 1)]
    plays = plays_from_events(evening, scenario.catalog())
    doc = build_catalog(filled, plays)
    up = next(a for a in doc["albums"] if a["id"] == scenario.UP["record_id"])
    assert up["plays"] == 1 and up["last_played"] == "2026-12-10"
    assert [t["heard"] for t in up["tracks"]] == [True] * 5 + [False]


def test_etag_changes_only_with_content(filled):
    a, b = build_catalog(filled)["etag"], build_catalog(filled)["etag"]
    filled.update(scenario.TP["record_id"], shelf="Heavy")
    assert a == b != build_catalog(filled)["etag"]


def test_double_album_round_trip(store):
    dbl = next(a for a in vc.examples("catalog")["small"]["albums"] if a["title"] == "Goodbye Yellow Brick Road")
    store.add_album(dbl)
    out = build_catalog(store)["albums"][0]
    assert [t["n"] for t in out["tracks"]] == ["1-1", "1-2", "2-1"] and out["release"] == dbl["release"]


def test_import_of_every_fixture_album_round_trips(store):
    """The store can hold anything catalog.json can express (what migrating an existing catalog needs)."""
    src = vc.examples("catalog")["small"]
    for a in src["albums"]:
        store.add_album(a)
    out = {a["id"]: a for a in build_catalog(store)["albums"]}
    for a in src["albums"]:
        got = out[a["id"]]
        for k in ("kind", "rpm", "artist", "title", "year", "cover", "shelf", "shelf_pos", "genre", "styles", "musicbrainz"):
            assert got[k] == a[k], (a["id"], k)
        assert [(t["n"], t["title"]) for t in got["tracks"]] == [(t["n"], t["title"]) for t in a["tracks"]]
        assert got.get("visitor", False) == a.get("visitor", False)
