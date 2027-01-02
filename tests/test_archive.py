"""Archive (decision 48): levels, the recorder (fake writer, synthetic PCM at the real rate), the keeper."""
import json
import math
import struct

import pytest

import needlestack.contracts as vc
from needlestack.archive.keeper import Keeper, score
from needlestack.archive.levels import Meter, trim
from needlestack.archive.recorder import Recorder

RATE, CH = 44100, 2


def pcm(seconds, amp, freq=440.0):
    n = int(RATE * seconds)
    v = [int(max(-32767, min(32767, amp * 32767 * math.sin(2 * math.pi * freq * i / RATE)))) for i in range(n)]
    return struct.pack(f"<{2 * n}h", *[x for s in v for x in (s, s)])


def chunks(b, s=0.5):
    n = int(RATE * CH * 2 * s)
    return [b[i:i + n] for i in range(0, len(b), n)]


SILENCE, MUSIC = pcm(0.5, 0.0005), pcm(0.5, 0.3)


# ---------- levels ----------

def test_meter_peak_rms_floor_and_clipping():
    m = Meter(RATE, CH)
    m.feed(pcm(2, 0.001))
    m.feed(pcm(3, 0.5))
    s = m.summary()
    assert -6.5 < s["peak_db"] < -5.5 and s["clipped"] == 0 and len(m.envelope) == 5
    assert m.envelope[0] < -60 and -10 < m.envelope[-1] < -8 and s["floor_db"] == m.envelope[0]
    m2 = Meter(RATE, CH)
    m2.feed(pcm(1, 1.4))                                   # driven into clipping
    assert m2.summary()["clipped"] > 1000 and m2.summary()["peak_db"] == 0.0


def test_trim_finds_the_music_and_ignores_a_click():
    env = [-60] * 10 + [-50] + [-60] * 5 + [-20] * 30 + [-60] * 10      # a click at 10 s, music 16..46 s
    assert trim(env, -60) == {"start_s": 15.0, "end_s": 47.0}
    assert trim([-60] * 20, -60) is None


# ---------- recorder ----------

class FakeWriter:
    files = {}

    def __init__(self, path, rate, channels):
        self.path, self.buf = path, bytearray()
        FakeWriter.files[str(path)] = self

    def write(self, b):
        self.buf += b

    def close(self):
        self.path.write_bytes(b"fLaC" + bytes(16))


def run_take(tmp_path, status="labelled", replay=False, pre=4, music=6, post=2, tail=3, **kw):
    t = [1000.0]
    rec = Recorder(tmp_path, pre_s=2, post_s=1, writer=FakeWriter, clock=lambda: t[0], log=lambda *a: None,
                   validate=lambda m: vc.validate("archive", m), **kw)
    state = None

    def feed(b, st):
        for c in chunks(b):
            rec.feed(c, st)
            t[0] += 0.5
    feed(SILENCE * (2 * pre), None)
    state = {"take": 7, "state": "building", "started": t[0], "replay": replay}
    feed(MUSIC * (2 * music), state)
    feed(SILENCE * (2 * post), state)
    state = {"take": 7, "state": "closed", "status": status, "record_id": "local:1", "side": "A", "quality": 0.7}
    feed(SILENCE * (2 * tail), state)
    return rec, tmp_path


def test_a_take_has_pre_roll_post_roll_levels_and_a_valid_manifest(tmp_path):
    rec, d = run_take(tmp_path)
    man = json.loads((d / "take-7.json").read_text())
    vc.validate("archive", man)
    assert (d / "take-7.flac").exists() and not (d / "take-7.flac.part").exists()
    assert man["audio"]["seconds"] == pytest.approx(2 + 6 + 2 + 1, abs=0.6)     # pre-roll + music + quiet + post-roll
    assert man["recorded"]["start"] == pytest.approx(man["recorded"]["take_start"] - 2, abs=0.01)
    assert man["status"] == "labelled" and man["record_id"] == "local:1" and man["quality"] == 0.7
    assert man["trim"]["start_s"] == pytest.approx(1, abs=1) and man["trim"]["end_s"] == pytest.approx(9, abs=1)
    assert man["levels"]["clipped"] == 0 and rec.cur is None


