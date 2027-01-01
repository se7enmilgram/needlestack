"""Decision 89: a record must explain the whole play. Rule 1, a side can't start before its first track; rule 2,
leaving a settled record ends it; rule 3, attribution needs most of the songs and a play that fits a side. Plus the
replay tool that shows what they change. Records are ones the author owns; audio is synthetic."""
import io
import json

import pytest

from needlestack.identifier import records as R
from needlestack.identifier import replay
from needlestack.identifier.matcher import SideMatcher

SW = {"id": "rg:ab4706d3-5e4c-4f87-a373-bf8e6de1931f", "artist": "Def3", "title": "Small World", "kind": "LP",
      "tracks": [{"n": str(i), "title": t} for i, t in enumerate(["Fill Your Soul", "Small World", "Serenity"], 1)]}
FN = {"id": "rg:fashion-nugget", "artist": "CAKE", "title": "Fashion Nugget",
      "tracks": [{"n": "A1", "title": "Frank Sinatra", "len": 223.0}, {"n": "A2", "title": "The Distance", "len": 180.0},
                 {"n": "A3", "title": "Friend Is a Four Letter Word", "len": 202.0}]}
CROW = {"id": "rg:79247386-d530-3abd-884e-45d0a2c7d1df", "artist": "Various Artists", "title": "The Crow",
        "tracks": [{"n": "B1", "title": "Color Me Once", "len": 250.0}, {"n": "B2", "title": "Ghostrider", "len": 344.0},
                   {"n": "B3", "title": "Milktoast", "len": 239.0}, {"n": "B4", "title": "The Badge", "len": 233.0}]}
SINGLE = {"id": "discogs:1", "artist": "Bobby Bland", "title": "Turn On Your Love Light", "kind": '7"',
          "tracks": [{"n": "A", "title": "Turn On Your Love Light"}, {"n": "B", "title": "You're the One"}]}

# take 441, 2026-12-21: 50 minutes of 45s; Def3 from 28 minutes in, then CAKE, then Violent Femmes and Waylon & Willie
TAKE_441 = [{"t": 1687.3, "title": "Fill Your Soul", "artist": "Def3"},
            {"t": 1855.7, "title": "Small World", "artist": "Def3"},
            {"t": 2056.0, "title": "Frank Sinatra", "artist": "CAKE"},
            {"t": 2280.0, "title": "The Distance", "artist": "CAKE"},
            {"t": 2473.0, "title": "Country Death Song", "artist": "Violent Femmes"},
            {"t": 2770.0, "title": "Mammas Don't Let Your Babies Grow Up to Be Cowboys", "artist": "Waylon & Willie"}]


def test_side_cap_is_the_keepers_limit():
    from needlestack.archive import keeper
    assert (R.SLACK, R.FORMAT_CAP_S, R.SIDE_CAP_S) == (keeper.SLACK, keeper.FORMAT_CAP_S, keeper.SIDE_CAP_S)
    assert R.side_cap(FN, "A") == pytest.approx(1.25 * 605 + 90)
    assert R.side_cap(FN) == R.side_cap(FN, "A")                       # every side known: the longest
    assert R.side_cap(SW) == R.SIDE_CAP_S and R.side_cap(SINGLE) == 600.0    # lengths unknown: by format


def test_late_by_counts_the_tracks_before_the_song():
    assert R.late_by(FN, 2, 403.0 + 20) == 0.0                         # where side A puts track 3
    assert R.late_by(FN, 1, 30.0) == 0.0                               # earlier: a needle dropped mid-side
    assert R.late_by(FN, 0, 300.0) == 300.0                            # track 1 five minutes in
    assert R.late_by(SW, 0, 1687.3) == 1687.3                          # nothing comes before track 1
    assert R.late_by(SW, 1, 1855.7) is None                            # track 1's length isn't published
    assert R.late_by(FN, 0, None) is None


