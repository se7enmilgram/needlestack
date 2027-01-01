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
