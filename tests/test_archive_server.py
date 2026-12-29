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


# ---------- unfiled takes (decision 81) ----------

def unfiled(root, take, **kw):
    """A take in incoming/ with real-ish audio bytes, as the keeper leaves it."""
    m = manifest(take, NOW - DAY, **kw)
    m["marks"] = [{"t": 10.0, "title": "Holly Jolly Christmas", "artist": "Dolly Parton", "source": "shazam_offset"},
                  {"t": 200.0, "title": "Christmas Is", "artist": "Dolly Parton", "source": "shazam_offset"},
                  {"t": 230.0, "title": "Christmas Is", "artist": "Dolly Parton", "source": "shazam_offset"}]
    drop(root, m)
    (root / "incoming" / f"take-{take}.flac").write_bytes(b"fLaC" + bytes(range(256)) * 40)
    return m


def svc_with_sessions(root, tmp_path, encoded=None):
    def encode(src, d, title, chs):
        import shutil
        shutil.copyfile(src, d / "session.flac")
        (d / "session.mp3").write_bytes(b"ID3")
        (d / "session.cue").write_text("TITLE")
        if encoded is not None:
            encoded.append((title, chs))
    cfg = vc.load_config({"archive": {"root": str(root)}, "sessions": {"dir": str(tmp_path / "sessions")},
                          "site": {"timezone": "America/Denver"}})
    return server.ArchiveService(cfg, clock=lambda: NOW, encode=encode)


def wait_saved(s, take):
    import time
    for _ in range(200):
        if take not in s.saving:
            return
        time.sleep(0.01)
    raise AssertionError("still saving")


def test_list_incoming_says_why(arch, tmp_path):
    unfiled(arch, "8", seconds=2200, music=(5, 2130))
    Keeper(arch).run(now=NOW, limit=lambda rid, side: 600)                     # overlong: stays unfiled
    unfiled(arch, "9", status="pending")
    m = unfiled(arch, "10", status="pending")
    m["status"] = "set_aside"
    (arch / "incoming/take-10.json").write_text(json.dumps(m))
    code, b = svc_with_sessions(arch, tmp_path).listIncoming()
    assert code == 200 and not vc.errors("api#/$defs/incoming_page", b)
    why = {t["take"]: t["why"] for t in b["takes"]}
    assert why == {"8": "overlong", "9": "waiting", "10": "set_aside"}
    t8 = next(t for t in b["takes"] if t["take"] == "8")
    assert t8["overlong"]["limit_s"] == 600 and t8["only_copy"] and t8["songs"] == ["Holly Jolly Christmas", "Christmas Is"]


def test_take_audio_is_served_in_ranges(arch, tmp_path):
    unfiled(arch, "9", status="pending")
    s = svc_with_sessions(arch, tmp_path)
    srv = server.serve(s, "127.0.0.1:0", token="t")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        req = urllib.request.Request(base + "/takes/9/audio", headers={"Authorization": "Bearer t", "Range": "bytes=4-9"})
        with urllib.request.urlopen(req, timeout=5) as r:
            assert r.status == 206 and r.read() == bytes(range(6)) and r.headers["Content-Range"].endswith(f"/{4 + 256 * 40}")
        req = urllib.request.Request(base + "/takes/2/audio", headers={"Authorization": "Bearer t"})     # a filed one too
        with urllib.request.urlopen(req, timeout=5) as r:
            assert r.status == 200 and r.headers["Content-Type"] == "audio/flac"
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(urllib.request.Request(base + "/takes/9/audio"), timeout=5)
        assert e.value.code == 401
    finally:
        srv.shutdown()


def test_save_as_session_copies_then_removes_the_take(arch, tmp_path):
    unfiled(arch, "9", status="pending")
    enc = []
    s = svc_with_sessions(arch, tmp_path, enc)
    code, b = s.saveTakeSession("9", body={"title": "A live set"})
    assert code == 202 and not vc.errors("api#/$defs/take_session", b)
    wait_saved(s, "9")
    d = tmp_path / "sessions" / b["session"]
    doc = json.loads((d / "session.json").read_text())
    assert doc["source_take"] == "9" and doc["title"] == "A live set" and doc["id"] == b["session"]
    off = 20.0                                                                  # manifest(): take_start = start + 20
    assert [(c["title"], c["start_s"]) for c in doc["chapters"]] == [("Holly Jolly Christmas", 0.0), ("Christmas Is", 200 + off)]
    assert not (arch / "incoming/take-9.flac").exists() and not (arch / "incoming/take-9.json").exists()
    assert b["session"] == "20270114-010000"                                    # 08:00 UTC, in local time (America/Denver)


def test_a_failed_save_keeps_the_take(arch, tmp_path):
    unfiled(arch, "9", status="pending")
    cfg = vc.load_config({"archive": {"root": str(arch)}, "sessions": {"dir": str(tmp_path / "sessions")}})

    def broken(src, d, title, chs):
        raise OSError("disk full")
    s = server.ArchiveService(cfg, clock=lambda: NOW, encode=broken)
    code, b = s.saveTakeSession("9")
    wait_saved(s, "9")
    assert (arch / "incoming/take-9.flac").exists() and not (tmp_path / "sessions" / b["session"]).exists()


def test_file_a_take_however_long_and_never_a_set_aside_one(arch, tmp_path):
    unfiled(arch, "8", seconds=2200, music=(5, 2130))
    Keeper(arch).run(now=NOW, limit=lambda rid, side: 600)
    s = svc_with_sessions(arch, tmp_path)
    code, b = s.fileTake("8")
    assert code == 200 and b["pinned"] and not vc.errors("api#/$defs/take_changed", b)
    Keeper(arch).run(now=NOW, limit=lambda rid, side: 600)
    assert kept(arch)["8"] == "best"
    m = unfiled(arch, "10", status="pending")
    m.update(status="set_aside", record_id=RID, side="A")
    (arch / "incoming/take-10.json").write_text(json.dumps(m))
    assert s.fileTake("10")[0] == 409
    assert s.fileTake("2")[0] == 404                                            # filed already


def test_delete_an_unfiled_take_but_not_one_still_recording(arch, tmp_path):
    unfiled(arch, "9", status="pending")
    s = svc_with_sessions(arch, tmp_path)
    code, b = s.deleteTake("9")
    assert code == 200 and b["deleted"] and b["record_id"] is None and not vc.errors("api#/$defs/take_changed", b)
    m = unfiled(arch, "11", status="pending")
    m["audio"]["chunks"] = ["take-11.c000.flac"]
    (arch / "incoming/take-11.json").write_text(json.dumps(m))
    assert s.deleteTake("11")[0] == 409


def test_set_aside_takes_are_unfiled_and_kept(arch):
    Keeper(arch).run(index={"2": {"status": "set_aside", "record_id": RID, "side": "A"}}, now=NOW + 400 * DAY)
    assert (arch / "incoming/take-2.flac").exists() and kept(arch).get("2") is None