def test_attribution_must_explain_the_play():
    rec, why = R.explains([SW, FN], TAKE_441, 3002.0)
    assert rec is None and "2 records hold 2" in why
    rec, why = R.explains([SW], TAKE_441, 3002.0)
    assert rec is None and why == "Small World holds only 2 of the 6 songs heard"
    assert R.explains([SW], TAKE_441, 3002.0, strict=False)[0] is SW   # the older rule took it
    two = TAKE_441[:2] + TAKE_441[4:5]
    assert R.explains([SW], two, 900.0)[0] is SW                       # 2 of 3: most of them
    rec, why = R.explains([SW], two, 2400.0)
    assert rec is None and why == "40 min is longer than any side of Small World (32 min)"


def test_a_compilations_songs_are_owned_whatever_artist_they_name():
    assert R.owns([CROW], "Pantera", "The Badge") and not R.owns([CROW], "Pantera", "Walk")
    m = SideMatcher([CROW], recognizers=["shazam"])
    for t, a, at in [("Color Me Once", "Various Artists", 3), ("Ghostrider", "Various Artists", 248),
                     ("Milquetoast", "Helmet", 584), ("The Badge", "Pantera", 817)]:
        s = m.heard("shazam", t, a, at=at)
    assert s["record_id"] == CROW["id"] and "split" not in s            # one stray (a spelling): kept, no cut


def test_the_matcher_says_where_a_late_side_began():
    m = SideMatcher([SW], recognizers=["shazam"])
    assert "split" not in m.heard("shazam", "Fill Your Soul", "Def3", at=1687.3)     # provisional: not yet
    s = m.heard("shazam", "Small World", "Def3", at=1855.7)
    assert s["split"]["rule"] == "late_start" and s["split"]["at"] == 1687.3
    assert s["why"] == "2 songs in order on Small World; its side began 28 min in"
    assert "split" not in m.heard("shazam", "Serenity", "Def3", at=2100.0)           # once a side


def test_a_settled_record_left_undecided_splits_where_it_stopped():
    other = {"id": "rg:other", "artist": "CAKE", "title": "Live at the Crystal Ballroom",      # shares "The Distance"
             "tracks": [{"n": "A1", "title": "The Distance"}, {"n": "A2", "title": "Rock 'n' Roll Lifestyle"}]}
    m = SideMatcher([FN, other], recognizers=["shazam"])
    m.heard("shazam", "Frank Sinatra", "CAKE", at=0.0)
    assert m.heard("shazam", "Friend Is a Four Letter Word", "CAKE", at=410.0)["settled"]
    s = m.heard("shazam", "The Distance", "CAKE", at=640.0)            # back a track: on 2 records, neither settled
    assert s["record_id"] is None and s["split"] == {
        "rule": "left_record", "at": 640.0, "title": "The Distance", "record_id": FN["id"], "side": "A",
        "why": "The Distance doesn't follow Fashion Nugget side A"}


def test_pending_plays_no_record_explains_stay_pending(tmp_path):
    from test_prints import cfg, stored_play
    from needlestack.prints.service import PrintsService
    albums = {"albums": [SW]}
    svc = PrintsService(cfg(tmp_path), catalog_fetch=lambda: albums)
    mk = [{"start_t": x["t"], "source": "recognizer", "title": x["title"], "artist": x["artist"]} for x in TAKE_441]
    stored_play(svc.store, "441", record=None, mk=mk, duration=3002.0)
    short = [dict(m, start_t=m["start_t"] - 1687.3) for m in mk[:2]]
    pid, _ = stored_play(svc.store, "def3", record=None, mk=short, duration=420.0)
    assert svc.attribute() == [(pid, SW["id"], "labelled")]            # the 7 minutes of Def3, not the 50 of 45s


# ---------- the live loop cuts where the matcher says ----------
lv = pytest.importorskip("test_identifier_live")


