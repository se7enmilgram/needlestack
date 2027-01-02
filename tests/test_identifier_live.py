"""The identifier's live loop (docs/identifier.md, decision 68) on synthetic sides: the real fingerprint store
in-process, a toy raw-print engine, fake recognizers. Records are ones the author owns; audio is synthetic."""
import json
import urllib.error
import urllib.request

import pytest

np = pytest.importorskip("numpy")

import needlestack.contracts as vc  # noqa: E402
from needlestack.identifier import groove, server  # noqa: E402
from needlestack.identifier.live import RATE, WIN, Live, archive_status  # noqa: E402
from needlestack.identifier.outbox import JsonlFeed, MemoryFeed, Outbox  # noqa: E402
from needlestack.identifier.printsclient import LocalPrints, Unavailable  # noqa: E402
from needlestack.identifier.recognizers import parse_shazam  # noqa: E402
from needlestack.prints.service import PrintsService  # noqa: E402
from needlestack.testkit import synth  # noqa: E402
from needlestack.testkit.fingerprint import ToyRawEngine  # noqa: E402

UP = "rg:0d78f9b4-0000-4000-8000-000000000001"
UP_T = ["Disorder", "Day of the Lords", "Candidate", "Insight", "New Dawn Fades"]
ML = "rg:0d78f9b4-0000-4000-8000-000000000002"
ML_T = ["Mr. Nice Guy", "Bang Bang", "Feel Good"]
SONG_S = 40
LEN = 44.0          # published lengths include the gap (a first play's first track also carries the lead-in)


def rec(rid, artist, title, titles, side="A"):
    return {"id": rid, "artist": artist, "title": title,
            "tracks": [{"n": f"{side}{i + 1}", "title": t, "len": LEN} for i, t in enumerate(titles)]}


CATALOG = [rec(UP, "Joy Division", "Unknown Pleasures", UP_T), rec(ML, "GRiZ", "Mad Liberation", ML_T)]
SEEDS = {UP: range(1, 6), ML: range(40, 43)}
ENGINE = {"name": "olaf", "version": "toy-1"}


class Rig:
    def __init__(self, tmp_path, svc=None, mode="live", recognizers=(), prints=None, feed=None, data=None,
                 side_state=None, now=1.8e9, catalog=CATALOG):
        self.now = [now]
        if svc is None:
            cfg = vc.load_config({"prints": {"data": str(tmp_path / "prints")}})
            svc = PrintsService(cfg, catalog_fetch=lambda: {"albums": catalog})
        self.svc = svc
        self.feed = feed or MemoryFeed()
        self.logs = []
        self.live = Live(catalog=lambda: catalog, engine=lambda off=0: ToyRawEngine(off), engine_ref=ENGINE,
                         feed=self.feed, prints=prints or LocalPrints(svc), recognizers=recognizers, mode=mode,
                         submit=lambda fn, *a: fn(*a), closer=lambda fn: fn(), clock=lambda: self.now[0],
                         sync_prints=True, groove=False, data_dir=data, side_state=side_state, log=self.logs.append)

    def pcm(self, seeds, play_seed, tail_s=15.0, **kw):
        pcm, truth = synth.render(synth.album_side(seeds, song_s=SONG_S, play_seed=play_seed, **kw), sr=RATE)
        pcm = np.concatenate([pcm, np.zeros(int(RATE * tail_s), np.float32)])
        return (pcm * 32767).astype("<i2").tobytes(), truth

    def feed_bytes(self, b, upto=None):
        n = int(RATE * WIN) * 2
        for i in range(0, len(b) - n + 1, n):
            if upto is not None and i >= upto:
                return i
            self.now[0] += WIN
            self.live.feed(b[i:i + n])
        return len(b)

    def play(self, rid=UP, play_seed=1, **kw):
        b, truth = self.pcm(SEEDS[rid], play_seed, **kw)
        self.feed_bytes(b)
        return truth

    def ev(self, typ):
        return self.feed.of(typ)


def labelled_first_play(tmp_path, rid=UP, side="A"):
    r = Rig(tmp_path)
    r.play(rid, 1)
    pid = r.ev("play.ended")[0]["play_id"]
    assert r.svc.labelPlay(pid, {"record_id": rid, "side": side})[0] == 200
    r.feed.events.clear()
    return r


def test_a_first_play_waits_pending_and_the_next_play_is_named_from_its_prints(tmp_path):
    r = Rig(tmp_path)
    r.play(UP, 1)
    assert [e["type"] for e in r.feed.events][:3] == ["stream.changed", "play.started", "track.started"]
    assert [d["index"] for d in r.ev("track.started")] == [0, 1, 2, 3, 4]
    assert not r.ev("track.identified")                    # local only, empty library: nothing to name it from
    (end,) = r.ev("play.ended")
    assert end["status"] == "pending"
    assert r.svc.labelPlay(end["play_id"], {"record_id": UP, "side": "A"})[0] == 200
    r.feed.events.clear()
    r.play(UP, 2)                                          # another play of the side: other surface noise
    named = r.ev("track.identified")
    assert [d["track"]["title"] for d in named] == UP_T
    assert [d["index"] for d in named] == [0, 1, 2, 3, 4]
    assert all(d["method"] == "local" and d["track"]["record_id"] == UP and d["track"]["side"] == "A" for d in named)
    (end2,) = r.ev("play.ended")
    assert (end2["status"], end2["quality"]) == ("labelled", "clean")
    assert end2["play_id"] != end["play_id"]


def test_two_in_a_row_names_a_track_within_seconds(tmp_path):
    r = labelled_first_play(tmp_path)
    r.play(UP, 2)
    hits = [x for x in r.live.idlog if x["source"] == "local" and x["result"] not in ("none", "thin")]
    firsts = [x for x in hits if x["result"].endswith("(1st)")]
    assert len(firsts) >= len(UP_T)                        # every name took a second agreeing lookup
    named_at = [x["t"] for x in hits if not x["result"].endswith("(1st)")]
    starts = [d["offset_s"] for d in r.ev("track.started")]
    assert all(0 < t - s <= 16 for t, s in zip(named_at, starts)), (named_at, starts)


def test_the_library_is_followed_not_polled(tmp_path):
    r = labelled_first_play(tmp_path)
    r.play(UP, 2)
    looks = [x for x in r.live.idlog if x["source"] == "local"]
    # ~210 s of side, 5 tracks: 2 lookups to name each + a check after each predicted end, not one every 5 s
    assert len(looks) <= 3 * len(UP_T) + 2, len(looks)


