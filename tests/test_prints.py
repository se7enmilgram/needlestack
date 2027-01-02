"""The fingerprint store (decision 65): lifecycle, lookups, labelling, superseding, detaching, the schema stamp, and
the HTTP operations against the contract. Synthetic prints only: seeded random peak triples per synthetic song."""
import json
import random
import sqlite3
import threading
import urllib.error
import urllib.request

import pytest

import needlestack.contracts as vc
from needlestack.prints import server
from needlestack.prints.index import STEP_S
from needlestack.prints.service import PrintsService
from needlestack.prints.store import PrintStore, Refused

RID = "rg:c03aba2b-48ad-384b-b48a-de669eeffde7"
LENS = [15.2, 127.8, 144.4, 185.3, 27.9, 305.4]
TITLES = ["Intro", "Waiting for the Bus", "Blister in the Sun", "Gone Daddy Gone", "Gordon’s Message", "Gimme the Car"]
REC = {"id": RID, "artist": "Violent Femmes", "title": "Add It Up (1981–1993)",
       "tracks": [{"n": f"A{i + 1}", "title": t, "len": L} for i, (t, L) in enumerate(zip(TITLES, LENS))]
       + [{"n": "B1", "title": "Country Death Song", "len": 270.0}]}
ENG = {"name": "olaf", "version": "1.0"}
PER_S = 6                                              # prints per second (the real engine: ~30)


def song(seed, secs):
    """Synthetic prints of one song, t in steps from the song's start."""
    r = random.Random(seed)
    out = []
    for i in range(int(secs * PER_S)):
        t = int(i / PER_S / STEP_S) + r.randrange(3)
        f = [r.randrange(20, 240)]
        while len(f) < 3:
            g = r.randrange(20, 240)
            if all(abs(g - x) >= 6 for x in f):
                f.append(g)
        out.append([t, f[0], t + r.randrange(2, 20), f[1], t + r.randrange(20, 50), f[2]])
    return out


def side_a(speed=0.0):
    """Side A as one play: each song's prints at its offset (and at a turntable speed)."""
    out, t0 = [], 0.0
    for i, L in enumerate(LENS):
        base = int(t0 / STEP_S)
        for p in song(100 + i, L):
            k = 1 + speed
            out.append([int((base + p[0]) / k), round(p[1] * k), int((base + p[2]) / k), round(p[3] * k),
                        int((base + p[4]) / k), round(p[5] * k)])
        t0 += L
    return out


def marks(names=True):
    out, t0 = [], 0.0
    for t, L in zip(TITLES, LENS):
        out.append({"start_t": round(t0, 2), "source": "gap", **({"title": t} if names else {})})
        t0 += L
    return out


def clip(prints, t_from, secs):
    lo, hi = int(t_from / STEP_S), int((t_from + secs) / STEP_S)
    return [[p[0] - lo, p[1], p[2] - lo, p[3], p[4] - lo, p[5]] for p in prints if lo <= p[0] < hi]


@pytest.fixture
def store(tmp_path):
    return PrintStore(tmp_path / "p.sqlite3", keep=3)


_T = [1_700_000_000.0]


def stored_play(st, key, prints=None, record=REC, mk=None, batch=4000, duration=None):
    _T[0] += 3600
    pid = st.open_play(key, _T[0], ENG)["play_id"]
    prints = side_a() if prints is None else prints
    for seq, i in enumerate(range(0, len(prints), batch)):
        st.add_prints(pid, seq, prints[i:i + batch])
    return pid, st.close_play(pid, duration or sum(LENS), marks() if mk is None else mk, record)


def events(st):
    return [ev for _, ev in st.outbox_peek(1000)]


