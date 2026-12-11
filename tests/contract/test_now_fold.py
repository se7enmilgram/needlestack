"""GET /now is a pure function of the event feed (fold_now). web-api must agree with it."""
import pytest

import needlestack.contracts as vc
from needlestack.testkit import scenario

E = vc.examples("event")


def numbered(evs, start=1):
    return [{"seq": i, **e} for i, e in enumerate(evs, start)]


def test_idle_before_anything():
    assert vc.fold_now([]) == vc.examples("now")["idle"]


def test_scaffold_evening_every_prefix_is_a_valid_now():
    evs = numbered(scenario.evening())
    for i in range(len(evs) + 1):
        vc.fold_now(evs[:i])                       # validates as `now` each time


def test_scaffold_evening_ends_idle_with_seq():
    evs = numbered(scenario.evening())
    now = vc.fold_now(evs)
    assert now == dict(vc.examples("now")["idle"], seq=len(evs))


def test_identified_track_shows_while_live():
    evs = numbered(scenario.evening())
    first_id = next(i for i, e in enumerate(evs) if e["type"] == "track.identified")
    now = vc.fold_now(evs[:first_id + 1])
    assert now["playing"]["title"] == "Disorder" and now["play_id"] == 1


def test_new_track_clears_title_until_identified():
    evs = numbered(scenario.evening())
    second_start = [i for i, e in enumerate(evs) if e["type"] == "track.started"][1]
    assert vc.fold_now(evs[:second_start + 1])["playing"] is None


def test_requests_sorted_by_votes_then_age():
    evs = numbered(scenario.evening())
    voted = next(i for i, e in enumerate(evs) if e["type"] == "request.voted")
    assert [r["id"] for r in vc.fold_now(evs[:voted + 1])["requests"]] == ["r2", "r1"]


def test_party_end_clears_requests():
    evs = numbered(scenario.evening())
    off = next(i for i, e in enumerate(evs) if e["type"] == "party.changed" and not e["data"]["active"])
    now = vc.fold_now(evs[:off + 1])
    assert now["requests"] == [] and now["party_id"] is None


def test_stream_down_clears_playing():
    evs = numbered([{"v": 1, "ts": "2026-12-10T20:00:00Z", "source": "identifier", **x} for x in (
        {"type": "stream.changed", "data": {"live": True}},
        {"type": "play.started", "data": {"play_id": 5}},
        {"type": "track.identified", "data": {"play_id": 5, "index": 0, "method": "manual", "evidence": ["cli"], "track": {"title": "x"}}},
        {"type": "stream.changed", "data": {"live": False}})])
    now = vc.fold_now(evs)
    assert now["playing"] is None and "play_id" not in now


def test_events_for_another_play_are_ignored():
    evs = numbered(scenario.evening()[:4])
    stray = {"v": 1, "seq": 99, "ts": "2026-12-10T20:00:00Z", "source": "identifier", "type": "play.ended",
             "data": {"play_id": 999, "duration_s": 1, "quality": "clean"}}
    assert vc.fold_now(evs + [stray])["play_id"] == 1


def test_unknown_types_are_skipped_but_advance_seq():
    evs = numbered(scenario.evening()[:3])
    odd = {"v": 1, "seq": 50, "ts": "2026-12-10T20:00:00Z", "source": "future", "type": "lamp.toggled", "data": {"x": 1}}
    now = vc.fold_now(evs + [odd])
    assert now["seq"] == 50 and now == dict(vc.fold_now(evs), seq=50)


def test_out_of_order_seq_is_a_contract_error():
    evs = numbered(scenario.evening()[:3])
    with pytest.raises(vc.ContractError):
        vc.fold_now([evs[1], evs[0]])