def _side_play(tmp_path, parts, titles, artists):
    np, synth, RATE = lv.np, lv.synth, lv.RATE
    r = lv.Rig(tmp_path)
    side = synth.Side([synth.LeadIn()] + parts + [synth.RunOut()], play_seed=1)
    pcm, truth = synth.render(side, sr=RATE)
    pcm = np.concatenate([pcm, np.zeros(RATE * 15, np.float32)])

    class Named(lv.FakeShazam):
        def identify(self, pcm_, rate):
            return lv.playing(truth, self.rig.live.t, len(pcm_) / 2 / rate, lambda i: (titles[i], artists[i], None))
    r.live.recognizers = [Named(r, truth, titles, "", "")]
    r.live.matcher_cfg = {"recognizers": ["shazam"]}
    r.live._reset_side()
    r.feed_bytes((pcm * 32767).astype("<i2").tobytes())
    rows = r.svc.store.c.execute("SELECT t.id, s.record_id, t.duration_s, t.status FROM plays t LEFT JOIN sides s "
                                 "ON s.id = t.side_id ORDER BY t.id").fetchall()
    return r, [tuple(x)[1:] for x in rows]


def test_a_side_that_begins_late_is_cut_from_what_played_before(tmp_path):
    seeds = list(lv.SEEDS[lv.ML]) + list(lv.SEEDS[lv.UP][:3])         # 3 songs on none of your records, then UP A1-A3
    titles = ["Stray One", "Stray Two", "Stray Three"] + lv.UP_T[:3]
    artists = ["Nobody"] * 3 + ["Joy Division"] * 3
    r, rows = _side_play(tmp_path, lv._songs(seeds), titles, artists)
    assert len(r.ev("play.started")) == 1
    assert any("side began late" in x and "split at" in x for x in r.logs), r.logs
    (rid, _, status), (pre, pre_s, pre_status) = rows
    assert pre is None and pre_status == "pending" and 100 < pre_s < 150    # the strays: unnamed, waiting
    assert rid == lv.UP and status == "labelled"


def test_leaving_a_settled_record_cuts_at_the_first_song_not_on_it(tmp_path):
    seeds = list(lv.SEEDS[lv.UP][:3]) + list(lv.SEEDS[lv.ML][:2])
    titles = lv.UP_T[:3] + ["Stray One", "Stray Two"]
    artists = ["Joy Division"] * 3 + ["Nobody"] * 2
    r, rows = _side_play(tmp_path, lv._songs(seeds), titles, artists)
    assert any("dropped Unknown Pleasures" in x and "split at" in x for x in r.logs), r.logs
    (rest, _, rest_status), (first, first_s, _) = rows                 # the play keeps its end; the part before is new
    assert first == lv.UP and 120 < first_s < 150                      # the three Joy Division songs
    assert rest is None and rest_status == "pending"


# ---------- the replay ----------
def test_replay_lists_what_the_rules_would_change(tmp_path):
    inc = tmp_path / "archive" / "incoming"
    inc.mkdir(parents=True)
    (tmp_path / "archive" / "masters" / "rg_x" / "_1").mkdir(parents=True)
    (tmp_path / "archive" / "masters" / "rg_x" / "_1" / "take-441.json").write_text(json.dumps(
        {"take": "441", "status": "labelled", "record_id": SW["id"], "side": "?1", "audio": {"seconds": 3002.0},
         "marks": TAKE_441}))
    (inc / "take-500.json").write_text(json.dumps(
        {"take": "500", "status": "pending", "audio": {"seconds": 650.0}, "marks": [
            {"t": 0.0, "title": "Frank Sinatra", "artist": "CAKE"}, {"t": 230.0, "title": "The Distance", "artist": "CAKE"}]}))
    cat = tmp_path / "catalog.json"
    cat.write_text(json.dumps({"albums": [SW, FN]}))
    out = io.StringIO()
    assert replay.main(["--archive", str(tmp_path / "archive"), "--catalog", str(cat)], out=out) == 0
    text = out.getvalue()
    assert "take 441 (filed, labelled, 50:02, 6 songs) filed as Def3 - Small World side ?1" in text
    assert "cut at 28:07 [late_start]" in text and "[left_record]" in text
    assert "take 500" not in text                                      # nothing changes for it
    assert text.rstrip().endswith("1 take(s) change: 1 would be cut, 0 attributed differently")