def test_open_is_idempotent_and_batches_are_numbered(store):
    a = store.open_play("deck1-1", 1.0, ENG)
    assert a == {"play_id": a["play_id"], "created": True, "fp_count": 0, "next_seq": 0}
    pid = a["play_id"]
    b = song(1, 10)
    assert store.add_prints(pid, 0, b)["next_seq"] == 1
    assert store.add_prints(pid, 0, b)["fp_count"] == len(b)             # a retry is acknowledged, not added twice
    with pytest.raises(Refused) as e:
        store.add_prints(pid, 2, b)
    assert e.value.code == 409 and "batch 1" in str(e.value)
    again = store.open_play("deck1-1", 1.0, ENG)
    assert (again["play_id"], again["created"], again["next_seq"]) == (pid, False, 1)


def test_one_engine_per_store(store):
    store.open_play("a", 1.0, ENG)
    for eng in ({"name": "olaf", "version": "2.0"}, {"name": "other", "version": "1.0"}):
        with pytest.raises(Refused) as e:
            store.open_play("b", 1.0, eng)
        assert e.value.code == 409


def test_a_labelled_play_names_the_next_one(store):
    pid, out = stored_play(store, "first")
    assert (out["status"], out["quality"], out["side"]) == ("labelled", "clean", "A")
    assert [t["verdict"] for t in out["tracks"]] == ["ok"] * 6
    assert {"type": "play.labelled", "source": "prints",
            "data": {"play_id": pid, "record_id": RID, "side": "A", "how": "local"}, "v": 1} in events(store)
    second = side_a()
    m = store.query(clip(second, 200.0, 12), record_id=RID)
    assert not m["thin"] and m["match"]["confident"] and m["match"]["play_id"] == pid
    assert abs(m["match"]["t"] - 212.0) < 0.5
    tr = m["match"]["track"]
    assert (tr["record_id"], tr["side"], tr["pos"], tr["n"], tr["title"]) == (RID, "A", 3, "A3", "Blister in the Sun")
    assert store.query(clip(second, 200.0, 12), exclude_play=pid)["match"] is None     # never matches itself
    assert store.query(clip(second, 200.0, 1))["thin"]                                 # too little to look up


def test_a_lookup_can_lower_the_cutoff_and_says_how_rare_the_clip_was(store):
    pid, _ = stored_play(store, "first")
    second = side_a()
    short = clip(second, 200.0, 1)
    strict = store.query(short)
    assert strict["thin"] and 0 < strict["rare"] < 40
    loose = store.query(short, min_rare=strict["rare"])
    assert not loose["thin"] and loose["rare"] == strict["rare"]
    assert store.query(clip(second, 200.0, 12))["rare"] >= 40


def test_a_turntable_off_speed_still_matches(store):
    pid, _ = stored_play(store, "first")
    m = store.query(clip(side_a(speed=0.005), 300.0, 12))["match"]
    assert m["confident"] and m["play_id"] == pid and m["speed"] == pytest.approx(0.005, abs=0.0026)


def test_unknown_record_waits_then_a_person_names_the_side(store):
    """Local only, first play: nothing named, so the gaps are the tracks of the side the person names."""
    pid, out = stored_play(store, "first", record=None, mk=marks(names=False))
    assert out == {"play_id": pid, "status": "pending"}
    assert store.query(clip(side_a(), 200.0, 12))["match"] is None                     # pending never matches
    with pytest.raises(Refused):
        store.label_play(pid, REC)                                                     # nothing heard says which side
    lab = store.label_play(pid, REC, side="A")
    assert (lab["status"], lab["side"]) == ("labelled", "A")
    assert store.query(clip(side_a(), 200.0, 12))["match"]["track"]["title"] == "Blister in the Sun"


def test_the_best_plays_of_a_side_are_kept(tmp_path):
    st = PrintStore(tmp_path / "p.sqlite3", keep=1)
    first, _ = stored_play(st, "one")
    second, out = stored_play(st, "two")
    assert out["superseded"] == [first]
    plays = {p["play_id"]: p["status"] for p in st.list_plays()["plays"]}
    assert plays == {first: "rejected", second: "labelled"}
    rej = [ev["data"] for ev in events(st) if ev["type"] == "play.rejected"]
    assert rej[0]["play_id"] == first and "retained_until" in rej[0]
    assert st.restore(first) == {"play_id": first}       # back and re-judged: as good but older, so superseded again
    assert {p["play_id"]: p["status"] for p in st.list_plays()["plays"]} == {first: "rejected", second: "labelled"}
    assert {"type": "play.restored", "source": "prints", "data": {"play_id": first}, "v": 1} in events(st)


