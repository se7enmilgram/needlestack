"""Chunked takes, the spool mover and the keeper's join: a RAM spool holds minutes, not a whole side."""
import json
import os
import shutil
import subprocess

import numpy as np
import pytest

import needlestack.contracts as vc
from needlestack.archive import mover
from needlestack.archive.keeper import ORPHAN_S, Keeper
from needlestack.archive.recorder import Recorder

RATE = 44100
BPS = RATE * 4


class Writer:
    def __init__(self, path, rate, channels):
        self.path, self.buf = path, bytearray()

    def write(self, b):
        self.buf += b

    def close(self):
        self.path.write_bytes(bytes(self.buf))


def tone(seconds, level=8000):
    t = np.arange(int(RATE * seconds)) / RATE
    return np.repeat((np.sin(2 * np.pi * 440 * t) * level).astype("<i2"), 2).tobytes()


def record(spool, seconds=9.0, chunk_s=2.0, status="labelled", on_feed=None):
    t = [1000.0]
    rec = Recorder(spool, pre_s=1, post_s=0.5, writer=Writer, clock=lambda: t[0], log=lambda *a: None,
                   validate=lambda m: vc.validate("archive", m), chunk_s=chunk_s)
    pcm = tone(seconds)
    step = BPS // 2
    st = None
    for i in range(0, len(pcm), step):
        if i >= BPS * 1 and st is None:
            st = {"take": 12, "state": "building", "started": t[0]}
        rec.feed(pcm[i:i + step], st)
        t[0] += 0.5
        if on_feed:
            on_feed()
    st = {"take": 12, "state": "closed", "status": status, "record_id": "local:1", "side": "A", "quality": 0.8}
    for _ in range(4):
        rec.feed(bytes(step), st)
        t[0] += 0.5
    return rec, pcm


def test_a_chunked_take_is_short_files_then_a_manifest_naming_them(tmp_path):
    rec, _ = record(tmp_path)
    man = json.loads((tmp_path / "take-12.json").read_text())
    vc.validate("archive", man)
    chunks = man["audio"]["chunks"]
    assert chunks == [f"take-12.c{i:03d}.flac" for i in range(1, len(chunks) + 1)] and len(chunks) >= 4
    sizes = [(tmp_path / c).stat().st_size for c in chunks]
    assert all(s <= 2 * BPS for s in sizes) and sum(sizes) == round(man["audio"]["seconds"] * BPS)
    assert man["audio"]["file"] == "take-12.flac" and not (tmp_path / "take-12.flac").exists()
    assert not list(tmp_path.glob("*.part"))


def test_a_chunk_is_visible_as_soon_as_it_closes_mid_take(tmp_path):
    seen = []
    record(tmp_path, on_feed=lambda: seen.append((sorted(p.name for p in tmp_path.glob("take-12.c*.flac")),
                                                  (tmp_path / "take-12.json").exists())))
    mid = [names for names, done in seen if names and not done]
    assert mid and mid[0] == ["take-12.c001.flac"]                        # shipped long before the side ends


def test_a_discarded_chunked_take_leaves_nothing_in_the_spool(tmp_path):
    record(tmp_path, status="rejected")
    assert not list(tmp_path.iterdir())


def test_unchunked_takes_are_unchanged(tmp_path):
    record(tmp_path, chunk_s=0)
    man = json.loads((tmp_path / "take-12.json").read_text())
    assert "chunks" not in man["audio"] and (tmp_path / "take-12.flac").exists() and man["audio"]["bytes"] > 0


# ---------- mover ----------

def test_the_mover_ships_audio_as_it_closes_and_the_manifest_last(tmp_path):
    spool, dest = tmp_path / "spool", tmp_path / "incoming"
    spool.mkdir()
    dest.mkdir()
    (tmp_path / "masters").mkdir()                                   # incoming is an archive's (mover.unready)
    (spool / "take-12.c001.flac").write_bytes(b"a" * 10)
    (spool / "take-12.c002.flac.part").write_bytes(b"b")               # still being written
    (spool / "take-12.json").write_text("{}")                          # (as if) the manifest raced ahead
    (spool / "archive-index.json").write_text('{"12": {}}')
    r = mover.step(spool, dest)
    assert r == {"audio": 1, "manifests": 0, "index": True}
    assert sorted(p.name for p in dest.iterdir()) == ["archive-index.json", "take-12.c001.flac"]
    assert (spool / "archive-index.json").exists()                     # the identifier keeps writing it
    os.replace(spool / "take-12.c002.flac.part", spool / "take-12.c002.flac")
    assert mover.step(spool, dest) == {"audio": 1, "manifests": 1, "index": False}
    assert sorted(p.name for p in spool.iterdir()) == ["archive-index.json"]
    assert not list(dest.glob(".*"))                                   # no temp files left behind


