"""Print traces (decision 72): written off the audio path, cut-short traces closed by a scan."""
import gzip
import json
import threading
import time
import zlib

from needlestack.identifier import trace as tm

HEADER = {"scope": "play", "engine": {"name": "toy", "version": "1"}, "rate": 16000, "win": 0.5, "step_s": 0.008,
          "started": "2026-12-25T00:00:00Z", "mode": "staging", "key": "ns-1-abc", "pre_db": [-60.0]}


def _windows(n):
    return [{"t": 0.5 * (i + 1), "db": -20.0, "p": [[i, 1, i + 1, 2, i + 2, 3]]} for i in range(n)]


def test_a_trace_is_a_part_file_until_it_closes(tmp_path):
    path = tmp_path / "plays" / "a.jsonl.gz"
    w = tm.TraceWriter(path, HEADER)
    for r in _windows(4):
        w.window(r["t"], r["db"], r["p"])
    w.close({"t": 2.0, "closed": 2.0})
    assert w.wait(5)
    assert path.exists() and not list(tmp_path.glob("plays/*.part"))
    header, rows, end = tm.read(path)
    assert header["key"] == "ns-1-abc" and len(rows) == 4 and end == {"t": 2.0, "closed": 2.0}


def _cut_short(part, lines):
    """What a crash leaves: everything up to the last flush, no gzip trailer."""
    c = zlib.compressobj(6, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
    data = c.compress("".join(json.dumps(x) + "\n" for x in lines).encode()) + c.flush(zlib.Z_SYNC_FLUSH)
    data += c.compress(b'{"t": 99, "db": -2')                       # a line the crash cut in half
    part.write_bytes(data)


def test_a_scan_closes_a_cut_short_trace_and_keeps_what_was_written(tmp_path):
    part = tmp_path / "b.jsonl.gz.part"
    _cut_short(part, [{"kind": tm.KIND, "v": 1, **HEADER}] + _windows(6))
    got = tm.scan(tmp_path, stale_s=0)
    assert (got["repaired"], got["windows"], got["unreadable"]) == (1, 6, 0)
    assert not part.exists()
    header, rows, end = tm.read(tmp_path / "b.jsonl.gz")
    assert len(rows) == 6 and end["truncated"] is True and end["t"] == 3.0


def test_a_scan_leaves_fresh_and_open_traces_alone(tmp_path):
    fresh = tmp_path / "c.jsonl.gz.part"
    _cut_short(fresh, [{"kind": tm.KIND, "v": 1, **HEADER}])
    assert tm.scan(tmp_path)["skipped"] == 1 and fresh.exists()          # touched just now: someone may be writing
    w = tm.TraceWriter(tmp_path / "d.jsonl.gz", HEADER)
    w.window(0.5, -20.0, [])
    time.sleep(0.2)
    got = tm.scan(tmp_path, stale_s=0)
    assert got["skipped"] == 1 and (tmp_path / "d.jsonl.gz.part").exists()   # this process's own open trace
    w.close({"t": 0.5, "closed": 0.5})
    assert w.wait(5)


def test_a_part_with_nothing_readable_is_set_aside(tmp_path):
    (tmp_path / "e.jsonl.gz.part").write_bytes(b"not gzip at all")
    got = tm.scan(tmp_path, stale_s=0)
    assert got["unreadable"] == 1 and (tmp_path / "e.jsonl.gz.part.unreadable").exists()


def test_a_stalled_share_never_blocks_the_loop(tmp_path, monkeypatch):
    stall = threading.Event()
    real_open = gzip.open

    def slow_open(*a, **k):
        stall.wait(10)                                                   # a hard NFS mount, server away
        return real_open(*a, **k)
    monkeypatch.setattr(tm.gzip, "open", slow_open)
    logs = []
    w = tm.TraceWriter(tmp_path / "f.jsonl.gz", HEADER, log=logs.append, queue_max=5)
    t0 = time.monotonic()
    for r in _windows(50):
        w.window(r["t"], r["db"], r["p"])
    w.close({"t": 25.0, "closed": 25.0})
    assert time.monotonic() - t0 < 0.5                                   # queued or dropped, never waited for
    assert w.dropped and any("isn't keeping up" in m for m in logs)
    stall.set()
    assert w.wait(5)
    header, rows, end = tm.read(tmp_path / "f.jsonl.gz")
    assert end["truncated"] is True and len(rows) < 50


def test_the_identifier_card_offers_a_trace_scan(tmp_path):
    from test_identifier_live import Rig
    from needlestack.identifier.server import component
    (tmp_path / "id").mkdir()
    r = Rig(tmp_path, mode="staging", data=tmp_path / "id")
    assert "scan-traces" not in [a["id"] for a in component(r.live).status()["actions"]]   # traces off: no action
    r.live.cfg["traces"] = True
    plays = tmp_path / "id" / "traces"
    plays.mkdir()
    _cut_short(plays / "g.jsonl.gz.part", [{"kind": tm.KIND, "v": 1, **HEADER}] + _windows(3))
    import os
    os.utime(plays / "g.jsonl.gz.part", (time.time() - 3600, time.time() - 3600))
    comp = component(r.live)
    st = comp.status()
    assert "scan-traces" in [a["id"] for a in st["actions"]]
    code, body = comp.act("scan-traces")
    assert code == 200 and "1 cut-short trace(s) closed (3 windows kept)" in body["message"], body
    det = {d["label"]: d["value"] for d in comp.status()["details"]}
    assert det["print traces"].startswith("on: ") and "UTC: 1 closed, 0 unreadable" in det["last trace scan"]
