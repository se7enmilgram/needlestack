"""catalog service over real HTTP: every response checked against the contract; fixture sources, fake web-api."""
import io
import json
import threading
import urllib.error
import urllib.request

import pytest

import needlestack.contracts as vc
from fakes.feed import FakeFeed
from fakes.http import FixtureTransport
from needlestack import cli
from needlestack.catalog.http import Http
from needlestack.catalog.resolve import Resolver
from needlestack.catalog.server import routes, serve
from needlestack.catalog.service import NOT_BUILT, CatalogService
from needlestack.catalog.store import CatalogStore

TOKEN = "test-token"
GYBR = "80df0f1b-4ce7-348a-aa1b-0d31ebff111a"
OPS = {o["id"]: o for o in vc.operations() if o["component"] == "catalog"}


class Rig:
    def __init__(self, tmp_path, **catalog):
        self.tmp, self.feed, self.net = tmp_path, FakeFeed(), FixtureTransport()
        self.down = False
        self.cfg = vc.load_config({"catalog": {"db": str(tmp_path / "catalog.sqlite3"), "covers": str(tmp_path / "covers"), **catalog}})
        self.start()

    def send(self, ev):
        if self.down:
            raise OSError("web-api down")
        self.feed.publish(ev)

    def start(self):
        store = CatalogStore(self.cfg["catalog"]["db"])
        http = Http(self.cfg["catalog"]["contact"], store, transport=self.net, sleep=lambda s: None)
        res = Resolver(self.cfg["catalog"], http=http, store=store, covers_dir=self.cfg["catalog"]["covers"], discogs_token="t")
        self.svc = CatalogService(self.cfg, store=store, resolver=res, outbox_send=self.send)
        self.srv = serve(self.svc, "127.0.0.1:0", TOKEN)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()

    def call(self, method, path, body=None, token=TOKEN, headers=None, op=None):
        data = json.dumps(body).encode() if body is not None else None
        h = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {}), **(headers or {})}
        req = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                code, hdrs, raw = r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            code, hdrs, raw = e.code, dict(e.headers), e.read()
        body = json.loads(raw) if raw and hdrs.get("Content-Type", "").startswith("application/json") else raw
        if op:                                              # the contract: status listed, body matches
            o = OPS[op]
            assert str(code) in o["status"] + o["errors"] + ["304"], (op, code, body)
            if code < 300 and o["response"]:
                vc.validate(o["response"], body)
            elif code >= 400:
                vc.validate("api#/$defs/error", body)
        return code, hdrs, body

    def cli(self, *argv):
        out = io.StringIO()
        code = cli.main(["--catalog", self.base, *argv], out=out)
        return code, out.getvalue()


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("NEEDLESTACK_ADMIN_TOKEN", TOKEN)
    r = Rig(tmp_path)
    yield r
    r.stop()


def types(feed):
    return [e["type"] for e in feed.log]


# ---------- routing ----------

def test_every_catalog_operation_is_routed():
    routed = {op["id"] for _, _, op in routes()}
    assert routed == set(OPS) and NOT_BUILT < routed
    assert all(hasattr(CatalogService, o) for o in set(OPS) - NOT_BUILT)


def test_every_operation_is_built():
    assert NOT_BUILT == set()


def test_questions_over_http(rig):
    code, _, page = rig.call("GET", "/questions", token=None, op="listQuestions")
    assert code == 200 and page == {"questions": []}
    assert rig.call("POST", "/questions/q-1/answer", {"answer": "skip"}, op="answerQuestion")[0] == 404
    assert rig.call("POST", "/questions/q-1/answer", {"answer": "skip"}, token=None, op="answerQuestion")[0] == 401
    for name, bad in vc.examples("api/answerQuestion", valid=False).items():
        assert rig.call("POST", "/questions/q-1/answer", bad, op="answerQuestion")[0] == 422, name


def test_unknown_path_and_wrong_method(rig):
    assert rig.call("GET", "/nope")[0] == 404
    code, hdrs, _ = rig.call("PATCH", "/catalog.json")
    assert code == 405 and hdrs["Allow"] == "GET"