def test_staging_mode_looks_plays_up_and_stores_nothing(tmp_path):
    first = labelled_first_play(tmp_path)
    plays_before = first.svc.store.one("SELECT count(*) FROM plays")[0]
    feed = JsonlFeed(tmp_path / "staging-events.jsonl")
    state = tmp_path / "side.json"
    sh = Rig(tmp_path, svc=first.svc, mode="staging", feed=feed, data=tmp_path, side_state=state)
    sh.play(UP, 3)
    evs = [json.loads(x) for x in (tmp_path / "staging-events.jsonl").read_text().splitlines()]
    named = [e["data"]["track"]["title"] for e in evs if e["type"] == "track.identified"]
    assert named == UP_T
    assert first.svc.store.one("SELECT count(*) FROM plays")[0] == plays_before      # nothing stored
    assert sh.live.idlog == []                              # no identification log either
    looks = [json.loads(x) for x in (tmp_path / "lookups.jsonl").read_text().splitlines()]   # ...but its own file
    assert looks and all({"at", "result", "track_age"} <= set(x) for x in looks)
    assert first.svc.store.flush_stats() == 0 and first.svc.store._speeds == []   # and the store learnt nothing
    assert not state.exists()                               # the recorder follows the real identifier only
    ended = [e["data"] for e in evs if e["type"] == "play.ended"]
    assert ended[0]["status"] == "labelled" and ended[0]["quality"] == "clean"


def test_the_side_state_follows_each_play(tmp_path):
    state = tmp_path / "side.json"
    r = Rig(tmp_path, side_state=state)
    b, _ = r.pcm(SEEDS[UP], 1)
    i = r.feed_bytes(b, upto=int(30 * RATE) * 2)
    st = json.loads(state.read_text())
    pid = st["take"]
    assert st["state"] == "building" and st["started"]
    r.feed_bytes(b[i:])
    st = json.loads(state.read_text())
    assert st == {**st, "take": pid, "state": "closed", "status": "pending"}


def test_archive_status():
    assert archive_status({"status": "labelled", "record_id": UP}, 200) == "labelled"
    assert archive_status({"status": "provisional", "record_id": UP}, 200) == "provisional"
    assert archive_status({"status": "pending"}, 200) == "pending"
    assert archive_status({"status": "rejected"}, 20) == "rejected"


def test_an_announced_side_is_labelled_from_its_gaps(tmp_path):
    r = Rig(tmp_path)
    assert r.live.announce({"record_id": UP, "artist": "Joy Division", "title": "Unknown Pleasures", "side": "A"}) is None
    r.play(UP, 1)
    (st,) = r.ev("play.started")
    assert st["announced"]["record_id"] == UP
    (end,) = r.ev("play.ended")
    assert end["status"] == "labelled"                      # nothing heard contradicted the announcement
    r.feed.events.clear()
    r.play(UP, 2)
    assert [d["track"]["title"] for d in r.ev("track.identified")] == UP_T


def test_an_announcement_during_an_unnamed_play_applies_to_it(tmp_path):
    r = Rig(tmp_path)
    b, _ = r.pcm(SEEDS[UP], 1)
    half = len(b) // 2 // (int(RATE * WIN) * 2) * (int(RATE * WIN) * 2)
    r.feed_bytes(b[:half])
    pid = r.live.announce({"record_id": UP, "side": "A"})
    assert pid == r.ev("play.started")[0]["play_id"]
    r.feed_bytes(b[half:])
    assert r.ev("play.ended")[0]["status"] == "labelled"


def test_songs_beat_an_announcement(tmp_path):
    r = labelled_first_play(tmp_path)
    r.live.announce({"record_id": ML, "side": "A"})         # said Mad Liberation, put on Unknown Pleasures
    r.play(UP, 2)
    assert r.ev("play.started")[0]["announced"]["record_id"] == ML
    assert {d["track"]["record_id"] for d in r.ev("track.identified")} == {UP}
    assert r.ev("play.ended")[0]["status"] == "labelled"


def test_an_announcement_lapses(tmp_path):
    r = Rig(tmp_path)
    r.live.announce({"record_id": UP, "side": "A"})
    r.now[0] += 2701
    r.play(UP, 1)
    assert "announced" not in r.ev("play.started")[0]
    assert r.ev("play.ended")[0]["status"] == "pending"


def test_a_restart_continues_the_same_play(tmp_path):
    first = labelled_first_play(tmp_path)
    r = Rig(tmp_path, svc=first.svc, data=tmp_path)
    b, _ = r.pcm(SEEDS[UP], 2)
    n = int(RATE * WIN) * 2
    cut = int(100 * RATE) * 2 // n * n
    r.feed_bytes(b[:cut])
    pid = r.ev("play.started")[0]["play_id"]
    r.live.suspend()
    assert (tmp_path / "resume.json").exists()
    r2 = Rig(tmp_path, svc=first.svc, data=tmp_path, now=r.now[0] + 5)
    assert "RESUMED" in " ".join(r2.logs)
    skip = int(5 * RATE) * 2 // n * n                       # the 5 s the restart missed
    r2.feed_bytes(b[cut + skip:])
    assert not r2.ev("play.started")                        # the same play carried on
    (end,) = r2.ev("play.ended")
    assert end["play_id"] == pid and end["status"] == "labelled"
    titles = [d["track"]["title"] for d in r.ev("track.identified") + r2.ev("track.identified")]
    assert titles == UP_T


