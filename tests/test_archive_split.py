"""Decision 52: a side's best take split into songs - predicted from catalog lengths and Shazam marks, snapped to the
gaps in the audio. Synthetic sides (testkit.synth) with ground truth, never recordings."""
import shutil

import pytest

np = pytest.importorskip("numpy")

from needlestack.archive import split  # noqa: E402
from needlestack.testkit.synth import SR, Gap, LeadIn, RunOut, Side, Song, render  # noqa: E402

# Dolly Parton, A Holly Dolly Christmas, side A (owned) - song lengths are synthetic
TITLES = ["Holly Jolly Christmas", "Christmas Is", "Cuddle Up, Cozy Down Christmas"]
PRE_S = 20.0                                 # the recorder's pre-roll before the identifier's take start


def side(segs, speed=1.0, play_seed=3):
    pcm, truth = render(Side(segs, play_seed=play_seed, speed=speed))
    return split.frames_db(pcm, SR), truth


def songs_of(truth):
    return [t for t in truth if t["kind"] == "song"]


def manifest(truth, marks=(), take_start=PRE_S, trim=None):
    s = songs_of(truth)
    trim = trim or (max(0.0, int(s[0]["start_s"]) - 1.0), min(truth[-1]["end_s"], int(s[-1]["end_s"]) + 2.0))
    return {"take": "202", "side": "A", "trim": {"start_s": trim[0], "end_s": trim[1]},
            "recorded": {"start": 1000.0, "end": 2000.0, "take_start": 1000.0 + take_start},
            "marks": [{"t": t - take_start, "title": title, "artist": "Dolly Parton", "source": "shazam_offset"}
                      for t, title in marks]}


def tracks(lens, first=1):
    return [{"n": f"A{first + i}", "title": TITLES[first - 1 + i], "len": ln} for i, ln in enumerate(lens)]


def in_gap(t, truth, slack=0.3):
    return any(g["kind"] == "gap" and g["start_s"] - slack <= t <= g["end_s"] + slack for g in truth)


def full_side(gap2=2.0, speed=1.0, intro=(0.0, -38.0)):
    return [Gap(PRE_S - 4), LeadIn(4.0), Song(1, 60, title=TITLES[0]), Gap(2.5),
            Song(2, 45, intro_s=intro[0], intro_db=intro[1], title=TITLES[1]), Gap(gap2) if gap2 else Gap(0.0),
            Song(3, 50, title=TITLES[2]), RunOut(20)]


def test_cuts_land_in_the_gaps_and_cover_the_whole_side():
    loud, truth = side(full_side(), speed=1.025)             # deck ~2.5 % fast: lengths stretch to the side
    m = manifest(truth)
    r = split.cuts(m, tracks([60, 45, 50]), loud)
    assert [s["n"] for s in r["songs"]] == ["A1", "A2", "A3"] and split.RATIO[0] < r["ratio"] < split.RATIO[1]
    assert [s["cut"] for s in r["songs"]] == ["trim", "gap", "gap"]
    for s in r["songs"][1:]:
        assert in_gap(s["start_s"], truth)
    for a, b in zip(r["songs"], r["songs"][1:]):
        assert a["end_s"] == b["start_s"]                    # contiguous: nothing lost, nothing doubled
    for s in r["songs"]:                                     # on the 10 ms grid = whole samples at 44.1 kHz
        assert s["start_s"] == round(s["start_s"], 2) and (s["start_s"] * 44100) % 1 < 1e-6 or \
            abs((s["start_s"] * 44100) % 1 - 1) < 1e-6
    assert r["songs"][0]["start_s"] <= songs_of(truth)[0]["start_s"]
    assert r["songs"][-1]["end_s"] >= songs_of(truth)[-1]["end_s"]