def test_admin_needs_the_token(rig):
    for token in (None, "wrong"):
        assert rig.call("POST", "/records", {"musicbrainz": GYBR}, token=token, op="addRecord")[0] == 401
    assert rig.call("GET", "/catalog.json", token=None, op="getCatalog")[0] == 200


def test_bodies_are_checked_against_the_contract(rig):
    for name, bad in vc.examples("api/addRecord", valid=False).items():
        assert rig.call("POST", "/records", bad, op="addRecord")[0] == 422, name


# ---------- add / show / edit / remove ----------

def test_a_source_s_cover_is_written_whole_or_not_at_all(rig, monkeypatch):
    from needlestack import durable
    seen, real = [], durable.write_bytes
    monkeypatch.setattr(durable, "write_bytes", lambda p, d: (seen.append(str(p).rsplit("/", 1)[-1]), real(p, d))[1])
    rig.call("POST", "/records", {"musicbrainz": GYBR}, op="addRecord")
    a = rig.call("GET", "/catalog.json", op="getCatalog")[2]["albums"][0]
    assert seen == [a["cover"][7:]]


def test_empty_catalog(rig):
    code, hdrs, doc = rig.call("GET", "/catalog.json", op="getCatalog")
    assert code == 200 and doc["count"] == 0 and hdrs["ETag"]
    assert rig.call("GET", "/plays.json", op="getPlays")[2]["records"] == {}


def test_add_by_link_publishes_events_and_serves_the_cover(rig):
    code, _, ref = rig.call("POST", "/records", {"musicbrainz": GYBR}, op="addRecord")
    assert code == 201 and ref == {"record_id": f"rg:{GYBR}", "artist": "Elton John", "title": "Goodbye Yellow Brick Road"}
    assert rig.svc.flush() == 2 and types(rig.feed) == ["record.added", "catalog.updated"]
    doc = rig.call("GET", "/catalog.json", op="getCatalog")[2]
    a = doc["albums"][0]
    assert doc["count"] == 1 and rig.feed.log[-1]["data"]["etag"] == doc["etag"]
    assert a["cover"].startswith("covers/") and len(a["tracks"]) == 17
    code, hdrs, img = rig.call("GET", "/" + a["cover"], token=None, op="getCover")
    assert code == 200 and hdrs["Content-Type"] == "image/jpeg" and img[:2] == b"\xff\xd8"


def test_recent_tracks_come_from_the_kept_events_and_are_versioned(rig):
    code, hdrs, doc = rig.call("GET", "/recent-tracks", token=None, op="getRecentTracks")
    assert code == 200 and doc["tracks"] == [] and hdrs["ETag"] == f'"{doc["version"]}"'
    tr = {"title": "Disorder", "artist": "Joy Division", "album": "Unknown Pleasures"}
    for seq, (t, d) in enumerate([("play.started", {"play_id": 9}),
                                  ("track.identified", {"play_id": 9, "index": 0, "track": tr, "method": "local",
                                                        "evidence": ["local"]})], 1):
        rig.svc.on_event({"seq": seq, "v": 1, "ts": f"2026-12-30T20:0{seq}:00Z", "source": "identifier", "type": t, "data": d})
    code, hdrs2, doc2 = rig.call("GET", "/recent-tracks", token=None, op="getRecentTracks")
    assert [x["title"] for x in doc2["tracks"]] == ["Disorder"] and doc2["version"] != doc["version"]
    assert rig.call("GET", "/recent-tracks", token=None, headers={"If-None-Match": hdrs2["ETag"]})[0] == 304
    assert rig.call("GET", "/recent-tracks", token=None, headers={"If-None-Match": hdrs["ETag"]})[0] == 200


def test_play_statistics_have_an_etag(rig):
    code, hdrs, doc = rig.call("GET", "/plays.json", token=None, op="getPlays")
    assert code == 200 and hdrs["ETag"].startswith('"')
    assert rig.call("GET", "/plays.json", token=None, headers={"If-None-Match": hdrs["ETag"]})[0] == 304


def test_etag_and_304(rig):
    rig.call("POST", "/records", {"musicbrainz": GYBR})
    _, hdrs, _ = rig.call("GET", "/catalog.json")
    assert rig.call("GET", "/catalog.json", headers={"If-None-Match": hdrs["ETag"]})[0] == 304


