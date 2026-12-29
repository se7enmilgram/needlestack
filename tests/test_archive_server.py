"""The archive component (decision 74): a record's takes per side, pinning a master, deleting a spare, the keeper lock."""
import json
import threading
import urllib.request

import pytest

import needlestack.contracts as vc
from needlestack.archive import keeper, server
from needlestack.archive.keeper import Keeper
from test_archive import DAY, drop, kept, manifest

RID = "local:1"
KIND = {"takes_page": "api#/$defs/takes_page", "take_changed": "api#/$defs/take_changed"}
NOW = 1_800_000_000.0


def svc_for(root, **a):
    return server.ArchiveService(vc.load_config({"archive": {"root": str(root), **a}}), clock=lambda: NOW)


@pytest.fixture
def arch(tmp_path):
    """Three takes of side A, ranked by the keeper: 2 is best (cleanest), 1 and 3 spares."""
    root = tmp_path / "archive"
    for take, clipped in (("1", 40), ("2", 0), ("3", 900)):
        drop(root, manifest(take, NOW - 5 * DAY + int(take) * 3600, clipped=clipped))
    Keeper(root, validate=lambda m: vc.validate("archive", m)).run(now=NOW)
    return root


def test_list_takes_per_side_master_first(arch):
    code, b = svc_for(arch).listTakes(record_id=RID)
    assert code == 200 and not vc.errors(KIND["takes_page"], b)
    [side] = b["sides"]
    assert side["side"] == "A" and "pinned" not in side
    assert [(t["take"], t["kept"]) for t in side["takes"]] == [("2", "best"), ("1", "spare"), ("3", "spare")]
    best, spare = side["takes"][0], side["takes"][1]
    assert "prune_after" not in best and spare["prune_after"].startswith("20")
    assert best["music_s"] == 580.0 and best["pinned"] is False and b["waiting"] == 0
    assert svc_for(arch).listTakes(record_id="local:2")[1]["sides"] == []
    assert svc_for(arch).listTakes(record_id="")[0] == 422


def test_waiting_counts_takes_labelled_but_not_yet_moved(arch):
    drop(arch, manifest("9", NOW))                      # labelled, not moved under masters/ yet
    assert svc_for(arch).listTakes(record_id=RID)[1]["waiting"] == 1


def test_a_pinned_take_becomes_the_master_on_the_next_run(arch):
    s = svc_for(arch)
    code, b = s.pinTake("3")
    assert code == 200 and b == {"take": "3", "record_id": RID, "side": "A", "pinned": True, "kept": "spare"}
    assert not vc.errors(KIND["take_changed"], b)
    assert s.listTakes(record_id=RID)[1]["sides"][0]["pinned"] == "3"
    Keeper(arch).run(now=NOW)
    assert kept(arch)["3"] == "best" and kept(arch)["2"] != "best"
    t = s.listTakes(record_id=RID)[1]["sides"][0]["takes"]
    assert t[0]["take"] == "3" and t[0]["pinned"] and "prune_after" not in t[0]
    code, b = s.unpinTake("3")
    assert code == 200 and not b["pinned"]
    Keeper(arch).run(now=NOW)
    assert kept(arch)["2"] == "best"
    assert s.unpinTake("3")[0] == 409                    # not pinned any more
    assert s.pinTake("nope")[0] == 404 and s.pinTake("../x")[0] == 404


def test_a_pinned_master_is_never_pruned(arch):
    svc_for(arch).pinTake("3")
    Keeper(arch).run(now=NOW + 365 * DAY, grace_days=30)  # every spare is past its grace period
    assert kept(arch) == {"3": "best"}


def test_only_spares_are_deleted(arch):
    s = svc_for(arch)
    assert s.deleteTake("2")[0] == 409                   # the master
    s.pinTake("1")
    assert s.deleteTake("1")[0] == 409                   # chosen by hand
    code, b = s.deleteTake("3")
    assert code == 200 and b["deleted"] and not vc.errors(KIND["take_changed"], b)
    side = next((arch / "masters").iterdir()).iterdir().__next__()
    assert not list(side.glob("take-3.*"))
    assert s.deleteTake("3")[0] == 404


def test_changes_wait_for_no_keeper_run(arch):
    s = svc_for(arch)
    with keeper.lock(arch):
        assert s.pinTake("3")[0] == 409 and s.deleteTake("3")[0] == 409
        assert s.listTakes(record_id=RID)[0] == 200      # reads never take the lock
    assert s.pinTake("3")[0] == 200


def test_the_keeper_gate_notices_a_pin(arch, tmp_path):
    state = tmp_path / "gate.json"
    assert keeper.gate(arch, None, state, now=NOW)[0]
    assert not keeper.gate(arch, None, state, now=NOW + 60)[0]
    svc_for(arch).pinTake("1")
    go, why = keeper.gate(arch, None, state, now=NOW + 120)
    assert go and why == "changed"


def test_http_reads_open_changes_admin(arch):
    s = svc_for(arch)
    srv = server.serve(s, "127.0.0.1:0", token="t")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(method, path, token=None):
        req = urllib.request.Request(base + path, method=method, headers={"Authorization": f"Bearer {token}"} if token else {})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    try:
        code, b = call("GET", "/takes?record_id=local%3A1")
        assert code == 200 and len(b["sides"][0]["takes"]) == 3
        assert call("POST", "/takes/3/pin")[0] == 401
        assert call("POST", "/takes/3/pin", "t")[0] == 200
        assert call("DELETE", "/takes/3/pin", "t")[0] == 200
        assert call("DELETE", "/takes/3", "t")[1]["deleted"]
        assert call("PUT", "/takes/3", "t")[0] == 405
        code, st = call("GET", "/component/status")
        assert code == 200 and st["component"] == "archive" and st["active"]["state"] == "green"
        assert "1 records, 2 takes" in st["active"]["reason"]
    finally:
        srv.shutdown()


def test_status_red_when_the_share_is_gone(tmp_path):
    c = server.component(svc_for(tmp_path / "missing"), every_s=0)
    assert c.status()["active"]["state"] == "red"


def test_a_take_too_long_for_its_side_turns_the_archive_yellow(arch):
    drop(arch, manifest("9", NOW, seconds=2200, music=(5, 2130)))
    Keeper(arch).run(now=NOW, limit=lambda rid, side: 600)
    st = server.component(svc_for(arch), every_s=0).status()
    assert st["active"]["state"] == "yellow" and "too long for their side" in st["active"]["reason"]
    assert {"label": "too long for their side", "value": "1", "state": "yellow"} in st["details"]