def test_the_mover_leaves_everything_when_the_share_is_gone(tmp_path):
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / "take-1.flac").write_bytes(b"x")
    with pytest.raises(OSError):
        mover.step(spool, tmp_path / "not-mounted")
    assert (spool / "take-1.flac").exists()
    logs = []
    mover.run(spool, tmp_path / "not-mounted", log=logs.append, sleep=lambda s: None, passes=3)
    assert len([x for x in logs if "can't ship" in x]) == 1             # said once, not every pass


def test_a_restart_mid_take_keeps_the_chunk_it_cut_short_and_numbers_on(tmp_path):
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / "take-12.c001.flac").write_bytes(b"first")               # closed, not shipped yet
    (spool / "take-12.c002.flac.part").write_bytes(b"cut short")      # the recorder died writing this one
    logs = []
    Recorder(spool, writer=Writer, log=logs.append, chunk_s=2.0)
    assert (spool / "take-12.c002.flac").read_bytes() == b"cut short" and not list(spool.glob("*.part"))
    assert "cut short" in logs[0]
    record(spool)                                                      # the same take, recorded on after the restart
    man = json.loads((spool / "take-12.json").read_text())
    assert man["audio"]["chunks"][0] == "take-12.c003.flac"            # never over the chunks from before
    assert (spool / "take-12.c001.flac").read_bytes() == b"first"
    dest = tmp_path / "incoming"
    dest.mkdir()
    (tmp_path / "masters").mkdir()                                   # incoming is an archive's (mover.unready)
    while mover.step(spool, dest)["audio"]:
        pass
    assert mover.step(spool, dest)["manifests"] == 0 and (dest / "take-12.json").exists()
    assert (dest / "take-12.c002.flac").read_bytes() == b"cut short"   # an orphan chunk: swept to the trash later


def test_a_restart_mid_take_without_chunks_keeps_the_cut_short_file_as_a_numbered_partial(tmp_path):
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / "take-12.flac.part").write_bytes(b"cut short")
    Recorder(spool, writer=Writer, log=lambda *a: None, clock=lambda: 1000.0)
    (kept,) = spool.glob("take-12.c9*.flac")
    assert kept.read_bytes() == b"cut short" and not list(spool.glob("*.part"))
    record(spool, chunk_s=0)
    assert (spool / "take-12.flac").exists() and kept.read_bytes() == b"cut short"
    dest = tmp_path / "incoming"
    dest.mkdir()
    (tmp_path / "masters").mkdir()                                   # incoming is an archive's (mover.unready)
    assert mover.step(spool, dest) == {"audio": 2, "manifests": 1, "index": False}   # the partial doesn't hold it up
    now = (dest / kept.name).stat().st_mtime + ORPHAN_S + 60
    assert Keeper(tmp_path, create=True, log=lambda *a: None, clock=lambda: now).join_chunks() == (0, 1)


# ---------- keeper ----------

def test_the_keeper_joins_chunks_then_files_the_take(tmp_path):
    spool, root = tmp_path / "spool", tmp_path / "archive"
    record(spool)
    (root / "incoming").mkdir(parents=True)
    (root / "masters").mkdir()
    while mover.step(spool, root / "incoming")["audio"]:
        pass
    joined = []

    def join(files, out):
        joined.append([f.name for f in files])
        out.write_bytes(b"".join(f.read_bytes() for f in files))
    k = Keeper(root, log=lambda *a: None, join=join, validate=lambda m: vc.validate("archive", m))
    rep = k.run(index={"12": {"status": "labelled", "record_id": "local:1", "side": "A"}})
    assert rep["joined"] == 1 and rep["attributed"] == 1 and len(joined[0]) >= 4
    d = root / "masters" / "local_1" / "A"
    man = json.loads((d / "take-12.json").read_text())
    assert "chunks" not in man["audio"] and man["audio"]["bytes"] == (d / "take-12.flac").stat().st_size
    assert not list((root / "incoming").glob("take-12*"))


