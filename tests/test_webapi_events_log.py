"""The event log's one SQLite connection is shared by every handler thread: reads and writes must never interleave
(live, 2027-01-01: followers reconnecting at once got 'NoneType' from SELECT MIN(seq) while events were published)."""
import threading

from needlestack.webapi.eventlog import EventLog


def test_reads_while_publishing_from_many_threads_never_fail(tmp_path):
    log = EventLog(tmp_path / "e.sqlite3")
    errors, stop = [], threading.Event()

    def write():
        try:
            for i in range(300):
                log.publish({"v": 1, "type": "play.started", "source": "identifier", "data": {"play_id": i + 1}})
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e))
        finally:
            stop.set()

    def read():
        while not stop.is_set():
            try:
                page = log.since(0, 50)
                assert page["oldest_seq"] >= 0 and page["last_seq"] >= 0
            except Exception as e:  # noqa: BLE001 - collected and asserted below
                errors.append(repr(e))
                return

    threads = [threading.Thread(target=write)] + [threading.Thread(target=read) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors
    assert log.since(0, 1000)["last_seq"] == 300


def test_a_publish_that_fails_leaves_no_transaction_open(tmp_path):
    """The insert itself failing (here a trigger; a full disk in life) rolls back: the next publish works."""
    import pytest
    log = EventLog(tmp_path / "e.sqlite3")
    log._db.execute("CREATE TRIGGER boom BEFORE INSERT ON events WHEN NEW.source = 'boom' "
                    "BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    with pytest.raises(Exception, match="disk full"):
        log.publish({"v": 1, "type": "play.started", "source": "boom", "data": {"play_id": 1}})
    assert not log._db.in_transaction
    assert log.publish({"v": 1, "type": "play.started", "source": "identifier", "data": {"play_id": 2}})["seq"] >= 1


def test_the_high_water_file_is_fsynced(tmp_path, monkeypatch):
    """Written beside, fsynced and renamed: a power cut can't leave it empty (which would let seqs be reused)."""
    import os
    synced = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: synced.append(fd) or real(fd))
    log = EventLog(tmp_path / "e.sqlite3")
    log.publish({"v": 1, "type": "play.started", "source": "identifier", "data": {"play_id": 1}})
    assert synced and (tmp_path / "e.sqlite3.highwater").read_text() == "1"
    assert not (tmp_path / "e.sqlite3.highwater.tmp").exists()