def test_rejected_and_replayed_takes_leave_nothing(tmp_path):
    run_take(tmp_path / "a", status="rejected")
    run_take(tmp_path / "b", replay=True)
    assert not list((tmp_path / "a").iterdir()) and not list((tmp_path / "b").iterdir())


def test_a_closed_take_is_not_reopened_by_a_stale_state_file(tmp_path):
    rec, d = run_take(tmp_path)
    rec.feed(MUSIC, {"take": 7, "state": "building"})
    assert rec.cur is None


def test_a_new_take_closes_the_unfinished_one(tmp_path):
    rec = Recorder(tmp_path, pre_s=1, post_s=1, writer=FakeWriter, log=lambda *a: None)
    rec.feed(MUSIC, {"take": 1, "state": "building"})
    rec.feed(MUSIC, {"take": 2, "state": "building"})
    assert json.loads((tmp_path / "take-1.json").read_text())["status"] == "unknown" and rec.cur["take"] == "2"


def test_the_length_cap_closes_a_runaway_take(tmp_path):
    rec = Recorder(tmp_path, pre_s=1, post_s=1, max_s=2, writer=FakeWriter, log=lambda *a: None)
    for _ in range(6):
        rec.feed(MUSIC, {"take": 3, "state": "building"})
    assert (tmp_path / "take-3.json").exists() and rec.cur is None


# ---------- keeper ----------

def manifest(take, start, clipped=0, seconds=600.0, music=(10, 590), quality=0.5, status="labelled", rid="local:1", side="A"):
    return {"v": 1, "take": str(take), "status": status, "record_id": rid if status != "pending" else None,
            "side": side if status != "pending" else None,
            "audio": {"file": f"take-{take}.flac", "rate": RATE, "bits": 16, "channels": 2, "seconds": seconds},
            "recorded": {"start": start, "end": start + seconds, "take_start": start + 20},
            "levels": {"peak_db": -3.0, "rms_db": -20.0, "floor_db": -58.0, "clipped": clipped}, "envelope": [],
            "trim": {"start_s": music[0], "end_s": music[1]}, "quality": quality, "marks": [], "overlap": None, "kept": None}


def drop(root, m):
    (root / "incoming").mkdir(parents=True, exist_ok=True)
    (root / "masters").mkdir(exist_ok=True)              # an archive (keeper.missing)
    (root / "incoming" / m["audio"]["file"]).write_bytes(b"fLaC")
    (root / "incoming" / f"take-{m['take']}.json").write_text(json.dumps(m))


def kept(root):
    return {m["take"]: m["kept"] for _, m in Keeper(root, log=lambda *a: None).manifests()}


DAY = 86400


def test_unclipped_beats_clipped_and_a_better_later_play_takes_over(tmp_path):
    k = Keeper(tmp_path, create=True, validate=lambda m: vc.validate("archive", m), log=lambda *a: None)
    drop(tmp_path, manifest(1, 1000, clipped=500, quality=0.9))
    drop(tmp_path, manifest(2, 2000, quality=0.4))
    k.run(now=3000)
    assert kept(tmp_path) == {"1": "spare", "2": "best"}
    drop(tmp_path, manifest(3, 4000, quality=0.8))
    k.run(now=5000)
    assert kept(tmp_path) == {"1": "spare", "2": "spare", "3": "best"}
    assert (tmp_path / "masters/local_1/A/take-3.flac").exists()


def test_completeness_against_the_catalog_side_length(tmp_path):
    drop(tmp_path, manifest(1, 1000, music=(10, 400), quality=0.9))      # needle lifted early
    drop(tmp_path, manifest(2, 2000, music=(10, 590), quality=0.3))
    Keeper(tmp_path, create=True, log=lambda *a: None).run(expected=lambda r, s: 580.0, now=3000)
    assert kept(tmp_path) == {"1": "spare", "2": "best"}


def test_spares_are_pruned_after_the_grace_period_best_never(tmp_path):
    k = Keeper(tmp_path, create=True, log=lambda *a: None)
    drop(tmp_path, manifest(1, 1000, quality=0.2))
    drop(tmp_path, manifest(2, 2000, quality=0.9))
    k.run(now=2000 + 10 * DAY, grace_days=30)
    assert set(kept(tmp_path)) == {"1", "2"}
    r = k.run(now=2000 + 31 * DAY, grace_days=30)
    assert r["pruned"] == 1 and kept(tmp_path) == {"2": "best"}
    assert not (tmp_path / "masters/local_1/A/take-1.flac").exists()
    k.run(now=2000 + 400 * DAY, grace_days=30)
    assert kept(tmp_path) == {"2": "best"}