def test_add_twice_or_by_another_route_is_409(rig):
    rig.call("POST", "/records", {"musicbrainz": GYBR})
    assert rig.call("POST", "/records", {"musicbrainz": GYBR}, op="addRecord")[0] == 409
    code, _, b = rig.call("POST", "/records", {"artist": "Elton John", "title": "Goodbye Yellow Brick Road"}, op="addRecord")
    assert code == 409 and f"rg:{GYBR}" in b["error"]


def test_add_by_name_needing_review_is_409_with_a_way_forward(rig):
    code, _, b = rig.call("POST", "/records", {"artist": "Mountain", "title": "Twin Peaks Live"}, op="addRecord")
    assert code == 409 and "loosely" in b["error"] and "needlestack add https://musicbrainz.org/release-group/" in b["details"][0]


def test_add_not_found_and_source_down(rig):
    assert rig.call("POST", "/records", {"artist": "Nobody", "title": "Nothing"}, op="addRecord")[0] == 404
    rig.net.overrides = [(__import__("re").compile("."), 503)]
    assert rig.call("POST", "/records", {"musicbrainz": "00000000-0000-4000-8000-0000000000ff"}, op="addRecord")[0] == 502


def test_get_update_delete(rig):
    rid = rig.call("POST", "/records", {"musicbrainz": GYBR})[2]["record_id"]
    code, _, a = rig.call("GET", f"/records/{rid}", token=None, op="getRecord")
    assert code == 200 and a["plays"] == 0
    code, _, a = rig.call("PATCH", f"/records/{rid}", {"shelf": "Pop", "shelf_pos": 4, "visitor": True}, op="updateRecord")
    assert code == 200 and a["shelf"] == "Pop" and a["visitor"] is True
    assert rig.call("PATCH", f"/records/{rid}", {"kind": "cassette"}, op="updateRecord")[0] == 422
    assert rig.call("PATCH", f"/records/{rid}", {}, op="updateRecord")[0] == 422
    code, _, gone = rig.call("DELETE", f"/records/{rid}", op="deleteRecord")
    assert code == 200 and gone["record_id"] == rid
    assert rig.call("GET", f"/records/{rid}", op="getRecord")[0] == 404
    rig.svc.flush()
    assert types(rig.feed)[-2:] == ["record.removed", "catalog.updated"]


def test_choose_the_pressing_you_own(rig):
    rid = rig.call("POST", "/records", {"musicbrainz": GYBR})[2]["record_id"]
    code, _, a = rig.call("PATCH", f"/records/{rid}", {"release": "mb:00c29cb4-7411-3932-ae77-10db473c9de9"}, op="updateRecord")
    assert code == 200 and a["release"] == "mb:00c29cb4-7411-3932-ae77-10db473c9de9"
    assert [t["n"] for t in a["tracks"]][7:10] == ["1-8", "2-1", "2-2"]


def test_a_pressing_of_a_different_album_is_409(rig):
    rid = rig.call("POST", "/records", {"artist": "Fleetwood Mac", "title": "Rumours"})[2]["record_id"]
    code, _, b = rig.call("PATCH", f"/records/{rid}", {"release": "mb:00c29cb4-7411-3932-ae77-10db473c9de9"}, op="updateRecord")
    assert code == 409 and "different album" in b["error"]


# ---------- imports ----------

def test_import_discogs_collection_then_again(rig):
    code, _, r = rig.call("POST", "/import/discogs", {"username": "someone"}, op="importDiscogs")
    assert code == 200 and r == {"added": 3, "skipped": 0, "unresolved": []}
    assert rig.call("POST", "/import/discogs", {"username": "someone"}, op="importDiscogs")[2] == {"added": 0, "skipped": 3, "unresolved": []}
    rig.svc.flush()
    assert types(rig.feed).count("record.added") == 3 and types(rig.feed).count("catalog.updated") == 1


