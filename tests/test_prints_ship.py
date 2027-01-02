"""Shipping the fingerprint store (decision 66): split, sides, the log, attribution, backups."""
import sqlite3

from test_prints import LENS, REC, RID, STEP_S, clip, events, marks, side_a, stored_play, cfg  # noqa: F401

import needlestack.contracts as vc
from needlestack.prints import server
from needlestack.prints.service import PrintsService
from needlestack.prints.store import PrintStore

DEBUT = {"id": "rg:616a1d80-83d0-3234-bf71-fe3de8109f99", "artist": "Violent Femmes", "title": "Violent Femmes",
         "tracks": [{"n": str(i + 1), "title": t, "len": 180.0} for i, t in enumerate(
             ["Blister in the Sun", "Kiss Off", "Please Do Not Go", "Add It Up", "Confessions"])]}


def test_a_record_change_splits_the_play(tmp_path):
    st = PrintStore(tmp_path / "p.sqlite3")
    pid = st.open_play("k", 1.0, {"name": "olaf", "version": "1.0"})["play_id"]
    prints = side_a()
    st.add_prints(pid, 0, prints)
    cut = sum(LENS[:3])
    out = st.split(pid, cut)
    assert out["rest"] == pid and out["fp_count"] == sum(1 for p in prints if p[0] < cut / STEP_S)
    front = st.close_play(out["play_id"], cut, marks()[:3], REC)
    # half a side: judged like any play (36 % of side A: suspect), kept provisional while the side has no trusted play
    assert (front["status"], front["side"], [t["pos"] for t in front["tracks"]]) == ("provisional", "A", [1, 2, 3])
    assert st.one("SELECT status FROM plays WHERE id = ?", (pid,))[0] == "building"


def test_a_retried_split_returns_the_same_part(tmp_path):
    """The split's answer was lost and the identifier asks again: the same part, not a new empty one; and a retried
    close of that part gets the same answer."""
    st = PrintStore(tmp_path / "p.sqlite3")
    pid = st.open_play("k", 1.0, {"name": "olaf", "version": "1.0"})["play_id"]
    st.add_prints(pid, 0, side_a())
    cut = sum(LENS[:3])
    first = st.split(pid, cut)
    assert st.split(pid, cut) == first and st.stats().get("building") == 2
    closed = st.close_play(first["play_id"], cut, marks()[:3], REC)
    assert st.close_play(first["play_id"], cut, marks()[:3], REC) == closed
    assert st.split(pid, cut)["play_id"] == first["play_id"]
    assert st.split(pid, cut + 10)["play_id"] != first["play_id"]             # another cut is another part


def test_sides_say_what_the_library_can_recognise(tmp_path):
    st = PrintStore(tmp_path / "p.sqlite3")
    assert st.sides(RID) == {"record_id": RID, "sides": []}
    stored_play(st, "a")
    assert st.sides(RID)["sides"] == [{"side": "A", "labelled": 1}]
    mk = [{"start_t": 180.0 * i, "source": "gap", "title": t["title"]} for i, t in enumerate(DEBUT["tracks"][:3])]
    stored_play(st, "debut", prints=side_a()[:3000], record=DEBUT, mk=mk)
    sd = st.sides(DEBUT["id"])["sides"]
    assert sd and sd[0]["side"] == "?1" and (sd[0]["first"], sd[0]["last"]) == (1, 3)
    assert not vc.errors("api#/$defs/stored_sides", st.sides(DEBUT["id"]))


def test_the_identification_log(tmp_path):
    st = PrintStore(tmp_path / "p.sqlite3")
    assert st.log_ids([{"source": "local", "play_id": 1, "t": 3.0, "score": 20, "result": "Kiss Off"},
                       {"at": "2026-12-23T19:00:00Z", "source": "shazam", "result": "none"}]) == {"logged": 2}
    rows = st.c.execute("SELECT source, result, ts FROM id_log ORDER BY id").fetchall()
    assert [tuple(r)[:2] for r in rows] == [("local", "Kiss Off"), ("shazam", "none")]


