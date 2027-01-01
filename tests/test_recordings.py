"""A record's plays and recordings (decision 74): the prints listPlays record filter, the console's card and actions,
the CLI."""
import io
import json
import re
import threading
import urllib.parse

import needlestack.contracts as vc
from needlestack import cli
from needlestack.archive import server as A
from needlestack.catalog.console import library
from needlestack.prints.store import PrintStore
from test_archive import DAY, drop, manifest
from test_console import console, fixture  # noqa: F401  (the HTTP rig)
from test_prints import RID as PRID, stored_play

JD = "rg:0d78f9b4-0000-4000-8000-000000000001"
Q = urllib.parse.quote(JD, safe="")
KIND = {"plays_page": "api#/$defs/plays_page"}


# ---------- prints ----------

def test_list_plays_by_record_says_why_and_until_when(tmp_path):
    st = PrintStore(tmp_path / "p.sqlite3", keep=1)
    first, _ = stored_play(st, "one")
    second, _ = stored_play(st, "two")
    page = st.list_plays(record_id=PRID)
    assert not vc.errors(KIND["plays_page"], page)
    by = {p["play_id"]: p for p in page["plays"]}
    assert set(by) == {first, second} and by[second]["prints"] > 0 and "note" not in by[second]
    assert by[first]["status"] == "rejected" and by[first]["note"].startswith("superseded") and "retained_until" in by[first]
    assert st.list_plays(record_id="local:nothing")["plays"] == []
    assert "prints" not in st.list_plays()["plays"][0]                       # unfiltered: as before
    assert [p["play_id"] for p in st.list_plays(status="rejected", record_id=PRID)["plays"]] == [first]


# ---------- console ----------

def test_record_page_shows_recordings_and_plays_per_side(console):  # noqa: F811
    console.login()
    st, _, body = console.req("GET", f"/library/record?id={Q}")
    assert st == 200 and "Plays and recordings" in body and "<h4>Side A" in body and "<h4>Side B" in body
    assert "Master · chosen by you" in body and 'action="/takes/1765393210/pin/delete"' in body   # pinned: unpin
    assert 'action="/takes/1765824000/pin"' in body and "Make master" in body                    # a spare: pin or delete
    assert 'action="/takes/1765824000/delete"' in body and "confirm(" in body
    assert 'action="/takes/1765394600/pin"' in body and "Keep as master" in body                 # side B's automatic master
    assert "/takes/1765393210/delete" not in body and "/takes/1765394600/delete" not in body     # masters can't be deleted
    assert "heard: Disorder, Day of the Lords, Candidate" in body and "12 clipped" in body and "pruned after" in body
    assert 'action="/plays/7/restore"' in body and "a stop mid-side" in body and "9,877 prints" in body
    assert "1 recording waiting" in body and "2 plays: 1 kept, 1 set aside" in body
    assert body.index("Plays and recordings") < body.index("Remove from the catalog")


def test_take_actions_return_to_the_record(console):  # noqa: F811
    console.login()
    _, _, body = console.req("GET", f"/library/record?id={Q}")
    tok = re.search(r'name="csrf" value="([^"]+)"', body).group(1)
    back = f"/library/record?id={Q}"
    for path, op, note in (("/takes/1765824000/pin", ("POST", "/takes/1765824000/pin"), "Chosen as the master"),
                           ("/takes/1765393210/pin/delete", ("DELETE", "/takes/1765393210/pin"), "The archive keeper chooses this side"),
                           ("/takes/1765824000/delete", ("DELETE", "/takes/1765824000"), "Moved to the archive's trash"),
                           ("/plays/7/restore", ("POST", "/plays/7/restore"), "Brought back")):
        st, h, _ = console.req("POST", path, {"csrf": tok, "back": back})
        assert st == 303 and h["Location"].startswith(back + "&msg=" + urllib.parse.quote(note)), (path, h["Location"])
        assert console.fake.calls[-1][:2] == op and console.fake.calls[-1][3] == "admin-tok"
    st, h, _ = console.req("POST", "/takes/1765824000/pin", {"csrf": tok, "back": "https://evil.example/"})
    assert st == 303 and h["Location"].startswith("/library?")


def test_card_says_when_a_component_does_not_answer():
    rec = fixture("api", "getRecord", "response.json")
    html = library.recordings(rec, None, None, "c")
    assert "fingerprint store didn" in html and "archive didn" in html and "Not played yet" not in html
    html = library.recordings(rec, [], {"record_id": JD, "sides": [], "waiting": 0}, "c")
    assert "Not played yet" in html
    ex = fixture("api", "listPlays", "response.record.json")["plays"]
    ex[0]["note"] = "superseded by better / newer plays"
    html = library.recordings(rec, ex, None, "c")
    assert "/restore" not in html and "prints kept until" in html             # it would only be superseded again
    many = {"record_id": JD, "waiting": 0, "sides": [{"side": "A", "takes": [
        {"take": str(i), "kept": "best" if i == 0 else "spare", "recorded": "2026-12-10T19:00:10Z", "seconds": 600.0, "pinned": False,
         "songs": []} for i in range(6)]}]}
    html = library.recordings(rec, [], many, "c")
    assert "2 more recordings</summary>" in html and html.count('/pin"') == 6


# ---------- CLI ----------

def test_cli_takes_and_take(tmp_path, monkeypatch):
    root = tmp_path / "archive"
    for take, clipped in (("1", 40), ("2", 0)):
        drop(root, manifest(take, 1_800_000_000.0 - 3 * DAY + int(take), clipped=clipped))
    from needlestack.archive.keeper import Keeper
    Keeper(root, log=lambda *a: None).run(now=1_800_000_000.0)
    svc = A.ArchiveService(vc.load_config({"archive": {"root": str(root)}}))
    srv = A.serve(svc, "127.0.0.1:0", token="t")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cfgf = tmp_path / "n.toml"
    cfgf.write_text(f'[urls]\narchive = "http://127.0.0.1:{srv.server_address[1]}"\n')
    monkeypatch.setenv("NEEDLESTACK_ADMIN_TOKEN", "t")
    try:
        out = io.StringIO()
        assert cli.main(["--config", str(cfgf), "takes", "local:1"], out=out) == 0
        assert re.search(r"2\s+best", out.getvalue()) and re.search(r"1\s+spare", out.getvalue())
        out = io.StringIO()
        assert cli.main(["--config", str(cfgf), "take", "pin", "1"], out=out) == 0 and "master" in out.getvalue()
        out = io.StringIO()
        assert cli.main(["--config", str(cfgf), "--json", "takes", "local:1"], out=out) == 0
        assert json.loads(out.getvalue())["sides"][0]["pinned"] == "1"
        out = io.StringIO()
        assert cli.main(["--config", str(cfgf), "take", "delete", "2"], out=out) == 1      # still the master until the keeper runs
        assert "only spares" in out.getvalue()
    finally:
        srv.shutdown()
