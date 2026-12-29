"""Decision 82: one side the identifier took for several plays, joined back into one (prints store + keeper)."""
import json
import shutil
import subprocess

import numpy as np
import pytest

import needlestack.contracts as vc
from needlestack.archive.keeper import Keeper, spliced
from needlestack.prints.service import PrintsService
from needlestack.prints.store import PrintStore, Refused
from test_archive import manifest
from test_prints import ENG, LENS, REC, RID, TITLES, cfg, clip, events, side_a

SPLIT = sum(LENS[:3])          # the side went quiet after song 3: the identifier ended the play there


def two_plays(st, gap=6.0, t0=1_800_000_000.0):
    """Side A as two plays: songs 1-3, then (gap seconds after the first ended) songs 4-6, the second unnamed."""
    whole = side_a()
    a = st.open_play("a", t0, ENG)["play_id"]
    st.add_prints(a, 0, clip(whole, 0, SPLIT))
    st.close_play(a, SPLIT, [{"start_t": 0.0, "source": "gap", "title": TITLES[0]},
                            {"start_t": LENS[0], "source": "gap", "title": TITLES[1]}], REC, "A", "local")
    b = st.open_play("b", t0 + SPLIT + gap, ENG)["play_id"]
    st.add_prints(b, 0, clip(whole, SPLIT + gap, 1e9))          # the record played on through the quiet
    st.close_play(b, sum(LENS[3:]) - gap, [{"start_t": 0.0, "source": "gap"},
                                           {"start_t": LENS[3] - gap, "source": "recognizer", "title": TITLES[4]}], None)
    return a, b


def test_a_later_play_becomes_part_of_the_earlier_one(tmp_path):
    st = PrintStore(tmp_path / "p.sqlite3", keep=3)
    a, b = two_plays(st)
    out = st.join(a, [b])
    assert out["play_id"] == a and out["joined"] == [b] and out["was"] == {"record_id": RID, "side": "A"}
    assert out["duration_s"] == pytest.approx(sum(LENS), abs=0.2)
    idx = st.archive_index()
    assert not vc.errors("archive_index", idx)
    assert idx["takes"][str(b)] == {"status": "joined", "record_id": None, "side": None, "quality": None, "into": str(a)}
    assert [p["play_id"] for p in st.list_plays()["plays"]] == [a]          # b isn't a play of its own any more
    r = st.label_play(a, REC, "A")
    assert r["status"] in ("labelled", "provisional") and r["side"] == "A"
    starts = {t["pos"]: t["start_t"] for t in r["tracks"]}
    assert starts[5] == pytest.approx(SPLIT + LENS[3], abs=0.5)            # b's song moved onto a's clock
    m = st.query(clip(side_a(), SPLIT + LENS[3] + 20, 12))["match"]        # b's prints answer as a's, shifted
    assert m and m["play_id"] == a and m["t"] == pytest.approx(SPLIT + LENS[3] + 32, abs=3)
    assert any(ev["type"] == "play.rejected" and ev["data"]["play_id"] == b for ev in events(st))


def test_only_plays_that_follow_each_other_join(tmp_path):
    st = PrintStore(tmp_path / "p.sqlite3", keep=3)
    a, b = two_plays(st, gap=200.0)
    with pytest.raises(Refused) as e:
        st.join(a, [b])
    assert e.value.code == 409 and "not one side" in str(e.value)
    with pytest.raises(Refused) as e:
        st.join(b, [a])
    assert e.value.code == 409 and "didn't start after" in str(e.value)
    with pytest.raises(Refused) as e:
        st.join(a, [99999])
    assert e.value.code == 404
    building = st.open_play("c", 1_800_100_000.0, ENG)["play_id"]
    with pytest.raises(Refused) as e:
        st.join(a, [building])
    assert e.value.code == 409


def test_joining_again_is_a_retry_and_a_joined_play_can_t_join_elsewhere(tmp_path):
    st = PrintStore(tmp_path / "p.sqlite3", keep=3)
    a, b = two_plays(st)
    st.join(a, [b])
    assert st.join(a, [b])["again"] is True
    with pytest.raises(Refused) as e:
        st.join(b, [a])
    assert e.value.code == 409 and "already part of" in str(e.value)


def test_join_plays_files_the_joined_play(tmp_path):
    svc = PrintsService(cfg(tmp_path), catalog_fetch=lambda: {"albums": [REC]})
    a, b = two_plays(svc.store)
    code, out = svc.joinPlays(a, {"plays": [b], "record_id": RID, "side": "A"})
    assert code == 200 and not vc.errors("api#/$defs/play_joined", out)
    assert out["joined"] == [b] and out["record_id"] == RID and out["side"] == "A"
    assert out["status"] in ("labelled", "provisional")
    code, again = svc.joinPlays(a, {"plays": [b], "record_id": RID, "side": "A"})       # the form sent twice
    assert code == 200 and again["joined"] == [b] and again["record_id"] == RID and again["side"] == "A"
    c = svc.store.open_play("c", 1_900_000_000.0, ENG)["play_id"]
    svc.store.close_play(c, 300.0, [], None)
    code, out = svc.joinPlays(c, {"plays": [b]})                                        # b is part of a: not c's
    assert code == 409 and "already part of" in out["error"]