def test_pending_takes_wait_then_follow_their_attribution(tmp_path):
    k = Keeper(tmp_path, create=True, log=lambda *a: None)
    drop(tmp_path, manifest(5, 1000, status="pending"))
    r = k.run(now=1000 + 400 * DAY)
    assert r["waiting"] == 1 and (tmp_path / "incoming/take-5.flac").exists()     # never pruned while unknown
    k.run(index={"5": {"status": "labelled", "record_id": "rg:c0d18068-071d-3d83-a48b-f56813265684", "side": "B"}},
          overlap=lambda rid: True)
    m = json.loads((tmp_path / "masters/rg_c0d18068-071d-3d83-a48b-f56813265684/B/take-5.json").read_text())
    assert m["kept"] == "best" and m["overlap"] is True and m["side"] == "B"
    assert not (tmp_path / "incoming/take-5.json").exists()


def test_score_orders_by_the_documented_priorities():
    a, b = manifest(1, 1, clipped=0, quality=0.1), manifest(2, 2, clipped=99, quality=0.99)
    assert score(a, 580) > score(b, 580)


# ---------- catalog changes after recording ----------

def test_a_relabelled_take_moves_and_a_withdrawn_one_goes_back_to_incoming(tmp_path):
    k = Keeper(tmp_path, create=True, log=lambda *a: None)
    drop(tmp_path, manifest(1, 1000, rid="local:1", side="A"))
    k.run(now=2000)
    k.run(index={"1": {"status": "labelled", "record_id": "rg:c0d18068-071d-3d83-a48b-f56813265684", "side": "B"}}, now=3000)
    assert (tmp_path / "masters/rg_c0d18068-071d-3d83-a48b-f56813265684/B/take-1.flac").exists()
    assert not (tmp_path / "masters/local_1/A/take-1.flac").exists()
    k.run(index={"1": {"status": "pending", "record_id": None, "side": None}}, now=4000)
    m = json.loads((tmp_path / "incoming/take-1.json").read_text())
    assert m["kept"] is None and (tmp_path / "incoming/take-1.flac").exists()
    k.run(now=4000 + 400 * DAY)
    assert (tmp_path / "incoming/take-1.flac").exists()                  # never pruned while unattributed


def test_side_lengths_from_the_catalog_only_when_every_track_has_one():
    from needlestack.archive.keeper import side_lengths, side_of
    assert [side_of(x) for x in ("A1", "B", "ONE 2", "7", "2-3")] == ["A", "B", "ONE", None, None]
    cat = {"albums": [{"id": "local:1", "tracks": [{"n": "A1", "len": 200}, {"n": "A2", "len": 180.5},
                                                   {"n": "B1", "len": 300}, {"n": "B2", "len": None}]}]}
    assert side_lengths(cat) == {("local:1", "A"): 380.5}


def test_keeper_command_line_reads_the_index_and_catalog(tmp_path):
    from needlestack.archive import keeper
    drop(tmp_path, manifest(9, 1000, status="pending"))
    (tmp_path / "index.json").write_text(json.dumps(
        {"v": 1, "generated": 2000, "takes": {"9": {"status": "labelled", "record_id": "local:4", "side": "A"}}}))
    (tmp_path / "catalog.json").write_text(json.dumps({"albums": [{"id": "local:4", "tracks": [{"n": "A1", "len": 580}]}]}))
    keeper.main(["--root", str(tmp_path), "--index", str(tmp_path / "index.json"), "--catalog", str(tmp_path / "catalog.json")])
    assert json.loads((tmp_path / "masters/local_4/A/take-9.json").read_text())["kept"] == "best"


def test_numpy_and_plain_python_meters_agree(monkeypatch):
    import needlestack.archive.levels as lv
    if lv.np is None:
        pytest.skip("numpy not installed")
    b = pcm(1.5, 0.2) + pcm(1, 1.3)
    m1 = lv.Meter(RATE, CH); m1.feed(b)
    monkeypatch.setattr(lv, "np", None)
    m2 = lv.Meter(RATE, CH); m2.feed(b)
    assert m1.summary() == m2.summary() and m1.envelope == m2.envelope