def test_songs_that_run_together_are_cut_at_the_estimate():
    loud, truth = side(full_side(gap2=0))
    r = split.cuts(manifest(truth), tracks([60, 45, 50]), loud)
    third = r["songs"][2]
    assert third["cut"] == "estimated" and third["from"] == "length"
    assert abs(third["start_s"] - songs_of(truth)[2]["start_s"]) < 3.0
    assert r["songs"][1]["cut"] == "gap"


def test_a_quiet_intro_is_not_mistaken_for_a_gap():
    loud, truth = side(full_side(intro=(8.0, -36.0)))
    r = split.cuts(manifest(truth), tracks([60, 53, 50]), loud)      # published length includes the intro
    assert in_gap(r["songs"][1]["start_s"], truth) and in_gap(r["songs"][2]["start_s"], truth)


def test_a_shazam_mark_pins_a_boundary_when_a_published_length_is_off():
    loud, truth = side(full_side())
    s2 = songs_of(truth)[1]["start_s"]
    wrong = tracks([80, 45, 50])                                    # A1 listed 20 s too long
    by_len = split.cuts(manifest(truth), wrong, loud)
    assert not in_gap(by_len["songs"][1]["start_s"], truth, slack=0) or by_len["songs"][1]["cut"] == "estimated"
    pinned = split.cuts(manifest(truth, marks=[(s2 - 1.5, TITLES[1])]), wrong, loud)
    assert pinned["songs"][1]["from"] == "pin" and in_gap(pinned["songs"][1]["start_s"], truth)


def test_needle_down_mid_side_splits_the_songs_that_were_played():
    # the pre-roll holds the tail of the previous play, then silence; the take starts at A2
    loud, truth = side([Song(9, 12), Gap(PRE_S - 12), Song(2, 45, title=TITLES[1]), Gap(2.0),
                        Song(3, 50, title=TITLES[2]), RunOut(20)])
    m = manifest(truth, marks=[(PRE_S - 1.0, TITLES[1])], trim=(0.0, songs_of(truth)[-1]["end_s"] + 2))
    r = split.cuts(m, tracks([60, 45, 50]), loud)
    assert r["first"] == 1 and [s["n"] for s in r["songs"]] == ["A2", "A3"]
    assert PRE_S - 1.5 < r["songs"][0]["start_s"] <= PRE_S        # the previous play's tail is not in A2
    assert in_gap(r["songs"][1]["start_s"], truth)


def test_a_quiet_outro_under_the_trim_is_kept():
    loud, truth = side(full_side())
    end = songs_of(truth)[-1]["end_s"]
    r = split.cuts(manifest(truth, trim=(15.0, end - 6)), tracks([60, 45, 50]), loud)
    assert r["songs"][-1]["end_s"] >= end


@pytest.mark.parametrize("lens,why", [([60, 45, 150], "don't fit"), ([60, None, 50], "no published length"),
                                      ([60], "one song")])
def test_sides_that_cannot_be_placed_say_why(lens, why):
    loud, truth = side(full_side())
    r = split.cuts(manifest(truth), tracks(lens), loud)
    assert why in r["why"] and "songs" not in r


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_split_side_says_why_without_music_and_needs_the_audio_otherwise(tmp_path):
    import subprocess
    m = manifest(side(full_side())[1])
    assert split.split_side(tmp_path / "missing.flac", {**m, "trim": None}, tracks([60]))["why"] == "no music found in the take"
    with pytest.raises(subprocess.CalledProcessError):           # a one-song side is decoded too: it gets its span
        split.split_side(tmp_path / "missing.flac", m, tracks([60]))


def test_cache_key_changes_with_what_the_cuts_depend_on():
    m = manifest(side(full_side())[1])
    k = split.cache_key(m, tracks([60, 45, 50]))
    assert k == split.cache_key(dict(m), tracks([60, 45, 50]))
    assert k != split.cache_key(m, tracks([60, 45, 51]))
    assert k != split.cache_key({**m, "marks": [{"t": 1.0, "title": "x"}]}, tracks([60, 45, 50]))


