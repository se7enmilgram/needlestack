"""The identifier's prints sender (identifier/printsclient.py): bounded at close, nothing lost."""
import threading
import time

from needlestack.identifier.printsclient import BATCH, Building, Rejected, Unavailable


class Store:
    def __init__(self, down=True):
        self.down, self.got = down, {}

    def add_prints(self, play_id, seq, batch):
        if self.down:
            raise Unavailable("prints unreachable")
        self.got[seq] = len(batch)
        return {"next_seq": seq + 1}


def _prints(n):
    return [[i, 1, i + 1, 2, i + 2, 3] for i in range(n)]


def test_stop_gives_up_after_its_timeout_and_says_what_was_never_stored():
    s = Store(down=True)
    b = Building(s, 7, 0.016, retry_s=0.05, log=lambda *a: None)
    b.add(_prints(BATCH + 10), 1.0)
    t0 = time.monotonic()
    left = b.stop(timeout=0.3)
    assert time.monotonic() - t0 < 2
    assert [seq for seq, _ in left] == [0, 1] and len(left[0][1]) == BATCH


def test_what_was_left_is_sent_first_by_the_next_building():
    s = Store(down=True)
    b = Building(s, 7, 0.016, retry_s=0.05, log=lambda *a: None)
    b.add(_prints(BATCH), 1.0)
    left = b.stop(timeout=0.2)
    s.down = False
    b2 = Building(s, 7, 0.016, next_seq=0, retry_s=0.05, log=lambda *a: None)
    b2.requeue(left)
    b2.add(_prints(5), 2.0)
    assert b2.stop(timeout=5) == []
    assert s.got == {0: BATCH, 1: 5}


def test_a_refused_batch_is_not_left():
    class Refuses(Store):
        def add_prints(self, *a):
            raise Rejected(409, "closed")
    b = Building(Refuses(), 7, 0.016, log=lambda *a: None)
    b.add(_prints(3), 1.0)
    assert b.stop(timeout=2) == []


def test_flush_waits_at_most_its_timeout():
    gate = threading.Event()

    class Slow(Store):
        def add_prints(self, *a):
            gate.wait(5)
            return super().add_prints(*a)
    b = Building(Slow(down=False), 7, 0.016, log=lambda *a: None)
    b.add(_prints(3), 1.0)
    assert b.flush(wait=True, timeout=0.1) is False
    gate.set()
    assert b.flush(wait=True, timeout=5) is True


def test_sync_mode_sends_a_missed_batch_again_before_the_next():
    """Sync (no sender thread): a batch the store missed is sent again, in order, before the ones after it; the store
    refuses a batch out of order, so sending the next one first lost it and everything after."""
    import pytest

    class Ordered(Store):
        def add_prints(self, play_id, seq, batch):
            if self.down:
                raise Unavailable("prints unreachable")
            if seq != len(self.got):
                raise Rejected(f"batch {len(self.got)} is missing")
            return super().add_prints(play_id, seq, batch)
    s = Ordered(down=True)
    b = Building(s, 7, 0.016, sync=True, log=lambda *a: None)
    with pytest.raises(Unavailable):
        b.add(_prints(BATCH), 1.0)
    s.down = False
    b.add(_prints(BATCH), 2.0)
    assert s.got == {0: BATCH, 1: BATCH} and b.left() == []


def test_sync_requeue_keeps_every_batch_when_the_store_is_down():
    import pytest
    b = Building(Store(down=True), 7, 0.016, sync=True, log=lambda *a: None)
    with pytest.raises(Unavailable):
        b.requeue([(0, _prints(3)), (1, _prints(2))])
    assert [seq for seq, _ in b.left()] == [0, 1]