def test_a_long_restart_starts_a_new_play(tmp_path):
    first = labelled_first_play(tmp_path)
    r = Rig(tmp_path, svc=first.svc, data=tmp_path)
    b, _ = r.pcm(SEEDS[UP], 2)
    r.feed_bytes(b[:int(100 * RATE) * 2 // 16000 * 16000])
    r.live.suspend()
    r2 = Rig(tmp_path, svc=first.svc, data=tmp_path, now=r.now[0] + 120)
    assert "not resuming" in " ".join(r2.logs)
    assert not (tmp_path / "resume.json").exists()


class FlakyPrints(LocalPrints):
    def __init__(self, svc, down_opens):
        super().__init__(svc)
        self.down = down_opens

    def open_play(self, *a):
        if self.down:
            self.down -= 1
            raise Unavailable("prints unreachable: connection refused")
        return super().open_play(*a)


def test_a_store_that_is_down_when_a_play_starts_loses_nothing(tmp_path):
    first = labelled_first_play(tmp_path)
    r = Rig(tmp_path, svc=first.svc, prints=FlakyPrints(first.svc, down_opens=2))
    r.play(UP, 2)
    types = [e["type"] for e in r.feed.events]
    assert types.index("play.started") < types.index("track.started")      # held events kept their order
    pid = r.ev("play.started")[0]["play_id"]
    assert all(d["play_id"] == pid for d in r.ev("track.started"))
    assert r.ev("play.ended")[0]["status"] == "labelled"
    fp = first.svc.store.one("SELECT fp_count FROM plays WHERE id = ?", (pid,))[0]
    assert fp > 0


class SwitchPrints(LocalPrints):
    """A store that goes away (add_prints / close_play / split_play Unavailable) while .down is set."""

    def __init__(self, svc, live=None):
        super().__init__(svc)
        self.down, self.live, self.lock_free = False, live, []

    def _check(self):
        if self.live is not None:                           # is the live loop's lock free while we talk to the store?
            import threading
            got = []

            def probe():
                got.append(self.live.lock.acquire(timeout=0.5))
                if got[0]:
                    self.live.lock.release()
            t = threading.Thread(target=probe)
            t.start()
            t.join()
            self.lock_free.append(got[0])
        if self.down:
            raise Unavailable("prints unreachable: connection refused")

    def add_prints(self, *a):
        self._check()
        return super().add_prints(*a)

    def close_play(self, *a):
        self._check()
        return super().close_play(*a)

    def split_play(self, *a):
        self._check()
        return super().split_play(*a)


@pytest.mark.parametrize("sync", [True, False])
def test_a_close_the_store_never_answers_is_spooled_and_sent_later(tmp_path, monkeypatch, sync):
    from needlestack.identifier import live as live_mod
    monkeypatch.setattr(live_mod, "CLOSE_GIVE_UP_S", 0.5)  # the budget, shortened: a sender thread gives up too
    first = labelled_first_play(tmp_path)
    prints = SwitchPrints(first.svc)
    r = Rig(tmp_path, svc=first.svc, prints=prints, data=tmp_path / "id")
    r.live.sync_prints = sync
    b, _ = r.pcm(SEEDS[UP], 2)

    def closer(fn):
        prints.down = True                                  # the store goes away as the side ends
        fn()
    r.live.closer = closer
    r.feed_bytes(b)
    (end,) = r.ev("play.ended")
    assert end["status"] == "pending"
    spooled = list((tmp_path / "id" / "prints-spool").glob("*.json"))
    assert len(spooled) == 1 and json.loads(spooled[0].read_text())["batches"]
    pid = end["play_id"]
    assert first.svc.store.one("SELECT status FROM plays WHERE id = ?", (pid,))[0] == "building"
    assert r.live.send_spool() == 0 and spooled[0].exists()          # still down: kept
    prints.down = False
    assert r.live.send_spool() == 1 and not spooled[0].exists()
    st, fp = first.svc.store.one("SELECT status, fp_count FROM plays WHERE id = ?", (pid,))
    assert st == "labelled" and fp > 0
    assert any("stored late from the spool" in x for x in r.logs)


def test_a_spooled_close_never_repeats_a_split(tmp_path):
    """The store split the play, then went away before the part was closed: the spool keeps the part, and the retry
    closes that part instead of splitting again (which made an empty play and left the real part building)."""
    class Flaky:
        def __init__(self):
            self.splits, self.closes, self.down = [], [], {3}

        def split_play(self, pid, at_s):
            self.splits.append((pid, at_s))
            return {"play_id": 3, "rest": pid, "fp_count": 10}

        def close_play(self, pid, body):
            if pid in self.down:
                self.down.discard(pid)
                raise Unavailable("prints unreachable: connection reset")
            self.closes.append(pid)
            return {"play_id": pid, "status": "labelled"}
    r = Rig(tmp_path, data=tmp_path / "id")
    r.live.prints = fake = Flaky()
    d = tmp_path / "id" / "prints-spool"
    d.mkdir(parents=True)
    cut = {"t": 120.0, "record_id": UP, "side": "A", "how": "local", "marks": []}
    (d / "2.json").write_text(json.dumps({"play_id": 2, "body": {"duration_s": 300.0, "marks": []}, "cuts": [cut],
                                          "rejoin": None, "rejoin_with": [], "batches": []}))
    assert r.live.send_spool() == 0
    assert json.loads((d / "2.json").read_text())["cuts"][0]["part"] == 3      # the part, kept as soon as it was made
    assert r.live.send_spool() == 1 and not (d / "2.json").exists()
    assert fake.splits == [(2, 120.0)] and fake.closes == [3, 2]


def test_suspend_sends_prints_outside_the_lock_and_keeps_what_the_store_missed(tmp_path):
    first = labelled_first_play(tmp_path)
    prints = SwitchPrints(first.svc)
    r = Rig(tmp_path, svc=first.svc, prints=prints, data=tmp_path)
    prints.live = r.live
    b, _ = r.pcm(SEEDS[UP], 2)
    n = int(RATE * WIN) * 2
    cut = int(100 * RATE) * 2 // n * n
    r.feed_bytes(b[:cut])
    pid = r.ev("play.started")[0]["play_id"]
    prints.down = True
    prints.lock_free.clear()
    assert r.live.play.building.pending                   # prints heard but not yet in a batch
    r.live.suspend()
    assert prints.lock_free and all(prints.lock_free)     # the store was called with live.lock free
    saved = json.loads((tmp_path / "resume.json").read_text())
    assert saved["unsent"] and saved["play_id"] == pid
    before = first.svc.store.one("SELECT fp_count FROM plays WHERE id = ?", (pid,))[0]
    prints.down, prints.live = False, None
    r2 = Rig(tmp_path, svc=first.svc, prints=prints, data=tmp_path, now=r.now[0] + 5)
    assert "RESUMED" in " ".join(r2.logs)
    after = first.svc.store.one("SELECT fp_count FROM plays WHERE id = ?", (pid,))[0]
    assert after > before                                  # the batch kept at shutdown went first


class FakeShazam:
    """Answers from the side's ground truth: what's playing at the end of the clip, and the clip's offset."""
    name = "shazam"
    clip_s = 12
    offsets = True

    def __init__(self, rig, truth, titles, artist, album, stray=None):
        self.rig, self.truth, self.titles, self.artist, self.album, self.calls = rig, truth, titles, artist, album, []
        self.stray = dict(stray or {})                      # call number -> (artist, title): a wrong answer

    def identify(self, pcm, rate):
        t_end = self.rig.live.t                             # the clip ends now (on the audio's clock)
        self.calls.append(round(t_end, 1))
        if len(self.calls) in self.stray:
            a, t = self.stray[len(self.calls)]
            return {"title": t, "artist": a, "album": "Some Other Album", "key": f"k-{t}", "offset": 1.0}
        return playing(self.truth, t_end, len(pcm) / 2 / rate, lambda i: (self.titles[i], self.artist, self.album))


def playing(truth, t_end, clip_s, name):
    """Like a real recognizer: the song playing near the clip's end, and where in it the clip starts."""
    for i, s in enumerate(x for x in truth if x["kind"] == "song"):
        if s["start_s"] <= t_end - 2 <= s["end_s"]:
            title, artist, album = name(i)
            return {"title": title, "artist": artist, "album": album, "key": f"k{i}",
                    "offset": max(0.0, t_end - clip_s - s["start_s"])}
    return None


def recognizer_rig(tmp_path, rid=UP, stray=None, **kw):
    r = Rig(tmp_path, **kw)
    b, truth = r.pcm(SEEDS[rid], 1)
    titles, artist, album = (UP_T, "Joy Division", "Unknown Pleasures") if rid == UP else \
        (ML_T, "GRiZ", "Mad Liberation")
    fake = FakeShazam(r, truth, titles, artist, album, stray)
    r.live.recognizers = [fake]
    r.live.matcher_cfg = {"recognizers": ["shazam"]}
    r.live._reset_side()
    r.live._new_track(0.0)
    return r, b, fake


def test_a_recognizer_names_a_first_play_and_the_length_schedule_saves_calls(tmp_path):
    r, b, fake = recognizer_rig(tmp_path)
    r.feed_bytes(b)
    named = r.ev("track.identified")
    assert [d["track"]["title"] for d in named] == UP_T
    assert all(d["method"] == "recognizer" and d["recognizer"] == "shazam" for d in named)
    assert named[-1]["track"]["record_id"] == UP
    assert r.ev("play.ended")[0]["status"] == "labelled"
    assert len(fake.calls) <= 2 * len(UP_T), fake.calls      # ~one call per track, not every RECHECK + ID_AT


def test_a_song_on_none_of_your_records_gets_a_second_opinion(tmp_path):
    r, b, fake = recognizer_rig(tmp_path, stray={1: ("Otis Redding", "The Happy Song (Dum-Dum)")})
    r.feed_bytes(b)
    titles = [d["track"]["title"] for d in r.ev("track.identified")]
    assert "The Happy Song (Dum-Dum)" not in titles and titles[0] == UP_T[0]
    assert any("held for a re-check" in x for x in r.logs)


def test_a_record_change_on_one_play_splits_it(tmp_path):
    cat = CATALOG
    r = Rig(tmp_path, catalog=cat)
    side = synth.Side([synth.LeadIn()] + _songs(SEEDS[UP][:3]) + [synth.Gap(5)] + _songs(SEEDS[ML]) + [synth.RunOut()],
                      play_seed=1)
    pcm, truth = synth.render(side, sr=RATE)
    pcm = np.concatenate([pcm, np.zeros(RATE * 15, np.float32)])
    b = (pcm * 32767).astype("<i2").tobytes()
    titles = UP_T[:3] + ML_T

    class Two(FakeShazam):
        def identify(self, pcm_, rate):
            return playing(truth, self.rig.live.t, len(pcm_) / 2 / rate,
                           lambda i: (titles[i], "Joy Division" if i < 3 else "GRiZ", None))
    r.live.recognizers = [Two(r, truth, titles, "", "")]
    r.live.matcher_cfg = {"recognizers": ["shazam"]}
    r.live._reset_side()
    r.feed_bytes(b)
    assert len(r.ev("play.started")) == 1                  # a 5 s pause doesn't end a side
    assert any("split at" in x for x in r.logs)
    rows = r.svc.store.c.execute("SELECT t.id, s.record_id, t.duration_s FROM plays t JOIN sides s ON s.id = t.side_id "
                                 "ORDER BY t.id").fetchall()
    # the play keeps the record playing at its end; the part before the cut becomes a play of its own
    assert [tuple(x)[1:] for x in rows] == [(ML, 259.0), (UP, 134.0)]
    assert r.ev("play.ended")[0]["status"] == "labelled"


def _songs(seeds):
    out = []
    for i, s in enumerate(seeds):
        out += ([synth.Gap(2.5)] if i else []) + [synth.Song(s, SONG_S)]
    return out


def test_too_short_a_play_is_rejected(tmp_path):
    r = Rig(tmp_path)
    side = synth.Side([synth.Song(7, 12.0), synth.RunOut()], play_seed=1)
    pcm, _ = synth.render(side, sr=RATE)
    b = (np.concatenate([pcm, np.zeros(RATE * 15, np.float32)]) * 32767).astype("<i2").tobytes()
    r.feed_bytes(b)
    assert r.ev("play.ended")[0]["status"] == "rejected"


def test_stream_changed_follows_music(tmp_path):
    r = Rig(tmp_path)
    r.play(UP, 1, tail_s=310)
    assert [d["live"] for d in r.ev("stream.changed")] == [True, False]


# ---------- outbox ----------
def test_the_outbox_keeps_events_until_web_api_takes_them(tmp_path):
    sent, up = [], [False]

    def send(ev):
        if not up[0]:
            raise OSError("connection refused")
        sent.append(ev)
    ob = Outbox(tmp_path / "o.sqlite3", send=send, max_n=100)
    for i in range(5):
        ob.emit("track.started", {"play_id": 1, "index": i, "offset_s": float(i)}, 1.8e9 + i)
    assert ob.flush() == 0 and ob.depth() == 5 and ob.error
    up[0] = True
    assert ob.flush() == 5 and ob.depth() == 0
    assert [e["data"]["index"] for e in sent] == [0, 1, 2, 3, 4]


def test_the_shutdown_flush_never_resends_what_the_background_flush_is_sending(tmp_path):
    """SIGTERM: the main thread's last flush runs while the background one is mid-send. Each event goes once."""
    import threading
    sent, inside, go = [], threading.Event(), threading.Event()

    def send(ev):
        if ev["data"]["index"] == 0 and not inside.is_set():
            inside.set()
            go.wait(5)                                       # web-api is slow to answer the first one
        sent.append(ev["data"]["index"])
    ob = Outbox(tmp_path / "o.sqlite3", send=send, max_n=100)
    for i in range(3):
        ob.emit("track.started", {"play_id": 1, "index": i, "offset_s": float(i)}, 1.8e9 + i)
    bg = threading.Thread(target=ob.flush)
    bg.start()
    assert inside.wait(5)
    last = threading.Thread(target=ob.flush)                 # the shutdown's flush
    last.start()
    last.join(0.3)
    go.set()
    bg.join(5)
    last.join(5)
    assert sent == [0, 1, 2] and ob.depth() == 0


def test_the_outbox_drops_the_oldest_beyond_its_cap_and_refuses_bad_events(tmp_path):
    logs = []
    ob = Outbox(tmp_path / "o.sqlite3", max_n=100, log=logs.append)
    for i in range(130):
        ob.emit("track.started", {"play_id": 1, "index": i, "offset_s": 0.0}, 1.8e9)
    assert ob.depth() == 100
    assert ob.emit("track.started", {"play_id": 1}, 1.8e9) is None and logs


# ---------- groove ----------
def _loop(seconds, rev_s=1.8, seed=3):
    pcm, _ = synth.render(synth.Side([synth.Song(seed, rev_s)], play_seed=1), sr=RATE)
    reps = int(seconds / rev_s) + 1
    x = np.tile(pcm, reps)[:int(seconds * RATE)]
    x = x + np.random.default_rng(1).standard_normal(len(x)).astype(np.float32) * 0.002
    return (x * 32767).astype("<i2").tobytes()


def test_a_locked_groove_repeats_and_music_does_not():
    assert groove.score(_loop(12)) >= groove.THRESHOLD
    pcm, _ = synth.render(synth.Side([synth.Song(5, 12)], play_seed=1), sr=RATE)
    assert groove.score((pcm * 32767).astype("<i2").tobytes()) < groove.RELEASE


def test_the_groove_watch_fires_once_and_clears():
    seen = []
    w = groove.GrooveWatch(lambda s: seen.append(("lock", s)), lambda: seen.append(("clear",)), lambda fn, *a: fn(*a))
    b = _loop(30)
    n = int(RATE * WIN) * 2
    for i in range(0, len(b) - n + 1, n):
        w.feed(b[i:i + n])
    assert [x[0] for x in seen] == ["lock"]
    w.reset()
    assert [x[0] for x in seen] == ["lock", "clear"]


# ---------- recognizer plugin ----------
def test_shazam_answers_are_parsed():
    r = {"matches": [{"offset": 41.2}], "track": {"title": "Disorder", "subtitle": "Joy Division", "key": "123",
         "isrc": "GBAAA0000001", "images": {"coverart": "https://example.invalid/c.jpg"},
         "sections": [{"metadata": [{"title": "Album", "text": "Unknown Pleasures"}]}]}}
    got = parse_shazam(r)
    assert got == {"title": "Disorder", "artist": "Joy Division", "album": "Unknown Pleasures", "key": "123",
                   "isrc": "GBAAA0000001", "image": "https://example.invalid/c.jpg", "url": None, "offset": 41.2}
    assert parse_shazam({"matches": []}) is None


# ---------- HTTP ----------
@pytest.fixture
def http(tmp_path):
    r = Rig(tmp_path)
    srv = server.serve(r.live, "127.0.0.1:0", token="t0k", catalog=lambda: CATALOG)
    import threading
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield r, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def _call(url, method="GET", body=None, token=None):
    h = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})}
    req = urllib.request.Request(url, method=method, headers=h, data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_get_state_matches_the_contract(http):
    r, base = http
    code, st = _call(base + "/state")
    assert code == 200 and not st["playing"]
    vc.validate("api#/$defs/identifier_state", st)
    b, _ = r.pcm(SEEDS[UP], 1)
    r.feed_bytes(b, upto=int(20 * RATE) * 2)
    code, st = _call(base + "/state")
    vc.validate("api#/$defs/identifier_state", st)
    assert st["playing"] and st["play_id"] >= 1 and st["track_index"] == 0


def test_announce_needs_the_token_and_a_catalog_record(http):
    r, base = http
    assert _call(base + "/announce", "POST", {"record_id": UP})[0] == 401
    assert _call(base + "/announce", "POST", {"record_id": "rg:nope"}, "t0k")[0] == 404
    assert _call(base + "/announce", "POST", {"ref": "mb:abc"}, "t0k")[0] == 422
    code, out = _call(base + "/announce", "POST", {"artist": "joy division", "title": "Unknown Pleasures",
                                                   "side": "A"}, "t0k")
    assert code == 200
    vc.validate("api#/$defs/announced", out)
    assert out == {"accepted": True, "play_id": None,
                   "record": {"record_id": UP, "artist": "Joy Division", "title": "Unknown Pleasures", "side": "A"}}


def test_component_status(http):
    r, base = http
    code, st = _call(base + "/component/status")
    assert code == 200 and st["component"] == "identifier" and st["active"]["state"] == "green"
    assert any(d["label"] == "mode" for d in st["details"])


# ---------- staging soak ----------
def test_compare_pairs_a_staging_play_with_the_real_one(tmp_path):
    from needlestack.identifier import compare
    first = labelled_first_play(tmp_path)
    t0 = first.now[0] + 100
    real = Rig(tmp_path, svc=first.svc, now=t0)
    real.play(UP, 2)
    feed = JsonlFeed(tmp_path / "staging.jsonl")
    sh = Rig(tmp_path, svc=first.svc, mode="staging", feed=feed, data=tmp_path, now=t0)
    sh.play(UP, 2)
    lone = Rig(tmp_path, svc=first.svc, mode="staging", feed=feed, data=tmp_path, now=t0 + 3600)
    lone.play(UP, 3)                                       # a play the real identifier never heard
    real_evs = [{**e, "seq": i + 1} for i, e in enumerate(real.feed.events)]
    staging_evs = [json.loads(x) for x in (tmp_path / "staging.jsonl").read_text().splitlines()]
    res = compare.compare(staging_evs, real_evs)
    assert res["summary"] == {"staging_plays": 2, "paired": 1, "titles_agree": 1, "record_agrees": 1,
                              "records_compared": 1, "status_agrees": 1, "staging_only": 1, "real_only": 0,
                              "rejected": {"staging": 0, "real": 0}}
    assert res["plays"][0]["staging_latency"] == res["plays"][0]["real_latency"]
    out = __import__("io").StringIO()
    (tmp_path / "real.jsonl").write_text("".join(json.dumps(e) + "\n" for e in real_evs))
    assert compare.main(["--staging", str(tmp_path / "staging.jsonl"), "--feed", str(tmp_path / "real.jsonl")], out) == 0
    assert out.getvalue().startswith("2 staging plays, 1 paired: titles agree 1")


# ---------- Olaf (only where it's built: NEEDLESTACK_OLAF_DIR) ----------
def test_olaf_engine_prints_repeatably():
    import os
    d = os.environ.get("NEEDLESTACK_OLAF_DIR")
    if not d:
        pytest.skip("NEEDLESTACK_OLAF_DIR not set (build Olaf: python -m needlestack.identifier.olaf_build)")
    from needlestack.identifier.engine import OlafEngine, olaf_version
    from needlestack.prints.index import fp_hash
    out = []
    for play_seed in (1, 2):
        pcm, _ = synth.render(synth.Side([synth.Song(1, 20)], play_seed=play_seed), sr=RATE)
        e = OlafEngine(d)
        b = (pcm * 32767).astype("<i2").tobytes()
        raws = []
        for i in range(0, len(b) - 16000 + 1, 16000):
            raws += e.feed(b[i:i + 16000])
        e.close()
        assert raws and all(len(r) == 6 and 0 <= r[0] <= r[2] <= r[4] for r in raws)
        out.append({fp_hash(*r) for r in raws})
    assert len(out[0] & out[1]) / len(out[0]) >= 0.25
    assert olaf_version(d).endswith("-eps2")


def test_compare_missing_staging_file_is_empty(tmp_path):
    from needlestack.identifier.compare import read_events
    assert read_events(str(tmp_path / "nope.jsonl")) == []


def test_a_quiet_passage_inside_a_song_is_not_a_new_track(tmp_path):
    r = labelled_first_play(tmp_path)
    b, truth = r.pcm(SEEDS[UP], 2)
    song3 = [x for x in truth if x["kind"] == "song"][2]
    at = int((song3["start_s"] + 25) * RATE) * 2            # 2 s of quiet 25 s into Candidate, after it's named
    b = b[:at] + bytes(int(2 * RATE) * 2) + b[at + int(2 * RATE) * 2:]
    r.feed_bytes(b)
    assert [d["track"]["title"] for d in r.ev("track.identified")] == UP_T
    assert [d["index"] for d in r.ev("track.started")] == [0, 1, 2, 3, 4]
    assert [d["index"] for d in r.ev("track.identified")] == [0, 1, 2, 3, 4]
    assert any("quiet passage" in x for x in r.logs)
    starts = {d["index"]: d["offset_s"] for d in r.ev("track.started")}
    songs = [x for x in truth if x["kind"] == "song"]
    assert all(abs(starts[i] - (songs[i]["start_s"] - songs[0]["start_s"])) < 3 for i in range(1, 5)), starts


def test_an_unnamed_break_is_announced_after_the_hold(tmp_path):
    r = Rig(tmp_path)
    r.live.cfg["hold_start_s"] = 5
    b, truth = r.pcm(SEEDS[UP], 1)
    second = [x for x in truth if x["kind"] == "song"][1]
    upto = int((second["start_s"] + 8) * RATE) * 2          # 8 s into the second song: past the hold, before the next break
    r.feed_bytes(b, upto=upto)
    assert [d["index"] for d in r.ev("track.started")] == [0, 1]


def test_compare_reads_a_feed_without_statuses_labelled_by_another_source():
    """A real feed mirrored from elsewhere: plays without a status or record ids, labelled later by another
    source; a run-out blip; and a staging that split a song on a quiet passage."""
    from needlestack.identifier import compare

    def ev(ts, typ, src, **d):
        return {"v": 1, "ts": f"2026-12-24T07:{ts}Z", "type": typ, "source": src, "data": d}
    R, S, rid = "mirror", "identifier", "rg:6f9f6899-0000-4000-8000-000000000001"
    tr = lambda title, **k: {"title": title, **k}                                       # noqa: E731
    real = [ev("11:51", "play.started", R, play_id=267),
            ev("12:25", "track.identified", R, play_id=267, index=0, track=tr("Angel"), method="recognizer"),
            ev("18:34", "track.started", R, play_id=267, index=1, offset_s=402.9),
            ev("18:34", "track.identified", R, play_id=267, index=1, track=tr("Risingson"), method="recognizer"),
            ev("28:30", "play.ended", R, play_id=267, duration_s=998.5, quality="clean"),
            ev("28:30", "play.started", R, play_id=268),
            ev("28:40", "play.ended", R, play_id=268, duration_s=10.1, quality="clean"),
            ev("29:23", "play.labelled", "prints", play_id=267, record_id=rid, side="A")]
    staging = [ev("11:49", "play.started", S, play_id=1),
              ev("11:49", "track.started", S, play_id=1, index=0, offset_s=0.0),
              ev("13:17", "track.identified", S, play_id=1, index=0, track=tr("Angel", record_id=rid), method="local"),
              ev("18:18", "track.started", S, play_id=1, index=1, offset_s=389.5),
              ev("18:37", "track.identified", S, play_id=1, index=1, track=tr("Risingson", record_id=rid),
                 method="local"),
              ev("20:30", "track.started", S, play_id=1, index=2, offset_s=521.5),
              ev("20:41", "track.identified", S, play_id=1, index=2, track=tr("Risingson", record_id=rid),
                 method="local"),
              ev("28:14", "play.ended", S, play_id=1, duration_s=984.5, quality="clean", status="labelled"),
              ev("28:27", "play.started", S, play_id=2),
              ev("28:28", "play.ended", S, play_id=2, duration_s=0.5, quality="partial", status="rejected")]
    s = compare.compare(staging, real)["summary"]
    assert s == {"staging_plays": 1, "paired": 1, "titles_agree": 1, "record_agrees": 1, "records_compared": 1,
                 "status_agrees": 1, "staging_only": 0, "real_only": 0, "rejected": {"staging": 1, "real": 1}}


def _quiet(b, at_s, secs=2.0):
    i, n = int(at_s * RATE) * 2, int(secs * RATE) * 2
    return b[:i] + bytes(n) + b[i + n:]


def test_two_quiet_passages_before_the_name_still_fold(tmp_path):
    r = labelled_first_play(tmp_path)
    b, truth = r.pcm(SEEDS[UP], 2)
    s3 = [x for x in truth if x["kind"] == "song"][2]["start_s"]
    b = _quiet(_quiet(b, s3 + 16), s3 + 21)                 # the second break comes before the first is named
    r.feed_bytes(b)
    assert [d["track"]["title"] for d in r.ev("track.identified")] == UP_T
    assert [d["index"] for d in r.ev("track.started")] == [0, 1, 2, 3, 4]
    assert any("quiet passage at" in x and "," in x for x in r.logs), r.logs


def test_a_new_track_after_two_breaks_starts_at_the_nearer_one(tmp_path):
    r = labelled_first_play(tmp_path)
    b, truth = r.pcm(SEEDS[UP], 2)
    songs = [x for x in truth if x["kind"] == "song"]
    b = _quiet(b, songs[1]["start_s"] + 34)                 # a quiet passage late in track 2, then the real gap
    r.feed_bytes(b)
    assert [d["track"]["title"] for d in r.ev("track.identified")] == UP_T
    starts = {d["index"]: d["offset_s"] for d in r.ev("track.started")}
    assert sorted(starts) == [0, 1, 2, 3, 4]
    assert abs(starts[2] - (songs[2]["start_s"] - songs[0]["start_s"])) < 3, starts


class CannedPrints(LocalPrints):
    """Real store for plays; lookups answer from a script first (thin / none), then the real library."""
    def __init__(self, svc, script, cost_s=0.0, clock=None):
        super().__init__(svc)
        self.script, self.cost_s, self.calls = list(script), cost_s, []
        self.clock = clock

    def query(self, prints, record_id=None, exclude_play=None, learn=True, min_rare=None):
        self.calls.append(self.clock() if self.clock else None)
        self.cuts = getattr(self, "cuts", []) + [min_rare]
        if self.script:
            kind = self.script.pop(0)
            if self.cost_s:
                import needlestack.identifier.live as lm
                lm.time.off += self.cost_s
            if kind == "thin":
                return {"thin": True, "match": None}
            if kind == "sparse":                         # thin at 40, let in by a narrowed cutoff, names nothing
                if not min_rare:
                    return {"thin": True, "match": None, "rare": 20}
                return {"thin": False, "match": None, "rare": 20}
            return {"thin": False, "match": {"score": 3, "second": 3, "confident": False, "track": None}}
        return super().query(prints, record_id=record_id, exclude_play=exclude_play, learn=learn)


def test_thin_answers_at_a_quiet_start_do_not_back_off(tmp_path):
    first = labelled_first_play(tmp_path)
    r = Rig(tmp_path, svc=first.svc, prints=CannedPrints(first.svc, ["thin"] * 5))
    r.play(UP, 2)
    named = r.ev("track.identified")
    assert named[0]["track"]["title"] == UP_T[0]
    t_named = [x["t"] for x in r.live.idlog if x["result"] == UP_T[0]][0]
    assert t_named < 6 + 5 * 2.5 + 2 * 5 + 1, t_named         # thin retries at 2.5 s, no 30 s backoff


def test_a_long_thin_intro_keeps_retrying(tmp_path):
    first = labelled_first_play(tmp_path)
    r = Rig(tmp_path, svc=first.svc, prints=CannedPrints(first.svc, ["thin"] * 14))
    r.play(UP, 2)
    named = r.ev("track.identified")
    assert named and named[0]["track"]["title"] == UP_T[0]
    thin_t = [x["t"] for x in r.live.idlog if x["result"] == "thin"]
    assert len(thin_t) == 14 and max(b - a for a, b in zip(thin_t, thin_t[1:])) < 5   # no 30 s wait after 12


def test_a_quiet_intro_narrows_the_cutoff_and_keeps_it_for_the_track(tmp_path):
    first = labelled_first_play(tmp_path)
    pr = CannedPrints(first.svc, ["thin"] * 3 + ["sparse"] * 4)
    r = Rig(tmp_path, svc=first.svc, prints=pr)
    r.play(UP, 2)
    assert r.ev("track.identified")[0]["track"]["title"] == UP_T[0]
    assert pr.cuts[:8] == [None, 35, 30, 25, 20, 15, 15, 15]     # narrowed by 5 a thin answer, floor 15, never reset
    assert [x["result"] for x in r.live.idlog[:7]] == ["thin"] * 7      # let in by the cutoff, named nothing: thin


def test_narrowing_off_keeps_the_stores_cutoff(tmp_path):
    first = labelled_first_play(tmp_path)
    pr = CannedPrints(first.svc, ["thin"] * 4)
    r = Rig(tmp_path, svc=first.svc, prints=pr)
    r.live.cfg["local_rare_step"] = 0
    r.play(UP, 2)
    assert set(pr.cuts) == {None}


def test_a_miss_backs_off_by_its_own_cost(tmp_path, monkeypatch):
    import time as _time
    import needlestack.identifier.live as lm

    class Clock:
        off = 0.0
        def monotonic(self):
            return _time.monotonic() + self.off
        def __getattr__(self, k):
            return getattr(_time, k)
    monkeypatch.setattr(lm, "time", Clock())
    first = labelled_first_play(tmp_path)
    for cost, expect in ((0.0, [3, 3]), (2.0, [3, 19])):   # first miss free, then 3 + 4 x 2 s x misses (track 1: 40 s)
        pr = CannedPrints(first.svc, ["none"] * 3, cost_s=cost)
        r = Rig(tmp_path, svc=first.svc, prints=pr)
        r.live.cfg["local_give_up_s"] = 0
        pr.clock = lambda r=r: r.live.t
        r.play(UP, 2)
        waits = [round(b - a) for a, b in zip(pr.calls, pr.calls[1:])][:2]
        assert waits == expect, (cost, waits)
    pr = CannedPrints(first.svc, ["none"] * 3, cost_s=2.0)
    r = Rig(tmp_path, svc=first.svc, prints=pr)
    r.live.cfg.update(local_give_up_s=0, local_free_misses=0)                # the old rule: back off from the first
    pr.clock = lambda r=r: r.live.t
    r.play(UP, 2)
    assert [round(b - a) for a, b in zip(pr.calls, pr.calls[1:])][:2] == [11, 19]


def test_local_only_gives_up_on_a_track_after_misses_then_tries_the_next(tmp_path):
    first = labelled_first_play(tmp_path)
    r = Rig(tmp_path, svc=first.svc, prints=CannedPrints(first.svc, ["none"] * 7))
    r.live.cfg["local_give_up_s"] = 20
    r.play(UP, 2)
    assert any("local lookups stopped for the track" in x for x in r.logs), r.logs
    titles = [d["track"]["title"] for d in r.ev("track.identified")]
    assert UP_T[0] not in titles and titles == UP_T[1:]      # gave up on track 1; named the rest


def test_print_traces_are_off_by_default(tmp_path):
    (tmp_path / "id").mkdir()
    r = Rig(tmp_path, mode="staging", data=tmp_path / "id")
    r.play(UP, 1)
    assert not (tmp_path / "id" / "traces").exists()


def test_a_print_trace_keeps_levels_and_raw_prints_and_no_audio(tmp_path):
    from needlestack.identifier.trace import read
    (tmp_path / "id").mkdir()
    r = Rig(tmp_path, mode="staging", data=tmp_path / "id")
    r.live.cfg["traces"] = True
    r.play(UP, 1)
    assert all(w.wait(5) for w in r.live.trace_writers)
    files = sorted((tmp_path / "id" / "traces").glob("*.jsonl.gz"))
    assert len(files) == 1
    header, rows, end = read(files[0])
    assert header["engine"] == ENGINE and header["win"] == 0.5 and header["key"].startswith("ns-")
    assert header["scope"] == "play"
    wins = [x for x in rows if "db" in x]
    started = r.ev("play.started")[0]
    ended = r.ev("play.ended")[0]
    assert abs(len(wins) * 0.5 - end["closed"]) <= 1.0          # one line a window, through the side-end wait
    assert end["closed"] - end["t"] >= 9 and abs(end["t"] - ended["duration_s"]) < 1
    prints = [p for x in wins for p in x.get("p", [])]
    assert prints and all(len(p) == 6 and all(isinstance(v, int) for v in p) for p in prints)
    assert [x["t"] for x in wins] == sorted(x["t"] for x in wins)
    assert files[0].stat().st_size < 2_000_000 and started


def test_a_print_trace_goes_where_traces_dir_says(tmp_path):
    (tmp_path / "id").mkdir()
    r = Rig(tmp_path, mode="staging", data=tmp_path / "id")
    r.live.cfg.update(traces=True, traces_dir=str(tmp_path / "elsewhere"))
    r.play(UP, 1)
    assert all(w.wait(5) for w in r.live.trace_writers)
    assert len(list((tmp_path / "elsewhere").glob("*.jsonl.gz"))) == 1


# ---------- decision 82: a quiet passage isn't the side's end ----------
def _two_parts(r, first, second, quiet_s=25.0):
    b1, _ = r.pcm(first, 2, tail_s=quiet_s)               # longer than the side-over wait (20 s, more on the side)
    b2, _ = r.pcm(second, 3)
    r.feed_bytes(b1 + b2)


def test_the_next_songs_of_the_side_after_a_long_quiet_join_the_play_before(tmp_path):
    r = labelled_first_play(tmp_path)
    _two_parts(r, range(1, 4), range(4, 6))
    ends = r.ev("play.ended")
    assert len(ends) == 2                                 # the identifier did take it for two plays...
    a, b = ends[0]["play_id"], ends[1]["play_id"]
    named = [d for d in r.ev("track.identified") if d["play_id"] == b]
    assert named and all(d.get("continues") == a for d in named)     # ...and said at once that b goes on from a
    for ev in r.feed.events:
        assert not vc.errors("api#/$defs/event_in", ev), ev
    idx = r.svc.store.archive_index()["takes"]
    assert idx[str(b)]["status"] == "joined" and idx[str(b)]["into"] == str(a)
    assert idx[str(a)]["record_id"] == UP and idx[str(a)]["side"] == "A"
    plays = r.svc.store.list_plays(record_id=UP)["plays"]
    titles = [t.get("title") for t in next(p for p in plays if p["play_id"] == a)["tracks"]]
    assert titles == UP_T                                  # one play of the whole side


def test_a_replay_of_the_side_after_a_quiet_is_a_play_of_its_own(tmp_path):
    r = labelled_first_play(tmp_path)
    _two_parts(r, range(1, 4), range(1, 3))
    a, b = (e["play_id"] for e in r.ev("play.ended"))
    assert not any(d.get("continues") for d in r.ev("track.identified"))
    assert r.svc.store.archive_index()["takes"][str(b)]["status"] != "joined"


def test_another_record_after_a_quiet_is_a_play_of_its_own(tmp_path):
    r = labelled_first_play(tmp_path)
    b1, _ = r.pcm(range(1, 4), 2, tail_s=25.0)
    r.feed_bytes(b1)
    r.play(ML, 1)                                          # Mad Liberation isn't in the library: no name, no join
    assert not any(d.get("continues") for d in r.ev("track.identified"))


def test_a_long_quiet_is_the_side_s_end(tmp_path):
    r = labelled_first_play(tmp_path)
    _two_parts(r, range(1, 4), range(4, 6), quiet_s=120.0)        # past rejoin_s (90 s)
    assert not any(d.get("continues") for d in r.ev("track.identified"))


def test_an_unnamed_piece_between_parts_of_a_side_joins_them_too(tmp_path):
    r = labelled_first_play(tmp_path)
    b1, _ = r.pcm(range(1, 3), 2, tail_s=25.0)
    frag, _ = r.pcm(range(3, 4), 4, tail_s=0.0)
    frag = frag[: int(RATE * 8) * 2] + bytes(int(RATE * 25) * 2)      # 8 s of music nothing names, then quiet
    b3, _ = r.pcm(range(4, 6), 3)
    r.feed_bytes(b1 + frag + b3)
    ends = r.ev("play.ended")
    assert len(ends) == 3
    a, mid, c = (e["play_id"] for e in ends)
    assert ends[1]["status"] == "pending"                  # kept (not "too short") while the side may go on
    idx = r.svc.store.archive_index()["takes"]
    assert idx[str(mid)]["status"] == "joined" and idx[str(c)]["status"] == "joined"
    assert idx[str(mid)]["into"] == idx[str(c)]["into"] == str(a)


def test_the_same_song_going_on_after_a_quiet_joins(tmp_path):
    r = labelled_first_play(tmp_path)
    _two_parts(r, range(1, 4), range(3, 6))
    a, b = (e["play_id"] for e in r.ev("play.ended"))
    idx = r.svc.store.archive_index()["takes"]
    assert idx[str(b)]["status"] == "joined" and idx[str(b)]["into"] == str(a)


def test_after_the_side_s_last_song_a_short_piece_is_noise(tmp_path):
    r = labelled_first_play(tmp_path)
    b1, _ = r.pcm(range(1, 6), 2, tail_s=25.0)              # the whole side: nothing more to come
    frag = b1[int(RATE * 30) * 2: int(RATE * 38) * 2] + bytes(int(RATE * 25) * 2)
    r.feed_bytes(b1 + frag)
    ends = r.ev("play.ended")
    assert ends[-1]["status"] == "rejected"