def test_a_quick_flip_keeps_the_closed_takes_status_and_gives_the_next_its_pre_roll(tmp_path):
    t = [0.0]
    rec = Recorder(tmp_path, pre_s=2, post_s=5, writer=FakeWriter, clock=lambda: t[0], log=lambda *a: None)

    def feed(b, st):
        for ch in chunks(b):
            rec.feed(ch, st)
            t[0] += 0.5
    feed(MUSIC * 8, {"take": 1, "state": "building"})
    feed(SILENCE * 2, {"take": 1, "state": "closed", "status": "rejected"})
    feed(MUSIC * 8, {"take": 2, "state": "building"})                     # next side 1 s later: inside post-roll
    assert not (tmp_path / "take-1.json").exists()                       # rejected, not "unknown" and kept
    assert rec.cur["take"] == "2" and rec.cur["bytes"] >= RATE * CH * 2 * 2 + RATE * CH * 2 * 4 - 1   # 2 s pre + 4 s


def test_rejected_takes_are_deleted_once_the_index_says_so(tmp_path):
    k = Keeper(tmp_path, create=True, log=lambda *a: None)
    drop(tmp_path, manifest(17, 1000, status="unknown", seconds=16))
    r = k.run(index={"17": {"status": "rejected"}}, now=2000)
    names = sorted(f.name for f in (tmp_path / "incoming").iterdir())
    assert r["rejected"] == 1 and names == [".deleted.take-17.flac", ".deleted.take-17.json"]   # decision 98: the trash


def test_a_spare_holding_songs_the_best_take_lacks_is_kept_as_fill(tmp_path):
    k = Keeper(tmp_path, create=True, validate=lambda m: vc.validate("archive", m), log=lambda *a: None)
    starts = {"1": None, "2": 1, "3": 0, "4": None}                # take -> first song heard (None: can't tell)
    first = lambda rid, side, m: starts[m["take"]]
    drop(tmp_path, manifest(1, 1000, quality=0.2))                  # poor, start unknown
    drop(tmp_path, manifest(2, 2000, quality=0.9))                  # needle went down on song 2: best anyway
    drop(tmp_path, manifest(3, 3000, quality=0.5))                  # whole side again
    drop(tmp_path, manifest(4, 3500, quality=0.4))
    r = k.run(now=4000 + 31 * DAY, grace_days=30, first=first)
    assert kept(tmp_path) == {"2": "best", "3": "fill"}             # one fill is enough: 1 and 4 go
    assert r["fill"] == 1 and r["pruned"] == 2
    drop(tmp_path, manifest(5, 5000, quality=0.95))                 # a complete better play
    starts["5"] = 0
    k.run(now=5000 + 31 * DAY, grace_days=30, first=first)
    assert kept(tmp_path) == {"5": "best"}


def test_first_song_comes_from_the_split_prediction():
    from needlestack.archive.keeper import first_song
    cat = {"albums": [{"id": "rg:prince", "tracks": [{"n": "A1", "title": "I Wanna Be Your Lover", "len": 350.0},
                                                    {"n": "A2", "title": "Why You Wanna Treat Me So Bad?", "len": 229.4},
                                                    {"n": "B1", "title": "With You", "len": 240.0}]}]}
    first = first_song(cat)
    late = manifest(319, 1000, music=(0, 250), rid="rg:prince")         # trim swallowed the pre-roll: no fit
    late["marks"] = [{"t": -1.4, "title": "Why You Wanna Treat Me So Bad?"}, {"t": 120, "title": "With You"}]
    assert first("rg:prince", "A", late) == 1                         # the mark at the take start says so
    early = manifest(318, 1000, music=(18, 365), rid="rg:prince")      # needle lifted after song 1
    early["marks"] = [{"t": 3.7, "title": "I Wanna Be Your Lover"}]
    assert first("rg:prince", "A", early) == 0
    assert first("rg:prince", "A", manifest(319, 1000, music=(20, 600), rid="rg:prince")) == 0
    assert first("rg:prince", "B", late) is None                    # one song on the side
    assert first("rg:none", "A", late) is None
    assert first("rg:prince", "A", manifest(320, 1000, music=(20, 100), rid="rg:prince")) is None   # doesn't fit


# ---------- overlong takes (a continuous set, a skip that ran on) ----------

