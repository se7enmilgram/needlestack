"""Decision 98: the archive's trash - deletes are renames, emptied by age, by size, or by hand; every change logged;
a bulk delete never takes a play Review asks about."""
import json
import os

import needlestack.contracts as vc
from needlestack.archive import server
from needlestack.archive import trash as T
from needlestack.archive.keeper import Keeper
from needlestack.identifier import joins
from test_archive import DAY, drop, manifest

NOW = 1_800_000_000.0


def svc_for(root, **a):
    return server.ArchiveService(vc.load_config({"archive": {"root": str(root), **a}}), clock=lambda: NOW)


def _file(p, size, at):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * size)
    os.utime(p, (at, at))
    return p


def test_trash_is_a_rename_stamped_with_when(tmp_path):
    f = _file(tmp_path / "incoming" / "take-5.flac", 10, NOW - 9 * DAY)
    dest = T.trash(f, NOW)
    assert dest.name == ".deleted.take-5.flac" and not f.exists() and dest.stat().st_mtime == NOW
    assert T.trash(f, NOW) is None                                     # already gone: nothing to do
    assert T.usage(tmp_path) == (1, 10, NOW)


def test_purge_by_age_then_oldest_first_by_size(tmp_path):
    old = _file(tmp_path / "incoming" / ".deleted.take-1.flac", 100, NOW - 8 * DAY)
    mid = _file(tmp_path / "masters" / "local_1" / "A" / ".deleted.take-2.flac", 300, NOW - 3 * DAY)
    new = _file(tmp_path / "masters" / "local_1" / "B" / ".deleted.take-3.flac", 300, NOW - 1 * DAY)
    keep = _file(tmp_path / "masters" / "local_1" / "B" / "take-4.flac", 50, NOW - 9 * DAY)   # not trash
    assert T.purge(tmp_path, 7, 1000, NOW) == (1, 100) and not old.exists() and mid.exists()
    assert T.purge(tmp_path, 7, 400, NOW) == (1, 300) and not mid.exists() and new.exists() and keep.exists()
    assert not (tmp_path / "masters" / "local_1" / "A").exists()         # a side folder that only held trash goes
    assert (tmp_path / "masters" / "local_1" / "B").exists()
    assert T.purge(tmp_path, 7, 400, NOW, everything=True) == (1, 300) and keep.exists()
    assert T.usage(tmp_path) == (0, 0, None)


def test_delete_take_moves_it_to_the_trash_and_logs_it(tmp_path, capsys):
    root = tmp_path / "archive"
    drop(root, manifest("9", NOW - DAY, status="unknown"))
    s = svc_for(root)
    code, b = s.deleteTake("9")
    assert code == 200 and b["deleted"] and b["trashed"] and not vc.errors("api#/$defs/take_changed", b)
    inc = root / "incoming"
    assert sorted(f.name for f in inc.iterdir()) == [".deleted.take-9.flac", ".deleted.take-9.json"]
    assert s.listIncoming()[1]["takes"] == []                         # gone from every listing
    assert "deleteTake: take 9" in capsys.readouterr().out
    Keeper(root, log=lambda *a: None).run(now=NOW)                      # the keeper doesn't see trash
    assert (inc / ".deleted.take-9.json").exists()


def test_a_spare_past_its_grace_goes_to_the_trash_not_away(tmp_path):
    for take, clipped in (("1", 900), ("2", 0)):
        drop(tmp_path, manifest(take, NOW - 40 * DAY + int(take), clipped=clipped))
    logs = []
    r = Keeper(tmp_path, log=logs.append).run(now=NOW)
    assert r["pruned"] == 1 and any("take 1 -> trash (spare" in x for x in logs)
    assert [p.name for p in tmp_path.glob("masters/*/*/.deleted.*")] and T.usage(tmp_path)[0] == 2


def test_the_component_shows_the_trash_and_empties_it(tmp_path):
    root = tmp_path / "archive"
    drop(root, manifest("9", NOW - DAY, status="unknown"))
    s = svc_for(root, trash_days=3, trash_max_gb=1)
    s.deleteTake("9")
    comp = server.component(s)
    st = comp.status()
    assert {"id": "empty-trash", "label": "Empty the trash", "confirm": st["actions"][-1]["confirm"]} in st["actions"]
    assert not vc.errors("api#/$defs/component_status", st)                     # the action id is a contract slug
    rows = {d["label"]: d["value"] for d in st["details"]}
    assert rows["trash"].startswith("2 file(s)") and rows["trash kept"].startswith("3 days, at most 1 GB")
    code, res = comp.act("empty-trash")
    assert code == 200 and "Emptied the trash now: 2 file(s)" in json.dumps(res)
    assert T.usage(root)[0] == 0


def test_the_timer_purges_on_its_interval(tmp_path):
    root = tmp_path / "archive"
    _file(root / "incoming" / ".deleted.take-1.flac", 10, NOW - 8 * DAY)
    s = svc_for(root, trash_every_min=30)
    slept = []

    def sleep(sec):
        slept.append(sec)
        raise SystemExit
    try:
        server.trash_timer(s, sleep)
    except SystemExit:
        pass
    assert slept == [1800] and T.usage(root)[0] == 0


def test_a_bulk_delete_leaves_plays_review_asks_about():
    unknown = {"take": "671", "why": "waiting", "songs": [], "marks": [], "record_id": None, "recorded": "2026-12-30T22:06:00Z",
               "ended": "2026-12-30T22:10:00Z", "seconds": 252.0}
    blip = dict(unknown, take="672", recorded="2026-12-30T23:00:00Z", ended="2026-12-30T23:00:10Z", seconds=10.0)
    assert [t["take"] for t in joins.flushable([unknown, blip])] == ["671", "672"]
    assert [t["take"] for t in joins.flushable([unknown, blip], asked={671})] == ["672"]
