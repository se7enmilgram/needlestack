"""The panel starts from GET /now: a model seeded with fold_now(events[:i]) and fed events[i:] shows what a model fed
every event shows, at every cut point and clock time."""
from datetime import datetime, timedelta, timezone

import needlestack.contracts as vc
from needlestack.panel.host import _replay
from needlestack.panel.model import Model, Settings

T0 = datetime(2026, 12, 30, 20, 0, tzinfo=timezone.utc)
TRACK = {"title": "Disorder", "artist": "Joy Division", "album": "Unknown Pleasures", "n": "A1",
         "record_id": "rg:0d78f9b4-0000-4000-8000-000000000001", "side": "A"}


def ev(seq, secs, type_, data):
    return {"seq": seq, "v": 1, "ts": (T0 + timedelta(seconds=secs)).isoformat().replace("+00:00", "Z"),
            "source": "identifier", "type": type_, "data": data}


def evening():
    return [
        ev(1, 0, "stream.changed", {"live": True}),
        ev(2, 1, "listeners.changed", {"count": 2, "where": []}),
        ev(3, 5, "play.started", {"play_id": 7}),
        ev(4, 40, "track.identified", {"play_id": 7, "index": 0, "track": TRACK, "method": "recognizer",
                                        "recognizer": "acr-cloud", "evidence": ["test"]}),
        ev(5, 200, "track.started", {"play_id": 7, "index": 1, "offset_s": 195.0}),
        ev(6, 260, "track.identified", {"play_id": 7, "index": 1, "track": dict(TRACK, n="A2", title="Day of the Lords"),
                                         "method": "local", "evidence": ["test"]}),
        ev(7, 600, "play.ended", {"play_id": 7, "duration_s": 580.0, "quality": "clean", "status": "labelled"}),
    ]


def valid(evs):
    return [vc.validate("event", e) for e in evs]


def screens(m, times):
    return [{k: v for k, v in m.screen(t).items()} for t in times]


def test_seeded_model_matches_one_fed_every_event():
    evs = valid(evening())
    t0 = T0.timestamp()
    times = [t0 + s for s in (10, 50, 130, 210, 300, 610, 700, 1000)]
    full = Model(Settings())
    for e in evs:
        full.event(e)
    for cut in range(len(evs) + 1):
        m = Model(Settings())
        m.seed(vc.fold_now(evs[:cut]))
        for e in evs[cut:]:
            m.event(e)
        assert screens(m, times) == screens(full, times), cut


def test_seeded_mid_track_shows_the_track_and_how_it_was_named():
    evs = valid(evening())
    now = vc.fold_now(evs[:4])
    assert now["play_at"] == T0.timestamp() + 5 and now["track"]["method"] == "recognizer"
    m = Model(Settings())
    m.seed(now)
    sc = m.screen(T0.timestamp() + 100)
    assert sc["kind"] == "track" and sc["title"] == "Disorder" and sc["by"] == "Acr Cloud" and sc["elapsed_s"] == 95.0


def test_ended_play_leaves_silent_since_for_the_countdown():
    now = vc.fold_now(valid(evening()))
    assert now["silent_since"] == T0.timestamp() + 585 and "track" not in now and "play_at" not in now
    m = Model(Settings(live_window_s=300))
    m.seed(now)
    assert m.screen(T0.timestamp() + 685)["kind"] == "countdown"


def test_watchdog_replay_starts_from_the_same_document():
    evs = valid(evening())
    base = vc.fold_now(evs[:5])
    m = Model(Settings())
    m.seed(base)
    for e in evs[5:6]:
        m.event(e)
    t = T0.timestamp() + 300
    assert _replay(m, evs[5:6], base).screen(t) == m.screen(t)
    assert _replay(m, evs[5:6]).screen(t) != m.screen(t)       # without it, the replay wouldn't know the play
