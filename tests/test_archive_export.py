"""Decisions 51 + 52: best takes exported as a tagged music library - one file per song, whole sides only when they
can't be split."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from needlestack.archive.export import Exporter, part, plan, side_title

CATALOG = {"albums": [
    {"id": "rg:galaxy", "kind": '7"', "artist": "War", "title": "Galaxy", "year": "1977", "genre": "Funk / Soul",
     "cover": "covers/galaxy.jpg", "tracks": [{"n": "A", "title": "Galaxy"}, {"n": "B", "title": "Galaxy (Instrumental)"}]},
    {"id": "rg:lp", "kind": "LP", "artist": "AC/DC", "title": "Back in Black?", "year": None, "cover": None,
     "tracks": [{"n": "A1", "title": "Hells Bells"}, {"n": "A2", "title": "Shoot to Thrill"}, {"n": "B1", "title": "Back in Black"}]},
]}


def take(take, rid, side, kept="best", trim=(7.0, 263.0)):
    return {"take": str(take), "record_id": rid, "side": side, "kept": kept, "status": "labelled",
            "audio": {"file": f"take-{take}.flac"}, "trim": {"start_s": trim[0], "end_s": trim[1]} if trim else None}


class Writer:
    def __init__(self):
        self.calls = []

    def __call__(self, src, dest, trim, tags):
        self.calls.append((src, dest.name[1:].removesuffix(".part"), trim, tags))   # .<name>.part, renamed after
        dest.write_bytes(b"fLaC")


def run(tmp_path, takes, catalog=CATALOG, covers=None, split=None):
    w = Writer()
    fetched = []

    def fetch(src):
        fetched.append(src)
        if covers is not None and src not in covers:
            raise OSError("404")
        return b"\xff\xd8jpeg"
    ex = Exporter(tmp_path / "lib", writer=w, fetch=fetch, log=lambda *a: None,
                  **({"split": split} if split else {}))
    rep = ex.run([(tmp_path / t["audio"]["file"], t) for t in takes], catalog, catalog_src=str(tmp_path / "site/catalog.json"))
    return rep, w, fetched


def files(tmp_path):
    return sorted(str(p.relative_to(tmp_path / "lib")) for p in (tmp_path / "lib").rglob("*") if p.is_file())


def test_one_tagged_file_per_side_laid_out_for_a_music_player(tmp_path):
    rep, w, fetched = run(tmp_path, [take(214, "rg:galaxy", "A"), take(213, "rg:galaxy", "B"),
                                     take(9, "rg:lp", "A", trim=None)])
    assert files(tmp_path) == [".needlestack-export.json", "AC_DC/Back in Black_/01 - Side A_ Hells Bells _ Shoot to Thrill.flac",
                               "War/Galaxy (1977)/01 - Galaxy.flac", "War/Galaxy (1977)/02 - Galaxy (Instrumental).flac",
                               "War/Galaxy (1977)/cover.jpg"]
    tags = {d: t for _, d, _, t in w.calls}
    a = tags["01 - Galaxy.flac"]
    assert a["ARTIST"] == a["ALBUMARTIST"] == "War" and a["ALBUM"] == "Galaxy" and a["DATE"] == "1977"
    assert (a["TRACKNUMBER"], a["TRACKTOTAL"], a["GENRE"], a["NEEDLESTACK_TAKE"]) == ("1", "2", "Funk / Soul", "214")
    assert tags["01 - Side A_ Hells Bells _ Shoot to Thrill.flac"]["TITLE"] == "Side A: Hells Bells / Shoot to Thrill"
    assert "DATE" not in tags["01 - Side A_ Hells Bells _ Shoot to Thrill.flac"]
    assert [c[2] for c in w.calls if c[1] == "01 - Galaxy.flac"] == [{"start_s": 7.0, "end_s": 263.0}]   # trimmed
    assert fetched == [str(tmp_path / "site/covers/galaxy.jpg")]                     # relative to the catalog
    assert rep["written"] == 3 and rep["covers"] == 1


def test_a_second_run_writes_nothing_and_a_better_take_replaces_the_file(tmp_path):
    run(tmp_path, [take(214, "rg:galaxy", "A")])
    rep, w, fetched = run(tmp_path, [take(214, "rg:galaxy", "A")])
    assert (rep["written"], rep["unchanged"], w.calls, fetched) == (0, 1, [], [])
    rep, w, _ = run(tmp_path, [take(220, "rg:galaxy", "A")])
    assert rep["written"] == 1 and w.calls[0][3]["NEEDLESTACK_TAKE"] == "220"


def test_a_renamed_record_moves_its_files_and_cleans_up(tmp_path):
    run(tmp_path, [take(214, "rg:galaxy", "A")])
    renamed = json.loads(json.dumps(CATALOG))
    renamed["albums"][0]["title"] = "Galaxy / Galaxy (Instrumental)"
    rep, _, _ = run(tmp_path, [take(214, "rg:galaxy", "A")], catalog=renamed)
    assert rep["removed"] == 1
    assert "War/Galaxy (1977)/01 - Galaxy.flac" not in files(tmp_path)
    assert not (tmp_path / "lib/War/Galaxy (1977)").exists()                          # empty folder removed
    assert "War/Galaxy _ Galaxy (Instrumental) (1977)/01 - Galaxy.flac" in files(tmp_path)


def test_a_take_leaving_the_catalog_is_removed_but_foreign_files_stay(tmp_path):
    run(tmp_path, [take(214, "rg:galaxy", "A")])
    (tmp_path / "lib/War/notes.txt").write_text("mine")
    rep, _, _ = run(tmp_path, [take(214, "rg:gone", "A")])
    assert rep["removed"] == 1 and rep["skipped"] == 1
    assert files(tmp_path) == [".needlestack-export.json", "War/notes.txt"]


def test_only_best_takes_with_lettered_sides_are_exported():
    jobs, skipped = plan([("x", take(1, "rg:galaxy", "A", kept="spare")), ("y", take(2, "rg:galaxy", "?1")),
                          ("z", take(3, "rg:galaxy", "B"))], CATALOG)
    assert [j["tags"]["NEEDLESTACK_TAKE"] for j in jobs.values()] == ["3"] and skipped == ["2"]


def test_a_guests_record_is_exported_labelled_like_yours():
    guests = {"albums": [dict(CATALOG["albums"][0], visitor=True)]}
    jobs, skipped = plan([("z", take(3, "rg:galaxy", "A"))], guests)
    assert skipped == [] and [j["tags"]["ALBUM"] for j in jobs.values()] == ["Galaxy"]

def test_names_are_safe_path_components_and_long_sides_are_summarised():
    assert part('a/b:c*d?"e<f>|g') == "a_b_c_d__e_f__g" and part("..") == "_" and part(" x. ") == "x"
    rec = {"tracks": [{"n": "A", "title": "Only"}, {"n": "B1", "title": "x"}, {"n": "B2", "title": "y"}]}
    assert side_title(rec, "A") == "Only" and side_title(rec, "B") == "Side B: x / y" and side_title(rec, "C") == "Side C"


def test_a_missing_cover_is_noted_not_fatal(tmp_path):
    rep, _, _ = run(tmp_path, [take(214, "rg:galaxy", "A")], covers=[])
    assert rep["written"] == 1 and rep["covers"] == 0


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="needs ffmpeg")
def test_ffmpeg_trims_and_tags_a_real_flac(tmp_path):
    from needlestack.archive.export import ffmpeg_export
    src = tmp_path / "take-1.flac"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                    "-ac", "2", "-ar", "44100", "-sample_fmt", "s16", str(src)], check=True)
    out = tmp_path / "out.flac"
    ffmpeg_export(src, out, {"start_s": 1.0, "end_s": 4.0}, {"ARTIST": "War", "TITLE": "Galaxy", "TRACKNUMBER": "1"})
    p = json.loads(subprocess.run(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", str(out)],
                                  capture_output=True, check=True).stdout)["format"]
    tags = {k.upper(): v for k, v in p["tags"].items()}
    assert abs(float(p["duration"]) - 3.0) < 0.1 and tags["ARTIST"] == "War" and tags["TITLE"] == "Galaxy"
    assert "1" in (tags.get("TRACK"), tags.get("TRACKNUMBER"))


# Prince, Prince (1979) - owned; sides A/B of a single LP, and a 2-LP record for disc numbering
PRINCE = {"albums": [
    {"id": "rg:prince", "kind": "LP", "artist": "Prince", "title": "Prince", "year": "1979", "cover": None,
     "tracks": [{"n": "A1", "title": "I Wanna Be Your Lover", "len": 350.0},
                {"n": "A2", "title": "Why You Wanna Treat Me So Bad?", "len": 229.4},
                {"n": "B1", "title": "With You", "len": 240.0}, {"n": "B2", "title": "Bambi", "len": 254.0}]},
    {"id": "rg:okc", "kind": "LP", "artist": "Radiohead", "title": "OK Computer", "year": "1997", "cover": None,
     "tracks": [{"n": "A1", "title": "Airbag"}, {"n": "B1", "title": "Exit Music (For a Film)"},
                {"n": "C1", "title": "Fitter Happier"}, {"n": "C2", "title": "Electioneering"},
                {"n": "D1", "title": "Lucky"}]},
]}


def songs(*cuts):
    return {"songs": [{"n": n, "title": t, "start_s": a, "end_s": b, "cut": c} for n, t, a, b, c in cuts], "ratio": 0.98}


class Splitter:
    def __init__(self, results):
        self.results, self.calls = results, []

    def __call__(self, flac, m, tracks):
        self.calls.append(m["take"])
        return self.results.get(m["take"], {"why": "test: not split"})


def test_a_split_side_becomes_one_tagged_file_per_song(tmp_path):
    sp = Splitter({"319": songs(("A1", "I Wanna Be Your Lover", 19.0, 360.5, "trim"),
                                ("A2", "Why You Wanna Treat Me So Bad?", 360.5, 586.0, "estimated"))})
    rep, w, _ = run(tmp_path, [take(319, "rg:prince", "A"), take(321, "rg:prince", "B")], catalog=PRINCE, split=sp)
    assert files(tmp_path) == [".needlestack-export.json", "Prince/Prince (1979)/01 - I Wanna Be Your Lover.flac",
                               "Prince/Prince (1979)/02 - Why You Wanna Treat Me So Bad_.flac",
                               "Prince/Prince (1979)/03 - Side B_ With You _ Bambi.flac"]
    calls = {d: (trim, t) for _, d, trim, t in w.calls}
    trim, t = calls["02 - Why You Wanna Treat Me So Bad_.flac"]
    assert trim == {"start_s": 360.5, "end_s": 586.0}
    assert (t["TITLE"], t["TRACKNUMBER"], t["TRACKTOTAL"], t["DISCNUMBER"]) == ("Why You Wanna Treat Me So Bad?", "2", "4", "1")
    assert t["NEEDLESTACK_POSITION"] == "A2" and "cut estimated" in t["COMMENT"]
    whole = calls["03 - Side B_ With You _ Bambi.flac"]
    assert whole[0] == {"start_s": 7.0, "end_s": 263.0} and "not split: test: not split" in whole[1]["COMMENT"]
    assert "NEEDLESTACK_POSITION" not in whole[1] and whole[1]["TRACKNUMBER"] == "3"     # numbered as its first song
    assert (rep["split"], rep["whole"], rep["estimated"]) == (1, 1, 1)


def test_records_with_more_than_two_sides_number_songs_per_disc(tmp_path):
    sp = Splitter({"262": songs(("C1", "Fitter Happier", 18.0, 134.5, "trim"), ("C2", "Electioneering", 134.5, 358.7, "gap"))})
    run(tmp_path, [take(260, "rg:okc", "A"), take(262, "rg:okc", "C"), take(264, "rg:okc", "D")], catalog=PRINCE, split=sp)
    assert files(tmp_path)[1:] == ["Radiohead/OK Computer (1997)/1-01 - Airbag.flac",
                                   "Radiohead/OK Computer (1997)/2-01 - Fitter Happier.flac",
                                   "Radiohead/OK Computer (1997)/2-02 - Electioneering.flac",
                                   "Radiohead/OK Computer (1997)/2-03 - Lucky.flac"]


def test_one_song_sides_are_song_files_not_unsplit_sides(tmp_path):
    _, w, _ = run(tmp_path, [take(214, "rg:galaxy", "A")], split=Splitter({}))
    t = w.calls[0][3]
    assert t["TITLE"] == "Galaxy" and t["NEEDLESTACK_POSITION"] == "A" and "not split" not in t["COMMENT"]


def test_cuts_are_cached_until_the_take_or_its_songs_change(tmp_path):
    sp = Splitter({"319": songs(("A1", "I Wanna Be Your Lover", 19.0, 360.5, "trim"),
                                ("A2", "Why You Wanna Treat Me So Bad?", 360.5, 586.0, "gap"))})
    run(tmp_path, [take(319, "rg:prince", "A")], catalog=PRINCE, split=sp)
    rep, w, _ = run(tmp_path, [take(319, "rg:prince", "A")], catalog=PRINCE, split=sp)
    assert sp.calls == ["319"] and rep["unchanged"] == 2 and w.calls == []
    longer = json.loads(json.dumps(PRINCE))
    longer["albums"][0]["tracks"][0]["len"] = 351.0                 # a better published length: cut again
    run(tmp_path, [take(319, "rg:prince", "A")], catalog=longer, split=sp)
    assert sp.calls == ["319", "319"]


def test_a_side_file_is_replaced_by_its_songs_once_it_can_be_split(tmp_path):
    run(tmp_path, [take(319, "rg:prince", "A")], catalog=PRINCE, split=Splitter({}))
    assert files(tmp_path)[1:] == ["Prince/Prince (1979)/01 - Side A_ I Wanna Be Your Lover _ Why You Wanna Treat Me So Bad_.flac"]
    sp = Splitter({"319": songs(("A1", "I Wanna Be Your Lover", 19.0, 360.5, "trim"),
                                ("A2", "Why You Wanna Treat Me So Bad?", 360.5, 586.0, "gap"))})
    t = take(319, "rg:prince", "A")
    t["marks"] = [{"t": 340.0, "title": "Why You Wanna Treat Me So Bad?"}]      # new info -> cache key changes
    rep, _, _ = run(tmp_path, [t], catalog=PRINCE, split=sp)
    assert rep["removed"] == 1 and files(tmp_path)[1:] == ["Prince/Prince (1979)/01 - I Wanna Be Your Lover.flac",
                                                           "Prince/Prince (1979)/02 - Why You Wanna Treat Me So Bad_.flac"]


def test_a_failed_analysis_exports_the_whole_side_and_retries_next_run(tmp_path):
    def broken(flac, m, tracks):
        raise OSError("the NAS went away")
    run(tmp_path, [take(319, "rg:prince", "A")], catalog=PRINCE, split=broken)
    assert len(files(tmp_path)) == 2
    st = json.loads((tmp_path / "lib/.needlestack-export.json").read_text())
    assert "319" not in st["splits"]


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="needs ffmpeg")
def test_ffmpeg_song_cuts_are_sample_exact_and_contiguous(tmp_path):
    from needlestack.archive.export import ffmpeg_export
    src = tmp_path / "take-1.flac"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=10",
                    "-ac", "2", "-ar", "44100", "-sample_fmt", "s16", str(src)], check=True)
    cuts = [0.5, 3.21, 6.67, 9.5]               # split puts cuts on a 10 ms grid
    n = []
    for i, (a, b) in enumerate(zip(cuts, cuts[1:])):
        out = tmp_path / f"{i}.flac"
        ffmpeg_export(src, out, {"start_s": a, "end_s": b}, {"TITLE": str(i)})
        p = json.loads(subprocess.run(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", str(out)],
                                      capture_output=True, check=True).stdout)["streams"][0]
        n.append(int(p["duration_ts"]))
    assert sum(n) == round(9.5 * 44100) - round(0.5 * 44100)        # no sample lost or doubled between songs


def test_a_late_best_take_gets_the_songs_it_lacks_from_a_fill_take(tmp_path):
    sp = Splitter({"319": {"first": 1, "songs": [{"n": "A2", "title": "Why You Wanna Treat Me So Bad?", "start_s": 20.0,
                                                  "end_s": 250.0, "cut": "trim"}]},
                   "318": songs(("A1", "I Wanna Be Your Lover", 19.0, 360.5, "trim"),
                                ("A2", "Why You Wanna Treat Me So Bad?", 360.5, 586.0, "gap")),
                   "317": songs(("A1", "I Wanna Be Your Lover", 19.0, 360.5, "trim"),
                                ("A2", "Why You Wanna Treat Me So Bad?", 360.5, 586.0, "gap")),
                   "330": songs(("B1", "With You", 19.0, 260.0, "trim"), ("B2", "Bambi", 260.0, 515.0, "gap"))})
    rep, w, _ = run(tmp_path, [take(318, "rg:prince", "A", kept="fill"), take(319, "rg:prince", "A"),
                               take(317, "rg:prince", "A", kept="spare"), take(330, "rg:prince", "B", kept="fill")],
                    catalog=PRINCE, split=sp)
    assert files(tmp_path) == [".needlestack-export.json", "Prince/Prince (1979)/01 - I Wanna Be Your Lover.flac",
                               "Prince/Prince (1979)/02 - Why You Wanna Treat Me So Bad_.flac"]
    by = {d: t["NEEDLESTACK_TAKE"] for _, d, _, t in w.calls}
    assert by == {"01 - I Wanna Be Your Lover.flac": "318", "02 - Why You Wanna Treat Me So Bad_.flac": "319"}
    assert "317" not in sp.calls and "330" in sp.calls                # side B has no best take: its fill adds nothing


def test_whole_sides_use_the_trimmed_span_and_the_takes_ends_fade(tmp_path):
    _, w, _ = run(tmp_path, [take(214, "rg:galaxy", "A")], split=Splitter({"214": {"why": "one song", "span": [9.5, 250.25]}}))
    assert w.calls[0][2] == {"start_s": 9.5, "end_s": 250.25, "fade_in_s": 0.02, "fade_out_s": 0.02}


def test_only_the_outer_song_edges_fade(tmp_path):
    r = songs(("A1", "I Wanna Be Your Lover", 4.0, 352.0, "trim"), ("A2", "Why You Wanna Treat Me So Bad?", 352.0, 580.0, "gap"))
    r["span"] = [4.0, 580.0]
    _, w, _ = run(tmp_path, [take(5, "rg:prince", "A")], catalog=PRINCE, split=Splitter({"5": r}))
    trims = {c[1]: c[2] for c in w.calls}
    assert trims["01 - I Wanna Be Your Lover.flac"] == {"start_s": 4.0, "end_s": 352.0, "fade_in_s": 0.02}
    assert trims["02 - Why You Wanna Treat Me So Bad_.flac"] == {"start_s": 352.0, "end_s": 580.0, "fade_out_s": 0.02}


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_ffmpeg_fades_the_ends_it_is_asked_to(tmp_path):
    np = pytest.importorskip("numpy")
    from needlestack.archive.export import ffmpeg_export
    src = tmp_path / "take-1.flac"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                    "-ac", "1", "-ar", "44100", "-sample_fmt", "s16", str(src)], check=True)
    out = tmp_path / "out.flac"
    ffmpeg_export(src, out, {"start_s": 1.0, "end_s": 4.0, "fade_in_s": 0.02, "fade_out_s": 0.02}, {"TITLE": "x"})
    x = np.frombuffer(subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(out), "-f", "s16le", "-"],
                                     capture_output=True, check=True).stdout, np.int16).astype(float)
    assert abs(len(x) / 44100 - 3.0) < 0.01
    assert np.abs(x[:20]).max() < 0.05 * np.abs(x[44100:44200]).max() and np.abs(x[-20:]).max() < 0.05 * np.abs(x[44100:44200]).max()


def test_one_failed_encode_skips_that_file_and_the_rest_still_go(tmp_path):
    takes = [take(214, "rg:galaxy", "A"), take(213, "rg:galaxy", "B"), take(9, "rg:lp", "A", trim=None)]
    run(tmp_path, takes)
    B = "War/Galaxy (1977)/02 - Galaxy (Instrumental).flac"
    old = (tmp_path / "lib" / B).read_bytes()
    calls, logs = [], []

    def writer(src, dest, trim, tags):
        calls.append(Path(src).name)
        dest.write_bytes(b"half")
        if calls[-1] == "take-223.flac":
            raise subprocess.CalledProcessError(1, "ffmpeg")
        dest.write_bytes(b"fLaC2")
    ex = Exporter(tmp_path / "lib", writer=writer, fetch=lambda s: b"\xff\xd8jpeg", log=logs.append)
    better = [take(224, "rg:galaxy", "A"), take(223, "rg:galaxy", "B"), take(9, "rg:lp", "A", trim=None)]
    renamed = json.loads(json.dumps(CATALOG))
    renamed["albums"][1]["title"] = "Back in Black"                   # a removal in the same run still happens
    rep = ex.run([(tmp_path / t["audio"]["file"], t) for t in better], renamed, catalog_src=str(tmp_path / "c.json"))
    assert (rep["written"], rep["failed"], rep["removed"], rep["failures"]) == (2, 1, 1, [B])
    assert calls == ["take-224.flac", "take-223.flac", "take-9.flac"] and any("not written" in m for m in logs)
    assert (tmp_path / "lib" / B).read_bytes() == old and not any(".part" in f for f in files(tmp_path))
    assert "AC_DC/Back in Black/01 - Side A_ Hells Bells _ Shoot to Thrill.flac" in files(tmp_path)
    state = json.loads((tmp_path / "lib/.needlestack-export.json").read_text())
    rep = ex.run([(tmp_path / t["audio"]["file"], t) for t in better], renamed, catalog_src=str(tmp_path / "c.json"))
    assert B in state["files"] and calls[-1] == "take-223.flac" and rep["failed"] == 1   # tried again next run


# ---------- removals are guarded: a broken run can't empty the library ----------

def _big_catalog(n):
    return {"albums": [{"id": f"rg:{i}", "kind": '7"', "artist": f"Band {i}", "title": f"Single {i}", "year": None,
                        "cover": None, "tracks": [{"n": "A", "title": f"Song {i}"}]} for i in range(n)]}


def _exported(tmp_path, n):
    cat = _big_catalog(n)
    takes = [take(i, f"rg:{i}", "A") for i in range(n)]
    rep, _, _ = run(tmp_path, takes, catalog=cat)
    assert rep["written"] == n
    return cat, takes


def _flacs(tmp_path):
    return [f for f in files(tmp_path) if f.endswith(".flac")]


def test_a_run_with_no_takes_removes_nothing(tmp_path):
    cat, _ = _exported(tmp_path, 5)
    logs = []
    rep = Exporter(tmp_path / "lib", writer=Writer(), fetch=lambda s: b"", log=logs.append).run([], cat)
    assert rep["removed"] == 0 and rep["held"] == 5 and "no takes" in rep["held_why"]
    assert len(_flacs(tmp_path)) == 5 and any("removals held" in m for m in logs)
    state = json.loads((tmp_path / "lib/.needlestack-export.json").read_text())
    assert len(state["files"]) == 5                          # still its files: a real removal later takes them


def test_a_run_with_an_empty_catalog_removes_nothing(tmp_path):
    _, takes = _exported(tmp_path, 5)
    rep = Exporter(tmp_path / "lib", writer=Writer(), fetch=lambda s: b"", log=lambda *a: None).run(
        [(tmp_path / t["audio"]["file"], t) for t in takes], {"albums": []})
    assert rep["removed"] == 0 and rep["held"] == 5 and "catalog" in rep["held_why"] and len(_flacs(tmp_path)) == 5


def test_more_removals_than_the_cap_removes_none_and_fewer_go(tmp_path):
    cat, takes = _exported(tmp_path, 60)
    keep = takes[:45]                                        # 15 gone of 60: over 20 % (12), over the 10 floor
    ex = Exporter(tmp_path / "lib", writer=Writer(), fetch=lambda s: b"", log=lambda *a: None)
    rep = ex.run([(tmp_path / t["audio"]["file"], t) for t in keep], {"albums": cat["albums"][:45]})
    assert rep["removed"] == 0 and rep["held"] == 15 and "more than this run may remove (12" in rep["held_why"]
    assert len(_flacs(tmp_path)) == 60
    rep = Exporter(tmp_path / "lib", writer=Writer(), fetch=lambda s: b"", log=lambda *a: None,
                   max_removals_pct=50).run([(tmp_path / t["audio"]["file"], t) for t in keep], {"albums": cat["albums"][:45]})
    assert rep["removed"] == 15 and "held" not in rep and len(_flacs(tmp_path)) == 45
    rep = ex.run([(tmp_path / t["audio"]["file"], t) for t in keep[:35]], {"albums": cat["albums"][:35]})
    assert rep["removed"] == 10 and "held" not in rep       # the floor: a small change always goes


def test_the_export_refuses_an_archive_with_no_masters(tmp_path):
    from needlestack.archive import export as E
    from needlestack.archive.keeper import ArchiveMissing
    _exported(tmp_path, 3)
    (tmp_path / "cat.json").write_text(json.dumps(_big_catalog(3)))
    root = tmp_path / "mnt"
    root.mkdir()                                             # a bare mountpoint: the share isn't mounted
    with pytest.raises(ArchiveMissing):
        E.export(root, str(tmp_path / "cat.json"), tmp_path / "lib", log=lambda *a: None)
    with pytest.raises(ArchiveMissing):
        E.export(tmp_path / "gone", str(tmp_path / "cat.json"), tmp_path / "lib", log=lambda *a: None)
    assert len(_flacs(tmp_path)) == 3 and not (root / "masters").exists()