def test_join_plays_without_a_record_keeps_the_one_it_had(tmp_path):
    svc = PrintsService(cfg(tmp_path), catalog_fetch=lambda: {"albums": [REC]})
    a, b = two_plays(svc.store)
    code, out = svc.joinPlays(a, {"plays": [b]})
    assert code == 200 and out["record_id"] == RID and out["side"] == "A"


# ---------- the keeper ----------
RATE = 44100


def put(root, m, audio=b"fLaC"):
    (root / "incoming").mkdir(parents=True, exist_ok=True)
    (root / "incoming" / m["audio"]["file"]).write_bytes(audio)
    (root / "incoming" / f"take-{m['take']}.json").write_text(json.dumps(m))


def two_takes():
    a = manifest(10, 1000.0, seconds=300.0, music=(19, 290), status="pending")
    a["marks"] = [{"t": 0.0, "title": "Intro", "artist": "X", "source": "shazam_offset"}]
    a["envelope"] = [-20.0] * 300
    b = manifest(11, 1280.0, seconds=200.0, music=(20, 190), status="pending")
    b["marks"] = [{"t": 5.0, "title": "Gone Daddy Gone", "artist": "X", "source": "shazam_offset"}]
    b["envelope"] = [-30.0] * 200
    return a, b


def test_a_joined_take_is_spliced_onto_the_one_before(tmp_path):
    a, b = two_takes()
    put(tmp_path, a)
    put(tmp_path, b)
    calls = []

    def splice(af, bf, out, rate, b_from, gap):
        calls.append((af.name, bf.name, rate, b_from, gap))
        out.write_bytes(b"fLaC spliced")

    k = Keeper(tmp_path, validate=lambda m: vc.validate("archive", m), log=lambda *a: None, splice=splice)
    import needlestack.archive.keeper as kp
    kp_samples = kp.samples
    kp.samples = lambda p: 0                                   # fake FLACs: fall back to the manifests' seconds
    try:
        rep = k.run({"10": {"status": "pending"}, "11": {"status": "joined", "into": "10"}})
    finally:
        kp.samples = kp_samples
    assert rep["spliced"] == 1
    assert calls == [("take-10.flac", "take-11.flac", RATE, 20 * RATE, 0)]       # b's first 20 s overlap a's tail
    inc = tmp_path / "incoming"
    assert sorted(f.name for f in inc.iterdir()) == ["take-10.j1.flac", "take-10.json"]
    m = json.loads((inc / "take-10.json").read_text())
    assert m["joined"] == ["11"] and m["audio"]["file"] == "take-10.j1.flac" and m["audio"]["seconds"] == 480.0
    assert m["recorded"] == {"start": 1000.0, "end": 1480.0, "take_start": 1020.0}
    assert [(x["t"], x["title"]) for x in m["marks"]] == [(0.0, "Intro"), (285.0, "Gone Daddy Gone")]
    assert m["trim"] == {"start_s": 19, "end_s": 470.0} and len(m["envelope"]) == 480
    assert k.run({"10": {"status": "pending"}, "11": {"status": "joined", "into": "10"}})["spliced"] == 0


def test_a_run_cut_short_after_the_splice_only_cleans_up(tmp_path):
    a, b = two_takes()
    a["joined"] = ["11"]
    put(tmp_path, a)
    put(tmp_path, b)
    k = Keeper(tmp_path, log=lambda *a: None, splice=lambda *a: pytest.fail("spliced twice"))
    k.join_takes({"11": {"status": "joined", "into": "10"}})
    assert sorted(f.name for f in (tmp_path / "incoming").iterdir()) == ["take-10.flac", "take-10.json"]


def test_a_take_joined_into_a_missing_one_stays(tmp_path):
    _, b = two_takes()
    put(tmp_path, b)
    k = Keeper(tmp_path, log=lambda *a: None, splice=lambda *a: pytest.fail("nothing to splice onto"))
    assert k.join_takes({"11": {"status": "joined", "into": "10"}}) == 0
    assert (tmp_path / "incoming" / "take-11.json").exists()


def test_a_gap_the_recorder_missed_is_silence():
    a, b = two_takes()
    b["recorded"] = {"start": 1310.0, "end": 1510.0, "take_start": 1330.0}       # 10 s after a ended
    m, b_from, gap = spliced(a, b, 300 * RATE, 200 * RATE, RATE)
    assert (b_from, gap) == (0, 10 * RATE) and m["audio"]["seconds"] == 510.0 and len(m["envelope"]) == 510
    assert m["marks"][-1]["t"] == 315.0


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_the_splice_is_sample_exact(tmp_path):
    from needlestack.archive.keeper import ffmpeg_splice
    t = np.arange(RATE * 9) / RATE
    pcm = np.repeat((np.sin(2 * np.pi * 330 * t) * 9000).astype("<i2"), 2)
    def flac(name, lo, hi):
        f = tmp_path / name
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "s16le", "-ar", str(RATE), "-ac", "2", "-i", "-",
                        "-c:a", "flac", str(f)], input=pcm[lo * 2:hi * 2].tobytes(), check=True)
        return f
    a, b = flac("a.flac", 0, RATE * 5), flac("b.flac", RATE * 4, RATE * 9)      # b starts 1 s before a ends
    out = tmp_path / "out.flac"
    ffmpeg_splice(a, b, out, RATE, RATE, 0)
    back = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(out), "-f", "s16le", "-"], capture_output=True,
                          check=True).stdout
    assert back == pcm.tobytes()