def test_titles_match_marks_despite_remaster_suffixes():
    assert split.norm("Ready to Die (2005 Remaster)") == split.norm("Ready to Die") == "readytodie"


def test_needle_lifted_early_splits_the_songs_that_were_played():
    loud, truth = side([Gap(PRE_S - 4), LeadIn(4.0), Song(1, 60, title=TITLES[0]), Gap(2.5),
                        Song(2, 45, title=TITLES[1]), RunOut(20)])         # lifted in the gap before A3
    r = split.cuts(manifest(truth), tracks([60, 45, 50]), loud)
    assert r["first"] == 0 and r["last"] == 2 and [s["n"] for s in r["songs"]] == ["A1", "A2"]
    assert in_gap(r["songs"][1]["start_s"], truth)
    loud, truth = side([Gap(PRE_S - 4), LeadIn(4.0), Song(1, 60, title=TITLES[0]), RunOut(20)])
    one = split.cuts(manifest(truth), tracks([60, 45, 50]), loud)
    assert [s["n"] for s in one["songs"]] == ["A1"]                       # one song heard: still a song file


def test_a_song_cut_short_by_the_lift_is_not_passed_off_as_whole():
    loud, truth = side([Gap(PRE_S - 4), LeadIn(4.0), Song(1, 60, title=TITLES[0]), Gap(2.5),
                        Song(2, 25, title=TITLES[1]), RunOut(20)])         # lifted 20 s into A2
    r = split.cuts(manifest(truth), tracks([60, 45, 50]), loud)
    assert "songs" not in r and "don't fit" in r["why"]


# ---------- needle drop and run-out (the side's own ends) ----------

H = split.HOP_S


def frames(*parts):
    """[(seconds, dB vs music)] -> smoothed-style loudness frames, music level 0 dB."""
    return np.concatenate([np.full(int(round(s / H)), db, float) for s, db in parts])


def test_the_needle_drop_and_lead_in_groove_are_trimmed():
    s = frames((0.2, -2), (10.0, -25), (120.0, 0), (15.0, -40))      # thump, groove, music, run-out
    a, b = split.needle(s, 0.0, 0.0, len(s) * H)
    assert 10.2 - split.KEEP_S - 0.06 <= a <= 10.2 and a > 9.5
    assert 130.2 <= b <= 130.2 + split.KEEP_S + 0.06


def test_a_song_that_opens_loudly_is_never_cut():
    s = frames((5.0, -1), (2.0, -30), (100.0, 0))
    assert split.needle(s, 0.0, 3.0, len(s) * H)[0] == 3.0


def test_a_quiet_intro_above_groove_level_is_kept():
    s = frames((0.2, -2), (2.0, -25), (8.0, -17), (100.0, 0))       # groove, then an intro 17 dB under
    a, _ = split.needle(s, 0.0, 0.0, len(s) * H)
    assert 1.5 < a <= 2.2                                            # after the groove, before the intro


def test_a_quiet_coda_after_a_pause_is_kept():
    s = frames((100.0, 0), (2.0, -40), (10.0, -18), (10.0, -40))
    assert split.needle(s, 0.0, 0.0, len(s) * H)[1] == round(len(s) * H, 2)


def test_a_one_song_side_still_gets_its_trimmed_span():
    loud, truth = side(full_side())
    r = split.cuts(manifest(truth), tracks([60]), loud)
    assert r["why"] == "one song" and r["span"][0] < songs_of(truth)[0]["start_s"] + 0.1


def test_a_quiet_uneven_intro_is_not_cut_at_its_dips():
    s = frames((0.3, -2), (1.0, -33), (1.0, -14), (1.0, -23), (0.5, -8), (1.0, -22), (2.0, -17), (100.0, 0))
    a, _ = split.needle(s, 0.0, 0.0, len(s) * H)
    assert 0.9 < a <= 1.3                                            # after the groove, before the intro's first peak
