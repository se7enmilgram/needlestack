"""Importing an existing catalog.json (moving to Needlestack), and requalifying per-disc numbering."""
import json
from pathlib import Path

import needlestack.contracts as vc
from needlestack.catalog.build import build_catalog
from needlestack.catalog.importer import import_catalog, main
from needlestack.catalog.positions import requalify
from needlestack.catalog.store import CatalogStore

ROOT = Path(__file__).resolve().parents[1]
RESTART = json.loads((ROOT / "contracts/examples/catalog-semantics/invalid/per-disc-restart.json").read_text())


def t(*ns):
    return [{"n": n, "title": f"t{i}"} for i, n in enumerate(ns)]


def test_requalify():
    assert [x["n"] for x in requalify(t("1", "2", "3", "1", "2"))] == ["1-1", "1-2", "1-3", "2-1", "2-2"]
    assert [x["n"] for x in requalify(t("1", "2", "1", "2", "1"))] == ["1-1", "1-2", "2-1", "2-2", "3-1"]
    same = t("A1", "A2", "B1")
    assert requalify(same) is same                               # already unique
    odd = t("A1", "A1")
    assert requalify(odd) is odd                                 # not a numbering restart: left for the contract


def test_the_invalid_fixture_becomes_valid():
    store = CatalogStore()
    res = import_catalog(store, RESTART)
    assert res["refused"] == [] and res["requalified"]
    doc = build_catalog(store)
    assert vc.semantic_errors("catalog", doc) == []


def test_import_round_trip_and_skip(tmp_path):
    src = vc.examples("catalog")["small"]
    store = CatalogStore()
    assert import_catalog(store, src)["added"] == src["count"]
    assert import_catalog(store, src) == {"added": 0, "skipped": src["count"], "refused": [], "requalified": [], "covers": 0}
    got = {a["id"]: a for a in build_catalog(store)["albums"]}
    for a in src["albums"]:
        assert [(x["n"], x["title"]) for x in got[a["id"]]["tracks"]] == [(x["n"], x["title"]) for x in a["tracks"]]


def test_covers_are_copied_and_renamed(tmp_path):
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "x.jpg").write_bytes(b"\xff\xd8\xff" + b"0" * 20)
    doc = json.loads(json.dumps(vc.examples("catalog")["small"]))
    doc["albums"][0]["cover"] = "covers/x.jpg"
    doc["albums"][1]["cover"] = "covers/missing.jpg"
    store = CatalogStore()
    res = import_catalog(store, doc, tmp_path / "old", tmp_path / "new")
    a0, a1 = store.get(doc["albums"][0]["id"]), store.get(doc["albums"][1]["id"])
    assert res["covers"] == 1 and a0["cover"].startswith("covers/") and (tmp_path / "new" / a0["cover"][7:]).is_file()
    assert a1["cover"] is None


def test_refusals_are_listed_and_not_written():
    doc = json.loads(json.dumps(vc.examples("catalog")["small"]))
    doc["albums"][0]["kind"] = "cassette"
    store = CatalogStore()
    res = import_catalog(store, doc)
    assert len(res["refused"]) == 1 and not store.exists(doc["albums"][0]["id"])


def test_command_line(tmp_path, capsys):
    (tmp_path / "catalog.json").write_text(json.dumps(RESTART))
    (tmp_path / "n.toml").write_text(f'[catalog]\ndb = "{tmp_path}/c.sqlite3"\ncovers = "{tmp_path}/covers"\n')
    assert main(["--config", str(tmp_path / "n.toml"), str(tmp_path / "catalog.json")]) == 0
    assert "disc-qualified 1, refused 0" in capsys.readouterr().out


def test_update_mode_lets_the_file_win_over_what_the_store_worked_out(tmp_path):
    # Kool & The Gang - Open Sesame (owned 45): the store's own guess from Discogs vs the owner's hand-fixed record
    store = CatalogStore()
    store.add({"id": "discogs:12853188", "kind": '7"', "rpm": 45, "artist": "Kool", "title": "Open Sesame [Part1]",
               "tracks": [{"n": "1", "title": "Open Sesame [Part 1]", "len": 228.0},
                          {"n": "2", "title": "Open Sesame [Part 1]", "len": 228.0}]}, status="candidate")
    fixed = {"id": "discogs:12853188", "kind": '7"', "rpm": 45, "artist": "Kool & The Gang",
             "title": "Open Sesame (Part 1) / Open Sesame (Part 2)", "year": "1976", "genre": "Funk / Soul",
             "styles": ["Disco", "Funk"], "cover": None,
             "tracks": [{"n": "A", "title": "Open Sesame (Part 1)", "len": 228.0}, {"n": "B", "title": "Open Sesame (Part 2)"}]}
    doc = {"albums": [fixed]}
    assert import_catalog(store, doc)["skipped"] == 1                          # a first import leaves it alone
    assert store.get("discogs:12853188")["artist"] == "Kool"
    res = import_catalog(store, doc, update=True)
    r = store.get("discogs:12853188")
    assert res["updated"] == ["discogs:12853188"] and r["status"] == "confirmed"
    assert (r["artist"], r["title"], r["year"], r["genre"], r["styles"]) == (fixed["artist"], fixed["title"], "1976",
                                                                             "Funk / Soul", ["Disco", "Funk"])
    assert [(t["n"], t["title"]) for t in r["tracks"]] == [("A", "Open Sesame (Part 1)"), ("B", "Open Sesame (Part 2)")]
    again = import_catalog(store, doc, update=True)
    assert again["updated"] == [] and again["skipped"] == 1                    # nothing left to change


def test_update_mode_still_adds_new_records(tmp_path):
    src = vc.examples("catalog")["small"]
    store = CatalogStore()
    res = import_catalog(store, src, update=True)
    assert res["added"] == src["count"] and res["updated"] == []
