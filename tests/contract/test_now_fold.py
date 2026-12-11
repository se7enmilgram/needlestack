"""GET /now is a pure function of the event feed (fold_now). web-api must agree with it."""
import pytest

import vinyl_contracts as vc

E = vc.examples("event")


def seq(*names):
    return [E[n] for n in names]


def test_idle_before_anything():
    assert vc.fold_now([]) == {"v": 1, "seq": 0, "playing": False}


def test_play_then_identified_track_shows_now_playing():
    now = vc.fold_now(seq("play.started", "track.started", "track.identified.local"))
    assert now["playing"] and now["play_id"] == 120
    assert now["track"]["title"] == "Disorder"
    vc.validate("now", now)


def test_new_track_clears_previous_title_until_identified():
    evs = seq("play.started", "track.started", "track.identified.local")
    nxt = dict(E["track.started"], seq=106, data={"play_id": 120, "index": 1, "offset_s": 209.0})
    assert "track" not in vc.fold_now(evs + [nxt])


def test_play_ended_goes_idle():
    now = vc.fold_now(seq("play.started", "track.identified.local", "play.ended"))
    assert now["playing"] is False and "play_id" not in now and "track" not in now


def test_events_for_another_play_are_ignored():
    stray = dict(E["play.ended"], seq=200, data=dict(E["play.ended"]["data"], play_id=999))
    assert vc.fold_now(seq("play.started") + [stray])["playing"] is True


def test_listeners():
    assert vc.fold_now(seq("listeners.changed"))["listeners"] == 2


def test_out_of_order_seq_is_a_contract_error():
    with pytest.raises(vc.ContractError):
        vc.fold_now(seq("track.identified.local", "play.started"))


def test_invalid_event_is_a_contract_error():
    with pytest.raises(vc.ContractError):
        vc.fold_now([vc.examples("event", valid=False)["unknown-type"]])