def test_a_cut_side_is_provisional_and_its_cut_track_is_held(store):
    """The needle lifted 150 s into the last track: suspect (62 %), but the side has no trusted play yet, so it is
    kept provisional, matching on its clean tracks only."""
    end = sum(LENS) - 150
    prints = [p for p in side_a() if p[0] * STEP_S < end]
    pid, out = stored_play(store, "cut", prints=prints, duration=end)
    assert (out["status"], out["quality"]) == ("provisional", "suspect")
    assert out["tracks"][-1]["verdict"] == "cut"
    assert store.one("SELECT count(*) FROM held_fingerprints WHERE play_id = ?", (pid,))[0] > 0
    assert store.query(clip(side_a(), 300.0, 12))["match"]["play_id"] == pid         # clean track: matched
    assert store.query(clip(side_a(), sum(LENS[:5]) + 60, 12))["match"] is None       # the cut one: held
    clean, out2 = stored_play(store, "clean")
    assert out2["status"] == "labelled" and pid in out2["superseded"]               # a trusted play retires it


def test_detach_returns_plays_to_pending(store):
    pid, _ = stored_play(store, "first")
    out = store.detach(RID)
    assert out == {"record_id": RID, "plays": 1, "reason": "left the catalog"}
    assert store.list_plays()["plays"][0]["status"] == "pending"
    assert store.query(clip(side_a(), 200.0, 12))["match"] is None
    assert store.label_play(pid, REC)["status"] == "labelled"                         # re-filed from its marks


def test_close_is_idempotent(store):
    pid, out = stored_play(store, "first")
    assert store.close_play(pid, sum(LENS), marks(), REC) == out


def test_refuses_a_library_of_another_schema(tmp_path):
    """A database that isn't this schema (no schema stamp, or another one) is refused, never changed in place."""
    db = tmp_path / "fingerprints.db"
    c = sqlite3.connect(db)
    c.executescript("CREATE TABLE takes (id INTEGER PRIMARY KEY, started REAL NOT NULL);")
    c.commit()
    c.close()
    with pytest.raises(RuntimeError, match="not a prints library"):
        PrintStore(db)
    assert {r[0] for r in sqlite3.connect(db).execute("SELECT name FROM sqlite_master")} == {"takes"}


def test_a_new_library_is_stamped_and_reopens(tmp_path):
    db = tmp_path / "fingerprints.db"
    PrintStore(db).open_play("k", 1.0, ENG)
    st = PrintStore(db)
    assert st.one("SELECT v FROM meta WHERE k = 'schema'")[0] == "2"
    assert st.open_play("k2", 2.0, ENG)["play_id"] == 2


def test_play_ids_are_never_reused_after_purge(tmp_path):
    st = PrintStore(tmp_path / "p.db", retain_days=0, pending_days=0)
    a, b = (st.open_play(k, 1.0, ENG)["play_id"] for k in ("a", "b"))
    st.c.execute("UPDATE plays SET status = 'rejected', rejected_at = 0")
    st.c.commit()
    assert st.purge() == 2
    assert st.open_play("c", 2.0, ENG)["play_id"] == b + 1


def test_play_ids_are_never_reused_after_a_restore(tmp_path):
    db = tmp_path / "p.db"
    st = PrintStore(db)
    st.open_play("a", 1.0, ENG)
    st.c.execute("PRAGMA wal_checkpoint(FULL)")
    backup = db.read_bytes()                          # yesterday's snapshot: one play
    for k in ("b", "c"):
        st.open_play(k, 1.0, ENG)
    st.c.close()
    for s in ("-wal", "-shm"):
        (tmp_path / f"p.db{s}").unlink(missing_ok=True)
    db.write_bytes(backup)                            # docs/backups.md restore
    assert (tmp_path / "p.db.highwater").read_text() == "3"
    assert PrintStore(db).open_play("d", 2.0, ENG)["play_id"] == 4