def test_a_take_too_long_for_its_side_is_not_filed(tmp_path):
    k = Keeper(tmp_path, create=True, validate=lambda m: vc.validate("archive", m), log=lambda *a: None)
    drop(tmp_path, manifest(1, 1000, seconds=2200, music=(5, 2130)))       # 35 min under a 4 min side
    r = k.run(now=2000, limit=lambda rid, side: 1.25 * 240 + 90)
    m = json.loads((tmp_path / "incoming/take-1.json").read_text())
    assert r["overlong"] == 1 and m["overlong"]["music_s"] == 2125 and m["overlong"]["limit_s"] == 390
    assert not list((tmp_path / "masters").glob("*/*/take-1.json"))
    k.run(now=2000 + 400 * DAY, limit=lambda rid, side: 390)
    assert (tmp_path / "incoming/take-1.flac").exists()                    # never pruned


def test_a_filed_take_found_overlong_goes_back_and_a_fitting_one_is_filed(tmp_path):
    k = Keeper(tmp_path, create=True, log=lambda *a: None)
    drop(tmp_path, manifest(1, 1000, seconds=2200, music=(5, 2130)))
    drop(tmp_path, manifest(2, 3000))
    k.run(now=4000)                                                         # no limit yet: both filed
    assert kept(tmp_path) == {"1": "best", "2": "spare"} or kept(tmp_path) == {"1": "spare", "2": "best"}
    k.run(now=5000, limit=lambda rid, side: 900)
    assert kept(tmp_path) == {"1": None, "2": "best"} and (tmp_path / "incoming/take-1.flac").exists()
    k.run(now=6000, limit=lambda rid, side: 2400)                           # the catalog learned a longer side
    m = json.loads((tmp_path / "masters/local_1/A/take-1.json").read_text())
    assert m["overlong"] is None


def test_a_pinned_take_is_filed_however_long(tmp_path):
    k = Keeper(tmp_path, create=True, log=lambda *a: None)
    drop(tmp_path, manifest(1, 1000, seconds=2200, music=(5, 2130)))
    k.run(now=2000)
    (tmp_path / "masters/local_1/A/pin.json").write_text(json.dumps({"take": "1", "at": 2500}))
    k.run(now=3000, limit=lambda rid, side: 600)
    assert kept(tmp_path) == {"1": "best"}


def test_side_limits_use_the_catalog_length_else_the_format():
    from needlestack.archive.keeper import side_limits
    cat = {"albums": [{"id": "a", "kind": "LP", "tracks": [{"n": "A1", "len": 200}, {"n": "A2", "len": 200}]},
                      {"id": "b", "kind": '7"', "tracks": [{"n": "A", "len": None}]},
                      {"id": "c", "kind": "LP", "tracks": [{"n": "A1", "len": None}]}]}
    lim = side_limits(cat)
    assert (lim("a", "A"), lim("b", "A"), lim("c", "A"), lim("zz", "A")) == (590.0, 600.0, 1920.0, 1920.0)


# ---------- the archive must really be there ----------

def test_the_keeper_refuses_a_root_with_no_masters_and_makes_nothing(tmp_path):
    from needlestack.archive import keeper as K
    mnt = tmp_path / "mnt"
    mnt.mkdir()                                              # a bare mountpoint: the share isn't mounted
    with pytest.raises(K.ArchiveMissing):
        Keeper(mnt, log=lambda *a: None)
    with pytest.raises(K.ArchiveMissing):
        K.keep(mnt, log=lambda *a: None)
    with pytest.raises(K.ArchiveMissing):
        K.keep(tmp_path / "gone", log=lambda *a: None)
    assert list(mnt.iterdir()) == []                         # no masters/, incoming/ or lock file left on it
    with pytest.raises(K.ArchiveMissing):
        K.init(tmp_path / "gone")                            # init makes an archive in a folder, not the folder
    assert K.init(mnt) is True and K.missing(mnt) is None and K.init(mnt) is False
    assert K.keep(mnt, log=lambda *a: None)["best"] == 0


def test_keeper_cli_init(tmp_path, capsys):
    from needlestack.archive import keeper as K
    K.main(["--root", str(tmp_path), "--init"])
    assert (tmp_path / "masters").is_dir() and (tmp_path / "incoming").is_dir() and "new archive" in capsys.readouterr().out
