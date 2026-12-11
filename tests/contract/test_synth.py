"""Synthetic sides are comparable to real ones (levels table in needlestack.testkit/synth.py)."""
import numpy as np
import pytest

from needlestack.testkit import synth
from needlestack.testkit.synth import Gap, LeadIn, RunOut, Side, Skid, Song, levels, rms_db

SR = synth.SR


def seg(pcm, t):
    return pcm[int(t["start_s"] * SR):int(t["end_s"] * SR)]


@pytest.fixture(scope="module")
def side():
    return synth.render(synth.album_side([Song(1, 20, -16), Song(2, 20, -20, intro_s=8)], play_seed=4))


def test_truth_covers_the_audio(side):
    pcm, truth = side
    assert [t["kind"] for t in truth] == ["leadin", "song", "gap", "song", "runout"]
    assert abs(truth[-1]["end_s"] - len(pcm) / SR) < 0.01


def test_music_level_matches_spec(side):
    pcm, truth = side
    s1, s2 = [t for t in truth if t["kind"] == "song"]
    assert abs(rms_db(seg(pcm, s1)) + 16) < 1.0
    assert abs(rms_db(seg(pcm, s2)[int(8 * SR):]) + 20) < 1.0


def test_quiet_intro_is_quiet_but_above_gaps(side):
    pcm, truth = side
    s2 = [t for t in truth if t["kind"] == "song"][1]
    intro = rms_db(seg(pcm, s2)[:int(8 * SR)])
    gap = rms_db(seg(pcm, next(t for t in truth if t["kind"] == "gap")))
    assert -42 < intro < -33 and gap < intro - 8


def test_gap_and_runout_levels(side):
    pcm, truth = side
    for kind, lo, hi in (("gap", -60, -45), ("runout", -60, -45)):
        lv = rms_db(seg(pcm, next(t for t in truth if t["kind"] == kind)))
        assert lo < lv < hi, (kind, lv)


def test_runout_clicks_once_per_revolution():
    pcm, _ = synth.render(Side([RunOut(12)], play_seed=1, clicks_per_s=0))
    env = np.abs(pcm)
    peaks = np.where(env > synth.db(-40))[0]
    starts = peaks[np.insert(np.diff(peaks) > SR // 4, 0, True)]
    assert np.allclose(np.diff(starts) / SR, synth.REV_S[33], atol=0.01)


def test_same_song_same_music_different_surface():
    a, _ = synth.render(Side([Song(3, 5)], play_seed=1))
    b, _ = synth.render(Side([Song(3, 5)], play_seed=2))
    assert not np.array_equal(a, b)
    assert np.corrcoef(a, b)[0, 1] > 0.99


def test_deterministic():
    a, ta = synth.render(synth.album_side([5, 6], play_seed=9, song_s=5))
    b, tb = synth.render(synth.album_side([5, 6], play_seed=9, song_s=5))
    assert np.array_equal(a, b) and ta == tb


def test_speed_error_scales_time():
    base, _ = synth.render(Side([Song(1, 10)]))
    fast, t = synth.render(Side([Song(1, 10)], speed=1.005))
    assert abs(len(fast) / len(base) - 1 / 1.005) < 1e-3 and abs(t[-1]["end_s"] - 10 / 1.005) < 0.01


def test_skid_removes_programme_and_is_marked():
    pcm, truth = synth.render(Side([Song(1, 20)], skids=[Skid(5, 3)]))
    assert abs(len(pcm) / SR - 17) < 0.01
    assert any(t["kind"] == "skid" and t["start_s"] == 5 for t in truth)


def test_level_series_shape():
    pcm, _ = synth.render(Side([LeadIn(2), Song(1, 4), Gap(2)]))
    lv = levels(pcm)
    assert len(lv) == 16 and lv.max() > -25 and lv[-1] < -45