def test_import_musicbrainz_collection(rig):
    code, _, r = rig.call("POST", "/import/musicbrainz", {"collection": "https://musicbrainz.org/collection/5a1b2c3d-0000-4000-8000-00000000abcd"}, op="importMusicbrainz")
    assert code == 200 and r["added"] == 1 and len(r["unresolved"]) == 1          # Rumours' pressing isn't in the fixtures
    ids = [a["id"] for a in rig.call("GET", "/catalog.json")[2]["albums"]]
    assert ids == [f"rg:{GYBR}"]


def test_import_skips_an_album_already_added_another_way(rig):
    rig.call("POST", "/records", {"musicbrainz": GYBR})
    r = rig.call("POST", "/import/discogs", {"username": "someone"})[2]       # its third record is the same album
    assert r == {"added": 2, "skipped": 1, "unresolved": []}


def test_discogs_import_without_a_token(rig):
    rig.svc.resolver.sources["discogs"].token = None
    code, _, b = rig.call("POST", "/import/discogs", {"username": "someone"}, op="importDiscogs")
    assert code == 502 and "NEEDLESTACK_DISCOGS_TOKEN" in b["error"] and not any("discogs" in u for u, _ in rig.net.calls)


def test_missing_collection_is_404(rig):
    rig.net.overrides = [(__import__("re").compile("collection/folders"), 404)]
    assert rig.call("POST", "/import/discogs", {"username": "nobody"}, op="importDiscogs")[0] == 404


# ---------- candidates ----------

def test_candidates(rig):
    rig.svc.store.add({"id": "rg:0d78f9b4-0000-4000-8000-000000000002", "artist": "Mountain", "title": "Climbing!",
                       "tracks": [{"n": "A1", "title": "Mississippi Queen"}], "evidence": ["3 songs in order"],
                       "heard": ["Mississippi Queen"]}, status="candidate")
    code, _, page = rig.call("GET", "/candidates", op="listCandidates")
    assert code == 200 and page["candidates"][0]["evidence"] == ["3 songs in order"]
    cid = page["candidates"][0]["id"]
    assert rig.call("POST", f"/candidates/{cid}/confirm", op="confirmCandidate")[0] == 200
    assert rig.call("POST", f"/candidates/{cid}/confirm", op="confirmCandidate")[0] == 409
    assert rig.call("POST", "/candidates/rg:none/reject", op="rejectCandidate")[0] == 404
    assert rig.call("GET", "/catalog.json")[2]["count"] == 1


def test_candidates_list_newest_heard_first_and_confirm_without_tracks(rig):
    st = rig.svc.store
    st.add({"id": "single:a|old", "kind": '7"', "artist": "Artist A", "title": "Old Song", "tracks": [],
            "heard": ["Old Song", "Flip"], "evidence": ["heard 2 track(s)"], "first_heard": "2026-10-01T20:00:00-06:00"}, status="candidate")
    st.add({"id": "unresolved:b|lp", "artist": "Artist B", "title": "Some LP", "tracks": [],
            "heard": ["One", "Two", "Three"], "evidence": ["heard 3 track(s)"], "first_heard": "2026-12-01T20:00:00-07:00"}, status="candidate")
    page = rig.call("GET", "/candidates", op="listCandidates")[2]
    assert [c["id"] for c in page["candidates"]] == ["unresolved:b|lp", "single:a|old"]
    # regression: candidates carried over with only heard titles could never be confirmed (409, tracks empty)
    assert rig.call("POST", "/candidates/single:a%7Cold/confirm", op="confirmCandidate")[0] == 200
    assert [(t["n"], t["title"]) for t in st.get("single:a|old")["tracks"]] == [("A", "Old Song"), ("B", "Flip")]
    assert rig.call("POST", "/candidates/unresolved:b%7Clp/confirm", op="confirmCandidate")[0] == 200
    assert [t["n"] for t in st.get("unresolved:b|lp")["tracks"]] == ["1", "2", "3"]


