"""Decision 51: best takes exported as a tagged, one-file-per-side music library."""
import json
import shutil
import subprocess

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


def run(tmp_path, takes, catalog=CATALOG, covers=None):
    w = Writer()
    fetched = []

    def fetch(src):
        fetched.append(src)
        if covers is not None and src not in covers:
            raise OSError("404")
        return b"\xff\xd8jpeg"
    ex = Exporter(tmp_path / "lib", writer=w, fetch=fetch, log=lambda *a: None)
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
