"""Decision 67: the speed prior and hit statistics (synthetic prints, as in test_prints)."""
import pytest

from needlestack.prints import index
from test_prints import ENG, RID, clip, side_a, stored_play
from needlestack.prints.store import PrintStore


def make(tmp_path, **kw):
    return PrintStore(tmp_path / "p.sqlite3", keep=3, **kw)


def test_speed_rows_and_vote_follow_the_speeds_given():
    raws = clip(side_a(), 100.0, 12)
    rows, _, base = index.speed_rows(raws, [0.0, 0.0025])
    assert {s for _, s, _ in rows} == {0, 1}
    hits = [(1, 7, 0, 1)] * 20
    assert index.vote(hits, raws, base, speeds=[0.0, 0.0025])["speed"] == 0.0025


def test_the_prior_narrows_the_grid_and_the_whole_grid_still_finds_a_drifting_turntable(tmp_path):
    st = make(tmp_path, speed_prior_min=3)
    pid, _ = stored_play(st, "first")
    assert st.prior_speeds() is None                                 # learning
    for t0 in (30.0, 150.0, 400.0):
        assert st.query(clip(side_a(), t0, 12))["match"]["confident"]
    assert st.prior_speeds() == [0.0]
    tried = []
    real = index.speed_rows
    try:
        index.speed_rows = lambda raws, speeds=None: tried.append(list(speeds)) or real(raws, speeds)
        assert st.query(clip(side_a(), 500.0, 12))["match"]["confident"]
        assert tried == [[0.0]]                                      # one narrow pass was enough
        tried.clear()
        m = st.query(clip(side_a(speed=0.01), 300.0, 12))["match"]
    finally:
        index.speed_rows = real
    assert m["confident"] and m["play_id"] == pid and m["speed"] == pytest.approx(0.01, abs=0.0026)
    assert tried == [[0.0], list(index.SPEEDS)]                      # narrow, then the whole grid
    st.flush_stats()
    again = PrintStore(tmp_path / "p.sqlite3", speed_prior_min=3)
    assert again._speeds == st._speeds and 0.01 in again._speeds      # the window survives a restart


def test_the_prior_can_be_turned_off(tmp_path):
    st = make(tmp_path, speed_prior=False, speed_prior_min=1)
    stored_play(st, "first")
    st.query(clip(side_a(), 30.0, 12))
    assert st.prior_speeds() is None


def test_a_match_is_a_win_for_its_play_and_a_chance_for_the_sides_other_plays(tmp_path):
    st = make(tmp_path)
    a, _ = stored_play(st, "a")
    b, _ = stored_play(st, "b")
    m = st.query(clip(side_a(), 200.0, 12), exclude_play=b)["match"]   # b excluded: a must answer
    assert m["confident"] and m["play_id"] == a
    assert st.flush_stats() == 2
    rows = {r[0]: tuple(r[1:]) for r in st.c.execute("SELECT play_id, seg, chances, wins FROM segment_stats")}
    seg = int(m["t"] // 10)
    assert rows[a] == (seg, 1, 1) and rows[b] == (seg, 1, 0)
    assert st.hit_stats() == {"segments": 2, "chances": 2, "wins": 1}
    st.query(clip(side_a(), 200.0, 12), exclude_play=b)
    st.flush_stats()
    assert tuple(st.one("SELECT chances, wins FROM segment_stats WHERE play_id = ?", (a,))) == (2, 2)


def test_no_counting_without_a_confident_match_or_when_off(tmp_path):
    st = make(tmp_path, segment_s=0)
    stored_play(st, "a")
    st.query(clip(side_a(), 200.0, 12))
    st.query(clip(side_a(), 200.0, 1))                                # thin
    st.flush_stats()
    assert st.hit_stats()["segments"] == 0


def test_status_shows_the_prior_and_the_counts(tmp_path):
    from needlestack.prints import server
    from needlestack.prints.service import PrintsService
    import needlestack.contracts as vc
    cfg = vc.load_config(None)
    cfg["prints"]["data"] = str(tmp_path)
    svc = PrintsService(cfg, catalog_fetch=lambda: {"albums": []})
    det = {d["label"]: d["value"] for d in server.component(svc).status()["details"]}
    assert det["speeds tried first"].startswith("whole grid (learning: 0 of 20")
    assert det["hit statistics"] == "0 segments: 0 chances, 0 wins"


def test_a_lookup_that_mustnt_learn_answers_the_same_and_counts_nothing(tmp_path):
    """A staging identifier's lookups (learn=false) must not count twice in the speed window or the hit statistics."""
    st = make(tmp_path)
    a, _ = stored_play(st, "a")
    m = st.query(clip(side_a(), 200.0, 12), learn=False)["match"]
    assert m["confident"] and m["play_id"] == a
    assert st.flush_stats() == 0 and st.hit_stats()["segments"] == 0 and st._speeds == []
    assert st.query(clip(side_a(), 200.0, 12))["match"] == m          # the same answer when it does learn
    assert st.flush_stats() == 1
