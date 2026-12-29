"""rejectPlay: a person sets a play aside; restorePlay brings it back."""
import re
import urllib.parse

import needlestack.contracts as vc
from needlestack.prints.store import PrintStore, Refused
from test_console import console  # noqa: F401
from test_prints import RID, events, stored_play

import pytest

JD = "rg:0d78f9b4-0000-4000-8000-000000000001"
Q = urllib.parse.quote(JD, safe="")


def test_a_play_set_aside_stops_counting_and_can_come_back(tmp_path):
    st = PrintStore(tmp_path / "p.sqlite3", keep=3)
    pid, _ = stored_play(st, "one")
    n = st.labelled_count()
    assert st.reject(pid, "skipped") == {"play_id": pid}
    p = st.list_plays(record_id=RID)["plays"][0]
    assert p["status"] == "rejected" and p["note"] == "set aside by hand: skipped" and "retained_until" in p
    assert st.labelled_count() == n - 1
    assert any(ev["type"] == "play.rejected" and ev["data"]["play_id"] == pid for ev in events(st))
    with pytest.raises(Refused) as e:
        st.reject(pid)
    assert e.value.code == 409
    with pytest.raises(Refused) as e:
        st.reject(99999)
    assert e.value.code == 404
    st.restore(pid)
    assert st.list_plays(record_id=RID)["plays"][0]["status"] == "labelled"


def test_console_sets_a_play_aside(console):  # noqa: F811
    console.login()
    _, _, body = console.req("GET", f"/library/record?id={Q}")
    assert 'action="/plays/1/reject"' in body and "Set aside" in body          # the kept play
    assert 'action="/plays/7/reject"' not in body                              # already set aside
    tok = re.search(r'name="csrf" value="([^"]+)"', body).group(1)
    st, h, _ = console.req("POST", "/plays/1/reject", {"csrf": tok, "back": f"/library/record?id={Q}"})
    assert st == 303 and "Set%20aside" in h["Location"] and console.fake.calls[-1][:3] == ("POST", "/plays/1/reject", {})


def test_the_archive_index_keeps_a_set_aside_play_s_audio_for_a_person_to_decide(tmp_path):
    from needlestack.prints.store import archive_status
    st = PrintStore(tmp_path / "p.sqlite3", keep=3)
    pid, _ = stored_play(st, "one")
    doc = st.archive_index()
    assert not vc.errors("archive_index", doc) and doc["takes"][str(pid)]["status"] in ("labelled", "provisional")
    st.reject(pid, "a live set")
    t = st.archive_index()["takes"][str(pid)]
    assert t["status"] == "set_aside" and t["record_id"] == RID and t["side"]
    assert archive_status("rejected", "too short (12 s)", False, 12) == "rejected"          # noise: deleted
    assert archive_status("rejected", "unfinished", False, 600) == "unknown"                # a long unnamed play: kept
    assert archive_status("building", None, False, 0) == "recording"
    assert archive_status("pending", "suspect: thin", False, 300) == "suspect"