def test_a_commit_that_fails_leaves_nothing_for_the_next_write(tmp_path):
    """The commit itself failing (a full disk) rolls back: the next write doesn't commit the failed one's rows."""
    st = PrintStore(tmp_path / "p.db")
    real = st.c

    class FailingCommit:
        def __getattr__(self, name):
            return getattr(real, name)

        def commit(self):
            raise sqlite3.OperationalError("database or disk is full")
    st.c = FailingCommit()
    with pytest.raises(sqlite3.OperationalError):
        st.open_play("lost", 1.0, ENG)
    st.c = real
    assert not real.in_transaction
    st.open_play("next", 2.0, ENG)
    assert [r[0] for r in real.execute("SELECT key FROM play_keys")] == ["next"]


def test_the_high_water_file_is_fsynced(tmp_path, monkeypatch):
    import os
    synced = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: synced.append(fd) or real(fd))
    PrintStore(tmp_path / "p.db").open_play("a", 1.0, ENG)
    assert synced and (tmp_path / "p.db.highwater").read_text() == "1"


# ---------- the service and HTTP ----------

def cfg(tmp_path, **prints):
    c = vc.load_config({"prints": {"data": str(tmp_path / "prints"), **prints}})
    return c


@pytest.fixture
def http(tmp_path):
    fetches = []

    def fetch():
        fetches.append(1)
        return {"albums": [REC]}
    svc = PrintsService(cfg(tmp_path), catalog_fetch=fetch)
    srv = server.serve(svc, "127.0.0.1:0", token="t")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(method, path, body=None, token="t"):
        req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json",
                                              **({"Authorization": f"Bearer {token}"} if token else {})})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)
    yield call, svc
    srv.shutdown()


BY_ID = {o["id"]: o for o in vc.operations()}


def ok(op, code, body):
    assert code == 200, body
    assert not vc.errors(BY_ID[op]["response"], body), (op, body)
    return body


def test_operations_over_http_match_the_contract(http):
    call, svc = http
    assert call("POST", "/plays", {"key": "k", "started": "2026-12-23T19:00:00Z", "engine": ENG}, token=None)[0] == 401
    o = ok("openPlay", *call("POST", "/plays", {"key": "k", "started": "2026-12-23T19:00:00Z", "engine": ENG}))
    pid, prints = o["play_id"], side_a()
    for seq, i in enumerate(range(0, len(prints), 5000)):
        ok("addPrints", *call("POST", f"/plays/{pid}/prints", {"seq": seq, "prints": prints[i:i + 5000]}))
    assert call("POST", f"/plays/{pid}/prints", {"seq": 0, "prints": [[1, 2, 3]]})[0] == 422
    closed = ok("closePlay", *call("POST", f"/plays/{pid}/close",
                                   {"duration_s": sum(LENS), "record_id": RID, "how": "local", "marks": marks()}))
    assert closed["status"] == "labelled"
    m = ok("queryPrints", *call("POST", "/query", {"prints": clip(prints, 400.0, 12), "record_id": RID}, token=None))
    assert m["match"]["track"]["title"] == "Gone Daddy Gone"
    plays = ok("listPlays", *call("GET", "/plays", token=None))
    assert plays["plays"][0]["record_id"] == RID
    lab = ok("labelPlay", *call("POST", f"/plays/{pid}/label", {"record_id": RID, "side": "A"}))
    assert lab["how"] == "manual"
    det = ok("detachRecord", *call("POST", "/plays/detach", {"record_id": RID}))
    assert det["plays"] == 1
    assert call("POST", "/plays/999/restore")[0] == 404
    st = call("GET", "/component/status", token=None)
    assert st[0] == 200 and st[1]["active"]["state"] == "green"
    sent = []
    svc.outbox_send = sent.append
    assert svc.flush() == len(sent) >= 3
    assert all(not vc.errors("api#/$defs/event_in", ev) for ev in sent)


