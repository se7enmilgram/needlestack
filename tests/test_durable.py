"""State that matters is written whole or not at all (needlestack.durable): covers, the identifier's resume file and
staging ids, feed cursors, the publisher's state."""
import os
import threading

import pytest

from needlestack import durable


def test_a_failed_write_leaves_the_old_file_and_no_temp(tmp_path, monkeypatch):
    f = tmp_path / "resume.json"
    durable.write_text(f, "old")

    def boom(fd):
        raise OSError("disk gone")
    monkeypatch.setattr(durable.os, "fsync", boom)
    with pytest.raises(OSError):
        durable.write_text(f, "new, but never whole")
    assert f.read_text() == "old" and [p.name for p in tmp_path.iterdir()] == ["resume.json"]


def test_writers_of_one_file_never_share_a_temp(tmp_path):
    f, errors = tmp_path / "c.jpg", []
    big = [bytes([i]) * 200_000 for i in range(8)]

    def write(b):
        try:
            for _ in range(20):
                durable.write_bytes(f, b)
                got = f.read_bytes()
                assert len(got) == 200_000 and len(set(got)) == 1     # always one writer's whole file
        except Exception as e:                                        # noqa: BLE001 - reported below
            errors.append(e)
    ts = [threading.Thread(target=write, args=(b,)) for b in big]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors and not [p for p in tmp_path.iterdir() if p.name != "c.jpg"]


def test_the_mode_is_the_umask_s(tmp_path):
    old = os.umask(0o022)
    try:
        durable.write_bytes(tmp_path / "x", b"1")
    finally:
        os.umask(old)
    assert (tmp_path / "x").stat().st_mode & 0o777 == 0o644


@pytest.fixture
def spy(monkeypatch):
    seen = []
    real_b, real_t = durable.write_bytes, durable.write_text
    monkeypatch.setattr(durable, "write_bytes", lambda p, d, *a: (seen.append(os.path.basename(str(p))), real_b(p, d, *a))[1])
    monkeypatch.setattr(durable, "write_text", lambda p, t, *a: (seen.append(os.path.basename(str(p))), real_t(p, t, *a))[1])
    return seen


def test_the_resume_file_is_written_durably(tmp_path, spy):
    from test_identifier_live import RATE, SEEDS, UP, WIN, Rig, labelled_first_play
    first = labelled_first_play(tmp_path)
    r = Rig(tmp_path, svc=first.svc, data=tmp_path)
    b, _ = r.pcm(SEEDS[UP], 2)
    n = int(RATE * WIN) * 2
    r.feed_bytes(b[:int(100 * RATE) * 2 // n * n])
    r.live.suspend()
    assert "resume.json" in spy and (tmp_path / "resume.json").exists()
