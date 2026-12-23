"""The panel host's watchdog (2026-12-23: the screen froze while host and panel both ran; a restart fixed it)."""
import pytest

from needlestack.panel import host as H
from test_panel import T0, ev, make_host

NAMED = ev("track.identified", {"play_id": 7, "index": 0, "method": "local", "evidence": ["x"],
                                "track": {"title": "Blister in the Sun", "n": "A3",
                                          "record_id": "rg:c03aba2b-48ad-384b-b48a-de669eeffde7"}}, T0 + 9)
EVS = [ev("stream.changed", {"live": True}, T0), ev("play.started", {"play_id": 7}, T0), NAMED]


def test_a_screen_that_follows_its_events_is_left_alone():
    h, panel, clock, mono = make_host(EVS)
    clock[0] = T0 + 20
    h.step()
    mono[0] += H.CHECK_S + 1
    h.step()
    assert h.check_at is None and not h.mismatch


def test_a_screen_that_stopped_following_its_events_is_stuck():
    h, panel, clock, mono = make_host(EVS[:2])
    clock[0] = T0 + 20
    h.step()
    h.m.event = lambda e: None                          # the running model stops taking events (what froze)
    h.source.events = [NAMED]
    h.step()
    mono[0] += H.CHECK_S + 1
    h.step()                                            # first mismatch: wait and look again
    assert h.mismatch
    mono[0] += H.RECHECK_S + 1
    with pytest.raises(H.Stuck, match="the events say track"):
        h.step()


def test_a_mismatch_that_clears_itself_is_forgiven():
    h, panel, clock, mono = make_host(EVS)
    clock[0] = T0 + 20
    h.step()
    h.m.say("Saved", clock[0], 25)                      # a note is UI state: carried over, never a mismatch
    mono[0] += H.CHECK_S + 1
    h.step()
    assert h.check_at is None


def test_a_stalled_network_thread_is_stuck():
    h, panel, clock, mono = make_host()
    h.background = True
    h.step()
    mono[0] += H.NET_STALL_S + 1
    with pytest.raises(H.Stuck, match="network thread"):
        h.step()


def test_run_exits_for_the_service_manager_to_restart(monkeypatch):
    h, panel, clock, mono = make_host()
    monkeypatch.setattr(H.threading, "Thread", lambda **k: type("T", (), {"start": lambda self: None})())
    monkeypatch.setattr(h, "step", lambda: (_ for _ in ()).throw(H.Stuck("test")))
    with pytest.raises(SystemExit) as e:
        h.run()
    assert e.value.code == 3