def test_a_record_must_be_missing_twice_to_be_detached(tmp_path):
    albums = {"albums": [REC]}
    svc = PrintsService(cfg(tmp_path), catalog_fetch=lambda: albums)
    stored_play(svc.store, "first")
    albums["albums"] = [{"id": "rg:other", "artist": "x", "title": "y", "tracks": []}]
    assert svc.sweep() == []
    assert svc.sweep() == [RID]
    assert svc.store.list_plays()["plays"][0]["status"] == "pending"


def test_labelling_by_name_adds_the_record_through_the_catalog(tmp_path):
    albums = {"albums": []}
    added = []

    def add(body):
        added.append(body)
        albums["albums"] = [REC]
        return 201, {"record_id": RID, "artist": REC["artist"], "title": REC["title"]}
    svc = PrintsService(cfg(tmp_path), catalog_fetch=lambda: albums, add_record=add)
    pid, out = stored_play(svc.store, "first", record=None)
    code, lab = svc.labelPlay(pid, {"artist": "Violent Femmes", "title": "Add It Up (1981–1993)"})
    assert code == 200 and lab["record_id"] == RID and added == [{"artist": "Violent Femmes", "title": "Add It Up (1981–1993)"}]


def test_lookups_seek_the_clips_hashes_never_scan_the_library(store):
    """The planner, left alone, scanned every print for each lookup (no statistics for the clip's temp tables)."""
    from needlestack.prints.store import match_sql
    pid = store.open_play("k-plan", 1.0, ENG)["play_id"]
    store.add_prints(pid, 0, side_a())
    store.query(side_a()[:300])                                   # creates the temp tables and their index
    for rare_only in (True, False):
        for n in (0, 2):
            plan = " | ".join(r[3] for r in store.c.execute("EXPLAIN QUERY PLAN " + match_sql(rare_only, n),
                                                            [None] + [1] * n))
            assert "SEARCH f USING PRIMARY KEY (hash=?)" in plan and "SCAN f" not in plan, plan


def _dump(st):
    return {t: st.c.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall()
            for t in ("plays", "play_tracks", "sides", "side_tracks", "outbox", "hash_counts")}


def test_a_failure_mid_label_leaves_nothing_half_written(store, monkeypatch):
    pid, out = stored_play(store, "k")
    assert out["status"] == "labelled"
    before = [[tuple(r) for r in rows] for rows in _dump(store).values()]

    def boom(*a, **k):
        raise RuntimeError("a bug after the detach")
    monkeypatch.setattr(store, "_label", boom)
    with pytest.raises(RuntimeError):
        store.label_play(pid, REC)                 # re-filing: _detach_one has already run when _label breaks
    assert not store.c.in_transaction
    store.query(clip(side_a(), 30, 20))            # the next call commits nothing left behind
    assert [[tuple(r) for r in rows] for rows in _dump(store).values()] == before


def test_the_lookup_log_is_purged_after_id_log_days(tmp_path):
    now = [1_800_000_000.0]
    st = PrintStore(tmp_path / "p.db", id_log_days=90, clock=lambda: now[0])
    st.log_ids([{"source": "live", "result": "none"}])
    now[0] += 91 * 86400
    st.log_ids([{"source": "live", "result": "match"}])
    st.purge()
    assert [r[0] for r in st.c.execute("SELECT result FROM id_log")] == ["match"]


def test_prints_outbox_reads_take_the_lock(tmp_path):
    import threading

    from needlestack.prints.store import PrintStore
    s = PrintStore(tmp_path / "p.sqlite3")
    held = threading.Event()

    def hold():
        with s.lock:
            held.set()
            done.wait(5)
    done = threading.Event()
    t = threading.Thread(target=hold)
    t.start()
    held.wait(5)
    r = []
    peek = threading.Thread(target=lambda: r.append(s.outbox_peek()))
    peek.start()
    peek.join(0.3)
    assert peek.is_alive() and not r                # it waits for the lock
    done.set()
    peek.join(5)
    t.join(5)
    assert r == [[]]