def test_pending_plays_are_filed_once_their_record_arrives(tmp_path):
    albums = {"albums": []}
    svc = PrintsService(cfg(tmp_path), catalog_fetch=lambda: albums)
    pid, out = stored_play(svc.store, "first", record=None)
    assert out["status"] == "pending" and svc.attribute() == []
    albums["albums"] = [REC]
    svc._cat["at"] = None
    assert svc.attribute() == [(pid, RID, "labelled")]
    assert any(ev["type"] == "play.labelled" and ev["data"]["how"] == "attributed" for ev in events(svc.store))


def test_one_named_song_on_two_records_is_not_attributed(tmp_path):
    albums = {"albums": [REC, {**REC, "id": "rg:other-0000", "title": "Another"}]}
    svc = PrintsService(cfg(tmp_path), catalog_fetch=lambda: albums)
    stored_play(svc.store, "first", record=None, mk=[{"start_t": 0, "source": "gap", "title": "Intro"}])
    assert svc.attribute() == []


def test_backups_are_consistent_and_kept(tmp_path):
    t = [1_800_000_000.0]
    svc = PrintsService(cfg(tmp_path, backup_keep=2), catalog_fetch=lambda: {"albums": [REC]})
    svc.backups.clock = lambda: t[0]
    comp = server.component(svc, clock=lambda: t[0])
    assert comp.status()["active"]["state"] == "green"                      # empty: nothing to lose yet
    stored_play(svc.store, "first")
    s = comp.status()
    assert s["active"]["state"] == "yellow" and "no backup" in s["active"]["reason"]
    for _ in range(3):
        code, body = comp.act("backup")
        assert code == 200 and body["message"].startswith("Backed up prints now to")
        t[0] += 86400
    t[0] -= 86400
    d = tmp_path / "prints" / "backup"
    snaps = sorted(d.glob("prints-[0-9]*"))
    assert len(snaps) == 2 and all((p / "manifest.json").exists() for p in snaps)            # backup_keep = 2
    copy = sqlite3.connect(snaps[-1] / "prints.sqlite3")
    assert copy.execute("SELECT count(*) FROM plays WHERE status = 'labelled'").fetchone()[0] == 1
    assert comp.status()["active"]["state"] == "green"
    t[0] += 3 * 86400
    assert comp.status()["active"]["state"] == "yellow"

def test_a_staging_copy_says_nothing_on_the_feed(tmp_path):
    svc = PrintsService(cfg(tmp_path, events=False), catalog_fetch=lambda: {"albums": [REC]})
    stored_play(svc.store, "first")
    assert events(svc.store) == []


def test_a_catalog_that_comes_up_clears_the_yellow_soon(tmp_path):
    """A failed catalog read is retried on a short backoff (2, 5, 15, 30 s), not the 60 s TTL."""
    t, up = [1_800_000_000.0], [False]

    def fetch():
        if not up[0]:
            raise ConnectionRefusedError("catalog not up yet")
        return {"albums": [REC]}
    svc = PrintsService(cfg(tmp_path), catalog_fetch=fetch, clock=lambda: t[0])
    comp = server.component(svc, clock=lambda: t[0])
    assert svc.albums() == [] and svc._cat["fails"] == 1
    assert comp.status()["active"]["state"] == "yellow"
    t[0] += 1
    svc.albums()
    assert svc._cat["fails"] == 1                                           # not yet: 2 s
    t[0] += 1
    svc.albums()
    assert svc._cat["fails"] == 2                                           # retried; next in 5 s
    up[0] = True
    t[0] += 5
    assert svc.albums() == [REC] and svc._cat["error"] is None and svc._cat["fails"] == 0
    assert comp.status()["active"]["state"] == "green"
