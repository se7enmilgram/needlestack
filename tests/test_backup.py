"""Backups (decision 86): daily snapshots of a component's databases and directories, a backup action, status."""
import json
import os
import sqlite3
import time

import pytest

import needlestack.contracts as vc
from needlestack import backup as B
from needlestack import component

STATUS = "api#/$defs/component_status"


def make_db(path, rows=3):
    c = sqlite3.connect(str(path))
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE IF NOT EXISTS t (x)")
    c.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(rows)])
    c.commit()
    return c                                    # left open: the backup runs while the component holds it


@pytest.fixture
def setup(tmp_path):
    data = tmp_path / "data"
    (data / "covers").mkdir(parents=True)
    (data / "covers" / "a.jpg").write_bytes(b"A" * 100)
    (data / "covers" / "sub").mkdir()
    (data / "covers" / "sub" / "b.jpg").write_bytes(b"B" * 50)
    (data / "covers" / "c.jpg.tmp").write_bytes(b"half")
    conn = make_db(data / "catalog.sqlite3")
    now = [1798588800.0]                                    # 2026-12-30 00:00Z
    bk = B.Backups("catalog", tmp_path / "dest", keep=2, dbs=[("catalog", data / "catalog.sqlite3")],
                   dirs=[("covers", data / "covers")], state=data / "catalog-backup-state.json", clock=lambda: now[0])
    yield bk, data, now, conn
    conn.close()


def test_a_snapshot_has_a_checked_database_the_files_and_a_manifest(setup):
    bk, data, now, conn = setup
    msg = bk.run()
    snap = bk.dest / "catalog-20261230"
    assert msg.startswith(f"Backed up catalog now to {snap}") and "covers/ (2 files)" in msg
    assert sqlite3.connect(str(snap / "catalog.sqlite3")).execute("SELECT count(*) FROM t").fetchone()[0] == 3
    assert (snap / "covers" / "sub" / "b.jpg").read_bytes() == b"B" * 50 and not (snap / "covers" / "c.jpg.tmp").exists()
    m = json.loads((snap / "manifest.json").read_text())
    assert m["component"] == "catalog" and m["at"] == "2026-12-30T00:00:00Z" and [f["name"] for f in m["files"]] == ["catalog.sqlite3", "covers/"]
    assert not any(p.name.startswith(".") for p in bk.dest.iterdir())          # no temp left behind
    assert not bk.due() and bk.check()[1] is None


def test_unchanged_files_are_hard_links_to_yesterdays_and_old_snapshots_go(setup):
    bk, data, now, conn = setup
    bk.run()
    now[0] += B.DAY_S
    (data / "covers" / "new.jpg").write_bytes(b"N")
    assert bk.due()
    bk.run()
    a, b = bk.dest / "catalog-20261230" / "covers" / "a.jpg", bk.dest / "catalog-20261231" / "covers" / "a.jpg"
    assert os.stat(a).st_ino == os.stat(b).st_ino
    assert (bk.dest / "catalog-20261231" / "covers" / "new.jpg").exists()
    now[0] += B.DAY_S
    bk.run()
    assert [p.name for p in bk.snapshots()] == ["catalog-20261231", "catalog-20270101"]       # keep = 2
    assert (bk.dest / "catalog-20270101" / "covers" / "a.jpg").read_bytes() == b"A" * 100


def test_again_the_same_day_replaces_that_days(setup):
    bk, data, now, conn = setup
    bk.run()
    conn.execute("INSERT INTO t VALUES (99)")
    conn.commit()
    now[0] += 60
    bk.run()
    assert [p.name for p in bk.snapshots()] == ["catalog-20261230"]
    assert sqlite3.connect(str(bk.snapshots()[0] / "catalog.sqlite3")).execute("SELECT count(*) FROM t").fetchone()[0] == 4


def test_status_goes_yellow_when_behind_or_failed_and_the_action_runs_it(setup):
    bk, data, now, conn = setup
    comp = component.Component("catalog", bk.wrap(lambda: ("green", "364 records", [("records", 364)])), actions=[bk.action()])
    st = comp.status()
    assert st["active"] == {"state": "yellow", "reason": "364 records; no backup in two days"} and not vc.errors(STATUS, st)
    assert {"label": "last backup", "value": "never", "state": "yellow"} in st["details"]
    assert [a["id"] for a in st["actions"]] == ["restart", "backup"] and st["actions"][1]["label"] == "Back up now"
    code, body = comp.act("backup")
    assert code == 200 and body["message"].startswith("Backed up catalog now to")
    assert comp.status()["active"]["state"] == "green"
    bk.dest.rename(bk.dest.with_name("gone"))
    bk.dest.parent.joinpath("dest").write_text("a file where the directory should be")
    code, body = comp.act("backup")
    assert code == 500
    st = comp.status()
    assert st["active"]["state"] == "yellow" and "the last backup failed" in st["active"]["reason"]
    red = component.Component("x", bk.wrap(lambda: ("red", "broken"))).status()
    assert red["active"] == {"state": "red", "reason": "broken"}                  # never hides a worse state


def test_one_at_a_time(setup):
    bk, *_ = setup
    bk._lock.acquire()
    with pytest.raises(component.Refused):
        bk.run()
    bk._lock.release()


def test_a_database_that_doesnt_exist_yet_is_skipped(tmp_path):
    bk = B.Backups("web-api", tmp_path / "d", dbs=[("events", tmp_path / "none.sqlite3")], state=tmp_path / "s.json")
    assert "nothing yet" in bk.run()


def test_config_defaults_put_backups_beside_the_data(tmp_path):
    cfg = vc.load_config({})
    for sec in ("catalog", "web_api", "intake"):
        assert cfg[sec]["backup_dir"] == "" and cfg[sec]["backup_keep"] == 7
    bk = B.for_component("intake", cfg["intake"], str(tmp_path))
    assert str(bk.dest) == str(tmp_path / "backup") and str(bk.state_path) == str(tmp_path / "intake-backup-state.json")


def test_components_offer_backup_when_given_one(tmp_path):
    from needlestack.catalog import server as C
    from needlestack.catalog.service import CatalogService
    from needlestack.webapi import server as W
    cfg = vc.load_config({"catalog": {"db": str(tmp_path / "c.sqlite3"), "covers": str(tmp_path / "covers")},
                          "web_api": {"db": str(tmp_path / "w.sqlite3")}})
    svc = CatalogService(cfg)
    svc.backups = C.backups_for(cfg)
    st = C.component(svc).status()
    assert "backup" in [a["id"] for a in st["actions"]] and any(d["label"] == "last backup" for d in st["details"])
    api = W.WebApi(cfg, token="t")
    api.backups = W.backups_for(cfg)
    code, body = W.component(api).act("backup")
    assert code == 200 and "events.sqlite3" in body["message"]
    assert "backup" not in [a["id"] for a in C.component(CatalogService(cfg)).status()["actions"]]