def test_candidates_that_are_plays_of_owned_records_are_swept(rig):
    st = rig.svc.store
    st.add({"id": "rg:0d78f9b4-0000-4000-8000-000000000003", "artist": "The Band", "title": "Album",
            "tracks": [{"n": "A1", "title": "Harmony"}, {"n": "A2", "title": "Colours"}]})
    st.add({"id": "single:the band|harmony", "kind": '7"', "artist": "The Band", "title": "Harmony", "tracks": [],
            "heard": ["Harmony"], "evidence": ["heard 1 track(s)"]}, status="candidate")
    st.add({"id": "single:the band|other", "kind": '7"', "artist": "The Band", "title": "Other", "tracks": [],
            "heard": ["Other"], "evidence": ["heard 1 track(s)"]}, status="candidate")
    assert rig.svc.sweep_candidates() == ["single:the band|harmony"]
    assert [c["id"] for c in rig.call("GET", "/candidates", op="listCandidates")[2]["candidates"]] == ["single:the band|other"]


def test_cover_names_are_checked(rig):
    for f in ("../catalog.sqlite3", "nope.jpg", "0123456789ab.gif"):
        assert rig.call("GET", f"/covers/{f}", op="getCover")[0] == 404


# ---------- outbox ----------

def test_outbox_survives_web_api_down_and_a_restart(rig):
    rig.down = True
    rig.call("POST", "/records", {"musicbrainz": GYBR})
    assert rig.svc.flush() == 0 and rig.feed.log == []
    rig.stop()
    rig.start()                                           # same database
    rig.down = False
    assert rig.svc.flush() == 2 and types(rig.feed) == ["record.added", "catalog.updated"]
    assert rig.svc.flush() == 0


def test_a_database_changed_while_down_is_announced_at_start(rig):
    rig.svc.catch_up()
    assert rig.svc.flush() == 1                           # first start: the empty catalog
    rig.stop()
    CatalogStore(rig.cfg["catalog"]["db"]).add(          # a migration writes the database directly
        {"id": "local:holly", "kind": "LP", "artist": "Dolly Parton", "title": "A Holly Dolly Christmas",
         "tracks": [{"n": "A1", "title": "Holly Jolly Christmas"}]},
        status="confirmed")
    rig.start()
    rig.svc.catch_up()
    assert rig.svc.flush() == 1 and rig.feed.log[-1]["type"] == "catalog.updated"
    assert rig.feed.log[-1]["data"]["count"] == 1
    rig.stop()
    rig.start()
    rig.svc.catch_up()
    assert rig.svc.flush() == 0                           # nothing new: nothing said


def test_store_migrates_an_old_database(tmp_path):
    import sqlite3
    from needlestack.catalog.store import MIGRATIONS
    p = tmp_path / "old.sqlite3"
    db = sqlite3.connect(p)
    for stmt in [s for s in MIGRATIONS[0].split(";") if s.strip()]:
        db.execute(stmt)
    db.execute("PRAGMA user_version = 1")
    db.commit()
    db.close()
    s = CatalogStore(str(p))
    assert s.version == len(MIGRATIONS)
    s.outbox_put({"v": 1, "type": "catalog.updated", "source": "catalog", "data": {"count": 0, "etag": "x"}})
    assert len(s.outbox_peek()) == 1


# ---------- the CLI against the same service ----------

def test_cli_add_list_show_edit_remove(rig):
    code, out = rig.cli("add", f"https://musicbrainz.org/release-group/{GYBR}")
    assert code == 0 and out.startswith("added Elton John - Goodbye Yellow Brick Road")
    code, out = rig.cli("list")
    assert code == 0 and "Goodbye Yellow Brick Road (1973)" in out and "1 record(s)" in out
    code, out = rig.cli("edit", f"rg:{GYBR}", "--shelf", "Pop", "--pos", "2", "--release", "https://musicbrainz.org/release/00c29cb4-7411-3932-ae77-10db473c9de9")
    assert code == 0 and "shelf Pop #2" in out and "2-1" in out
    code, out = rig.cli("show", f"rg:{GYBR}")
    assert code == 0 and "Bennie and the Jets" in out
    assert rig.cli("list", "--shelf", "Rock")[1].endswith("0 record(s)\n")
    code, out = rig.cli("remove", f"rg:{GYBR}")
    assert code == 0 and out.startswith("removed")


def test_cli_add_by_name_and_review(rig):
    code, out = rig.cli("add", "Fleetwood Mac", "Rumours")
    assert code == 0 and "Rumours" in out
    code, out = rig.cli("add", "Mountain", "Twin Peaks Live")
    assert code == 1 and "to add it anyway: needlestack add https://" in out