def test_pending_plays_that_fit_one_side_are_joined_and_filed_by_themselves(tmp_path):
    svc = PrintsService(cfg(tmp_path), catalog_fetch=lambda: {"albums": [REC]})
    st = svc.store
    whole = side_a()
    a = st.open_play("a", 1_800_000_000.0, ENG)["play_id"]
    st.add_prints(a, 0, clip(whole, 0, SPLIT))
    st.close_play(a, SPLIT, [{"start_t": 0.0, "source": "recognizer", "title": TITLES[1]},
                            {"start_t": LENS[1], "source": "recognizer", "title": TITLES[2]}], None)     # pending
    b = st.open_play("b", 1_800_000_000.0 + SPLIT + 6, ENG)["play_id"]
    st.add_prints(b, 0, clip(whole, SPLIT + 6, 1e9))
    st.close_play(b, sum(LENS[3:]) - 6, [{"start_t": 10.0, "source": "recognizer", "title": TITLES[4]}], None)
    assert svc.join_runs() == [(a, [b], RID, svc.store.list_plays()["plays"][0]["status"])]
    idx = st.archive_index()["takes"]
    assert idx[str(b)]["status"] == "joined" and idx[str(a)]["record_id"] == RID and idx[str(a)]["side"] == "A"
    assert svc.join_runs() == []


def test_a_play_set_aside_by_hand_is_never_joined_by_itself(tmp_path):
    svc = PrintsService(cfg(tmp_path), catalog_fetch=lambda: {"albums": [REC]})
    a, b = two_plays(svc.store)
    svc.store.reject(a, "not this")
    assert svc.join_runs() == []


def split_take(take, seconds, joined=("11",), record=RID, side="A"):
    m = manifest(take, 1000.0, seconds=seconds, music=(0, seconds), status="labelled")
    m.update(record_id=record, side=side, joined=list(joined))
    return m


def test_a_split_side_that_came_out_short_is_deleted(tmp_path):
    put(tmp_path, split_take(10, 1122.0))                     # 18.7 min of a 22.5 min side: a piece never arrived
    put(tmp_path, split_take(20, 1340.0))                     # 30 s short or less: whole enough
    put(tmp_path, split_take(30, 600.0, joined=()))           # one play, not a split: not this rule's business
    k = Keeper(tmp_path, log=lambda *a: None)
    gone = k.drop_short_splits({}, lambda r, s: 1350.0, now=10_000.0)
    assert [t for t, _ in gone] == ["10"]
    assert sorted(f.name for f in (tmp_path / "incoming").iterdir()) == [
        "take-20.flac", "take-20.json", "take-30.flac", "take-30.json"]


def test_a_short_split_waits_for_its_pieces_and_a_pin_keeps_it(tmp_path):
    put(tmp_path, split_take(10, 600.0))
    _, b = two_takes()
    put(tmp_path, b)
    k = Keeper(tmp_path, log=lambda *a: None)
    idx = {"11": {"status": "joined", "into": "10"}}
    assert k.drop_short_splits(idx, lambda r, s: 1350.0, now=10_000.0) == []        # 11 still to splice onto it
    d = tmp_path / "masters" / "x"
    d.mkdir(parents=True)
    m = split_take(40, 600.0)
    (d / "take-40.flac").write_bytes(b"fLaC")
    (d / "take-40.json").write_text(json.dumps(m))
    (d / "pin.json").write_text(json.dumps({"take": "40"}))
    assert k.drop_short_splits({}, lambda r, s: 1350.0, now=10_000.0) == [("10", "10.0 min of music, the side is 22.5")]
    assert (d / "take-40.json").exists()
    assert k.drop_short_splits({}, None, now=10_000.0) == []                          # no catalog lengths: no rule


def test_a_piece_whose_first_part_is_gone_is_deleted_after_an_hour(tmp_path):
    _, b = two_takes()
    put(tmp_path, b)
    k = Keeper(tmp_path, log=lambda *a: None)
    idx = {"11": {"status": "joined", "into": "10"}}
    end = b["recorded"]["end"]
    assert k.drop_short_splits(idx, None, now=end + 60) == []
    assert [t for t, _ in k.drop_short_splits(idx, None, now=end + 4000)] == ["11"]
    assert not (tmp_path / "incoming" / "take-11.json").exists()