def test_a_take_whose_chunks_are_still_arriving_waits(tmp_path):
    root = tmp_path / "a"
    inc = root / "incoming"
    inc.mkdir(parents=True)
    m = {"v": 1, "take": "5", "status": "labelled", "record_id": "local:1", "side": "A", "replay": False,
         "audio": {"file": "take-5.flac", "rate": RATE, "bits": 16, "channels": 2, "seconds": 4.0,
                   "chunks": ["take-5.c001.flac", "take-5.c002.flac"]},
         "recorded": {"start": 1.0, "end": 5.0, "take_start": 2.0},
         "levels": {"peak_db": -3.0, "rms_db": -20.0, "floor_db": -58.0, "clipped": 0}, "envelope": [],
         "trim": None, "quality": 0.5, "marks": [], "overlap": None, "kept": None}
    vc.validate("archive", m)
    (inc / "take-5.json").write_text(json.dumps(m))
    (inc / "take-5.c001.flac").write_bytes(b"x")
    rep = Keeper(root, create=True, log=lambda *a: None, join=lambda f, o: 1 / 0).run()
    assert rep["joined"] == 0 and rep["waiting"] == 1 and (inc / "take-5.json").exists()


def test_chunks_nobody_claims_are_swept_after_six_hours(tmp_path):
    inc = tmp_path / "incoming"
    inc.mkdir()
    old, new = inc / "take-8.c001.flac", inc / "take-9.c001.flac"
    old.write_bytes(b"x")
    new.write_bytes(b"x")
    now = old.stat().st_mtime
    os.utime(old, (now - ORPHAN_S - 60, now - ORPHAN_S - 60))
    k = Keeper(tmp_path, create=True, log=lambda *a: None, clock=lambda: now)
    assert k.join_chunks() == (0, 1) and not old.exists() and new.exists()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_ffmpeg_join_is_lossless_and_sample_exact(tmp_path):
    from needlestack.archive.keeper import ffmpeg_join
    pcm = tone(5.3)
    parts, n = [], BPS * 2
    for i in range(0, len(pcm), n):
        f = tmp_path / f"take-1.c{i // n + 1:03d}.flac"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "s16le", "-ar", str(RATE), "-ac", "2", "-i", "-",
                        "-c:a", "flac", str(f)], input=pcm[i:i + n], check=True)
        parts.append(f)
    out = tmp_path / "take-1.flac"
    ffmpeg_join(parts, out)
    back = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(out), "-f", "s16le", "-"], capture_output=True,
                          check=True).stdout
    assert back == pcm and not list(tmp_path.glob("*.list"))


def test_the_command_line_chunk_reaches_the_recorder_not_the_read_size(monkeypatch, tmp_path):
    # 2026-12-19: run() named its read size chunk_s too, so --chunk 300 made it read audio (and the side state) in
    # 5-minute blocks, and the recorder got no chunking at all: one big FLAC per take, edges off by minutes.
    from needlestack.archive import recorder as r
    got = {}

    class FakeRecorder(Recorder):
        def __init__(self, spool, **kw):
            got.update(kw)
            super().__init__(spool, **kw)

    class FakeProc:
        def __init__(self, *a, **k):
            self.stdout = self
        def read(self, n):
            got["read"] = n
            return b""
        def wait(self):
            return 0
    monkeypatch.setattr(r, "Recorder", FakeRecorder)
    monkeypatch.setattr(r.subprocess, "Popen", FakeProc)
    with pytest.raises(OSError, match="stopped"):
        r.main(["--state", str(tmp_path / "side.json"), "--spool", str(tmp_path / "spool"), "--chunk", "300"])
    assert got["chunk_s"] == 300
    assert got["read"] <= 44100 * 2 * 2                                  # at most a second of audio per feed()


def test_the_keeper_gate_runs_on_new_arrivals_and_hourly_otherwise(tmp_path):
    from needlestack.archive.keeper import gate
    inc = tmp_path / "incoming"
    inc.mkdir()
    idx, st = inc / "archive-index.json", tmp_path / "gate.json"
    idx.write_text("{}")
    assert gate(tmp_path, idx, st, now=1000) == (True, "first run")
    assert gate(tmp_path, idx, st, now=1300)[0] is False                 # nothing new: the 5-minute timer skips
    (inc / "take-9.c001.flac").write_bytes(b"x" * 10)
    assert gate(tmp_path, idx, st, now=1301) == (True, "changed")         # a chunk arrived
    (inc / ".take-9.c002.flac.moving").write_bytes(b"x")                  # the mover's hidden temp: not yet
    assert gate(tmp_path, idx, st, now=1302)[0] is False
    idx.write_text('{"takes": {}}')
    assert gate(tmp_path, idx, st, now=1303)[0] is True                   # the identifier learned something
    assert gate(tmp_path, idx, st, now=1303 + 3600)[1].endswith("since the last run")