def test_cli_import_and_json(rig):
    code, out = rig.cli("import", "discogs", "someone")
    assert code == 0 and "added 3, already had 0" in out
    code, out = rig.cli("--json", "list")
    assert code == 0 and len(json.loads(out)) == 3


def test_cli_ids(rig):
    assert rig.cli("add", "discogs:2412609")[0] == 0
    assert rig.cli("add", GYBR)[0] == 0
    assert rig.cli("add", "something odd")[0] == 2


def test_cli_errors(rig, monkeypatch):
    assert rig.cli("show", "rg:none")[0] == 1
    assert rig.cli("edit", "rg:none")[0] == 2                       # nothing to change
    monkeypatch.delenv("NEEDLESTACK_ADMIN_TOKEN")
    code, out = rig.cli("add", GYBR)
    assert code == 1 and "admin token" in out
    out = io.StringIO()
    assert cli.main(["--catalog", "http://127.0.0.1:9", "list"], out=out) == 3 and "can't reach" in out.getvalue()


def test_cli_now(rig, tmp_path):
    from needlestack.webapi.server import WebApi, serve as wserve
    api = WebApi(vc.load_config({"web_api": {"db": str(tmp_path / "e.sqlite3")}}), token=TOKEN)
    srv = wserve(api, "127.0.0.1:0")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        web = f"http://127.0.0.1:{srv.server_address[1]}"
        out = io.StringIO()
        assert cli.main(["--web-api", web, "now"], out=out) == 0 and out.getvalue() == "not live\n"
        from needlestack.testkit import scenario
        evs = scenario.evening()
        for e in evs[:next(i for i, e in enumerate(evs) if e["type"] == "track.identified") + 1]:
            api.publish(e)
        out = io.StringIO()
        assert cli.main(["--web-api", web, "now"], out=out) == 0 and " - " in out.getvalue()
    finally:
        srv.shutdown()
        srv.server_close()


# ---------- CLI: review (plays to name) ----------

def ask(rig):
    """Put the scaffold's unlabelled side into the rig's catalog through its feed."""
    from needlestack.catalog.feed import FeedFollower
    from needlestack.testkit import scenario
    f = FakeFeed()
    for e in scenario.evening():
        if e["source"] != "catalog" and not (e["type"] == "play.labelled" and e["data"]["play_id"] == 2):
            f.publish(e)
    FeedFollower(rig.svc, f.since).step()


def test_cli_review_lists_and_answers_by_link(rig):
    ask(rig)
    code, out = rig.cli("review")
    assert code == 0 and "q-1  What was playing at 19:06? (4 tracks, 3 min)" in out and "needlestack review ITEM 1" in out
    code, out = rig.cli("review", "q-1", "https://musicbrainz.org/release-group/17c86f9c-f12d-4c45-a9e7-cd7331fb0602", "--side", "c")
    assert code == 0 and "q-1: Mountain - Twin Peaks" in out
    assert rig.svc.store.label_peek()[0][2] == {"record_id": "rg:17c86f9c-f12d-4c45-a9e7-cd7331fb0602", "side": "C"}
    code, out = rig.cli("review", "q-1", "skip")                          # already answered: not in Review any more
    assert code == 1 and "no review item q-1" in out


def test_cli_review_with_an_owned_record(rig):
    rig.cli("add", "Fleetwood Mac", "Rumours")
    ask(rig)
    code, out = rig.cli("review", "q-1", "rg:416bb5e5-c7d1-3977-8fd7-7c9daf6c2be6")
    assert code == 0 and "Rumours" in out


def test_cli_review_by_name_and_guest(rig):
    ask(rig)
    assert "Twin Peaks" in rig.cli("review", "q-1", "Mountain", "Twin Peaks")[1]
    rig.svc.store.question_add("what_record", "What was playing at 20:00? (3 tracks, 12 min)", 9)
    assert rig.cli("review", "q-2", "guest") == (0, "q-2: guest\n")


