"""Segmenter and judge rules the decision cases don't pin."""
from needlestack.identifier.quality import judge
from needlestack.identifier.segment import FLOOR_DB, NOISE_MARGIN_DB, Segmenter


def run(seg, db, secs):
    out = []
    for _ in range(int(secs / 0.5)):
        out += seg.feed(db)
    return out


def test_noise_floor_follows_measured_silence():
    """2026-12-06: a second deck's open mixer channel hummed at -64.6 dB, above the fixed -70 floor."""
    seg = Segmenter()
    run(seg, -20, 30)
    assert seg.floor_db == FLOOR_DB
    run(seg, -64.6, 8)
    assert seg.floor_db == -64.6 + NOISE_MARGIN_DB


def test_events_in_order():
    seg = Segmenter()
    evs = run(seg, -20, 20) + run(seg, -60, 2) + run(seg, -20, 20) + run(seg, -60, 11)
    assert [e["type"] for e in evs] == ["play.started", "gap", "track.started", "gap", "play.ended"]
    assert evs[-1] == {"type": "play.ended", "end": 42.0, "closed_at": 52.0}
    assert seg.music_db == -20


def test_more_on_side_is_asked_while_waiting():
    more = [True]
    seg = Segmenter(more_on_side=lambda: more[0])
    run(seg, -20, 30)
    assert not [e for e in run(seg, -60, 15) if e["type"] == "play.ended"]
    more[0] = False                         # e.g. the matcher learned it's the side's last track
    assert [e["type"] for e in run(seg, -60, 0.5)] == ["play.ended"]


def test_letterless_side_scores_by_clean_share():
    q = judge("?1", [{"pos": 1, "len": 100.0}, {"pos": 2, "len": 100.0}],
              [{"pos": 1, "start_t": 0, "end_t": 100, "source": "gap"},
               {"pos": 2, "start_t": 100, "end_t": 160, "source": "gap"}], 160)
    assert (q["coverage"], q["verdict"], q["qscore"]) == (None, "partial", round(100 / 160, 3))
    assert [t["verdict"] for t in q["tracks"]] == ["ok", "cut"]
