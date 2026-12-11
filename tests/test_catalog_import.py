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