def test_cli_review_a_guests_record(rig):
    ask(rig)
    code, out = rig.cli("review", "q-1", "Mountain", "Twin Peaks", "--side", "B", "--guest")
    assert code == 0 and out.startswith("q-1: Mountain - Twin Peaks  [") and out.endswith(", a guest's record\n")
    assert rig.svc.store.list()[0]["visitor"]
    rig.svc.store.question_add("what_record", "What was playing at 20:00? (3 tracks, 12 min)", 9)
    code, out = rig.cli("review", "q-2", "skip", "--guest")
    assert code != 0 and "--guest names a guest's record" in out


def test_cli_review_a_link_already_owned_reuses_it(rig):
    rig.cli("add", "https://musicbrainz.org/release-group/17c86f9c-f12d-4c45-a9e7-cd7331fb0602")
    ask(rig)
    n = len(rig.svc.store.list())
    code, out = rig.cli("review", "q-1", "https://musicbrainz.org/release-group/17c86f9c-f12d-4c45-a9e7-cd7331fb0602")
    assert code == 0 and "Twin Peaks" in out and len(rig.svc.store.list()) == n

def test_questions_about_records_no_longer_in_the_catalog_are_closed(tmp_path):
    """A record removed (or merged, or back to a candidate) after "Added X automatically. Right?" was asked: the
    question can't be answered, so it goes (on removal, and at start for ones left from before)."""
    from needlestack.catalog.service import CatalogService
    cfg = vc.load_config({"catalog": {"db": str(tmp_path / "c.db"), "covers": str(tmp_path / "covers")}})
    svc = CatalogService(cfg, resolver=object())
    st = svc.store
    keep = st.add({"id": "rg:00000000-0000-0000-0000-000000000001", "artist": "War", "title": "The World Is a Ghetto",
                   "kind": "LP", "rpm": 33, "tracks": [{"n": "A1", "title": "The Cisco Kid"}]})
    gone = st.add({"id": "rg:00000000-0000-0000-0000-000000000002", "artist": "Mountain", "title": "Twin Peaks",
                   "kind": "LP", "rpm": 33, "tracks": [{"n": "A1", "title": "Never in My Life"}]})
    demoted = st.add({"id": "local:9", "artist": "Bill Laswell", "title": "Hindsight", "kind": '7"', "rpm": 45,
                      "tracks": [{"n": "A", "title": "Hindsight"}]}, status="candidate")
    qk = st.question_add("confirm_record", "Added War automatically. Right?", 1, keep["id"])
    qg = st.question_add("confirm_record", "Added Mountain automatically. Right?", 2, gone["id"])
    qd = st.question_add("confirm_record", "Added Bill Laswell automatically. Right?", 3, demoted["id"])
    qw = st.question_add("what_record", "What was playing at 20:00?", 4)
    assert svc.sweep_questions() == [qd["id"]]
    assert svc.deleteRecord(gone["id"])[0] == 200
    open_ = {q["question_id"] for q in svc.listQuestions()[1]["questions"]}
    assert open_ == {qk["id"], qw["id"]}
    assert st.question(qg["id"])["status"] == "closed"


def test_measured_lengths_fill_only_what_no_source_published(rig):
    rig.svc.store.add({"id": "local:900", "artist": "Synthetic", "title": "Untimed",
                       "tracks": [{"n": "A1", "title": "One", "len": 200.0}, {"n": "A2", "title": "Two"}, {"n": "B1", "title": "Three"}]})
    code, _, a = rig.call("PATCH", "/records/local:900", {"lengths": {"A1": 190, "A2": 143.26, "Z9": 100}}, op="updateRecord")
    assert code == 200 and [t.get("len") for t in a["tracks"]] == [200.0, 143.3, None]      # published A1 kept, Z9 ignored
    code, _, a = rig.call("PATCH", "/records/local:900", {"lengths": {"A2": 145}}, op="updateRecord")
    assert a["tracks"][1]["len"] == 145.0                                                    # a newer measurement replaces one
    assert rig.call("PATCH", "/records/local:900", {"lengths": {"A2": 2}}, op="updateRecord")[0] == 422
    assert rig.call("PATCH", "/records/local:900", {"lengths": {}}, op="updateRecord")[0] == 422
    assert rig.call("PATCH", "/records/local:404", {"lengths": {"A1": 100}}, op="updateRecord")[0] == 404