def test_export_runs_its_on_change_hook_only_when_files_changed(tmp_path):
    from needlestack.archive.export import Exporter
    hook = tmp_path / "hook.log"
    ex = Exporter(tmp_path / "lib", log=lambda *a: None) if "log" in Exporter.__init__.__code__.co_varnames else Exporter(tmp_path / "lib")
    ex.run([], {"albums": []}, on_change=f"echo ran >> {hook}")
    assert not hook.exists()                                              # nothing written: Plex isn't bothered


def test_a_cut_short_file_never_overwrites_a_numbered_partial(tmp_path):
    """Every c9NN taken but one below the clock's starting point: that one is used. All taken: kept under its own
    name. Never over another file."""
    spool = tmp_path / "spool"
    spool.mkdir()
    for k in range(900, 1000):
        if k != 905:
            (spool / f"take-12.c{k}.flac").write_bytes(b"old %d" % k)
    (spool / "take-12.flac.part").write_bytes(b"cut short")
    Recorder(spool, writer=Writer, log=lambda *a: None, clock=lambda: 1050.0)    # starts looking at c950
    assert (spool / "take-12.c905.flac").read_bytes() == b"cut short"
    (spool / "take-12.flac.part").write_bytes(b"again")
    logs = []
    Recorder(spool, writer=Writer, log=logs.append, clock=lambda: 1050.0)
    assert all((spool / f"take-12.c{k}.flac").read_bytes() == b"old %d" % k for k in range(900, 1000) if k != 905)
    (kept,) = spool.glob("take-12.kept-*.flac")
    assert kept.read_bytes() == b"again" and not list(spool.glob("*.part")) and "all taken" in logs[0]


def test_the_mover_refuses_an_incoming_that_may_be_an_unmounted_share(tmp_path):
    spool, dest = tmp_path / "spool", tmp_path / "mnt"
    spool.mkdir()
    dest.mkdir()                                             # a bare mountpoint: exists, empty, not mounted
    (spool / "take-1.flac").write_bytes(b"x")
    with pytest.raises(OSError, match="mount point"):
        mover.step(spool, dest)
    assert (spool / "take-1.flac").exists() and list(dest.iterdir()) == []
    (dest / mover.MARKER).touch()                            # a plain local folder, marked as meant
    assert mover.step(spool, dest)["audio"] == 1
    inside = tmp_path / "archive" / "incoming"               # an archive's incoming/: masters/ beside it
    inside.mkdir(parents=True)
    assert mover.unready(inside) and not (tmp_path / "archive" / "masters").mkdir() and mover.unready(inside) is None
    assert mover.unready(tmp_path / "gone").endswith("(share not mounted?)")


def test_the_mover_trusts_a_mount_point(tmp_path, monkeypatch):
    dest = tmp_path / "share"
    dest.mkdir()
    monkeypatch.setattr(mover.os.path, "ismount", lambda p: str(p) == str(dest))
    assert mover.unready(dest) is None


def test_setup_makes_a_new_archive_on_purpose_and_checks_incoming(tmp_path):
    from types import SimpleNamespace

    from needlestack.archive import setup_checks as C
    from needlestack.setup import SetupCheckFailed
    with pytest.raises(SetupCheckFailed):
        C.archive_root(str(tmp_path / "gone"))
    assert "dry-run" in C.archive_root(str(tmp_path), SimpleNamespace(dry=True)) and not (tmp_path / "masters").exists()
    assert "made a new archive" in C.archive_root(str(tmp_path), SimpleNamespace(dry=False))
    assert C.archive_root(str(tmp_path)) is None                      # already one: nothing to say
    assert C.incoming_dir(str(tmp_path / "incoming")) is None and C.incoming_dir("") is None
    (tmp_path / "mnt" / "bare").mkdir(parents=True)
    with pytest.raises(SetupCheckFailed, match="mount point"):
        C.incoming_dir(str(tmp_path / "mnt" / "bare"))
