"""The console's Library: every record with filters, the record editor (one updateRecord with only what changed),
shelves in order (moves = one shelf_pos each), remove. Components faked from the contract fixtures."""
import copy
import re
import urllib.parse

from needlestack.catalog.console import library
from needlestack.console import parts as P, server as S
import test_console as T
from test_console import console, fixture  # noqa: F401  (the HTTP rig)

JD = "rg:0d78f9b4-0000-4000-8000-000000000001"
Q = urllib.parse.quote(JD, safe="")
ALBUMS = fixture("api", "getCatalog", "response.json")["albums"]


def shelf_of(n):
    """Four fixture records on one shelf at positions 1, 2, 4, (unnumbered)."""
    out = copy.deepcopy(ALBUMS)
    for a, p in zip(out, (1.0, 2.0, 4.0, None)):
        a["shelf"], a["shelf_pos"] = "Post-punk", p
    return out


def test_library_lists_every_record_with_filter_data_and_counts(console):  # noqa: F811
    console.login()
    st, _, body = console.req("GET", "/library")
    assert st == 200 and 'href="/library"' in body and body.count('class="lrow"') == len(ALBUMS)
    assert f'href="/library/record?id={Q}"' in body and 'data-shelf="Post-punk"' in body and 'data-kind="LP"' in body
    assert "2 not shelved" in body and "2 without a cover" in body and "2 missing track lengths" in body
    assert '<option value="Post-punk">Post-punk (1)</option>' in body and '<option value="-">Not shelved</option>' in body


def test_editor_shows_the_record_and_saves_only_what_changed(console):  # noqa: F811
    console.login()
    st, _, body = console.req("GET", f"/library/record?id={Q}")
    assert st == 200 and 'value="Unknown Pleasures"' in body and 'name="shelf_was" value="Post-punk"' in body
    assert 'data-end="13"' in body and "Disorder" in body and f'/records/{Q}/covers?from=library' in body
    assert f'action="/records/{Q}/delete"' in body and "confirm(" in body
    tok = re.search(r'name="csrf" value="([^"]+)"', body).group(1)
    form = {"csrf": tok, "back": f"/library/record?id={Q}", "artist": "Joy Division", "artist_was": "Joy Division",
            "title": "Unknown Pleasures", "title_was": "Unknown Pleasures", "kind": "LP", "kind_was": "LP", "rpm": "33", "rpm_was": "33",
            "shelf": "Post-punk", "shelf_was": "Post-punk", "shelf_pos": "12", "shelf_pos_was": "12", "release": "", "release_was": ""}
    st, h, _ = console.req("POST", f"/records/{Q}", form)
    assert st == 303 and "Nothing%20changed" in h["Location"]
    assert not [c for c in console.fake.calls if c[0] == "PATCH"]                # never bothers the catalog
    st, h, _ = console.req("POST", f"/records/{Q}", {**form, "shelf": "Crate", "shelf_pos": "1", "rpm": "45",
                                                     "release": "https://musicbrainz.org/release/11111111-2222-4333-8444-555555555555"})
    assert st == 303 and h["Location"].startswith(f"/library/record?id={Q}&msg=Saved")
    assert console.fake.calls[-1][:3] == ("PATCH", f"/records/{Q}", {"rpm": 45, "shelf": "Crate", "shelf_pos": 1.0,
                                                                     "release": "mb:11111111-2222-4333-8444-555555555555"})
    console.req("POST", f"/records/{Q}", {**form, "shelf": ""})                 # off the shelf: no position either
    assert console.fake.calls[-1][2] == {"shelf": None, "shelf_pos": None}
    _, h, _ = console.req("POST", f"/records/{Q}", {**form, "shelf_pos": "left"})
    assert "err=1" in h["Location"] and console.fake.calls[-1][2] == {"shelf": None, "shelf_pos": None}   # refused here
    _, h, _ = console.req("POST", f"/records/{Q}", {**form, "kind": '10"', "back": "https://evil.example/"})
    assert h["Location"].startswith(f"/library/record?id={Q}&")                 # only ever back to a Library page


def test_remove_and_an_unknown_record(console):  # noqa: F811
    console.login()
    st, h, _ = console.req("POST", f"/records/{Q}/delete", {"csrf": console.csrf()})
    assert st == 303 and h["Location"].startswith("/library?msg=Removed") and console.fake.calls[-1][:2] == ("DELETE", f"/records/{Q}")
    st, _, body = console.req("GET", "/library/record?id=rg%3Anope")
    assert st == 404 and "← Library" in body


def test_a_shelf_in_order_with_up_down_halfway_between_neighbours():
    html = library.shelf_live(shelf_of(4), "Post-punk", "tok")
    ids = re.findall(r'class="card litem" data-id="([^"]+)" data-pos="([^"]*)"', html)
    assert [i for i, _ in ids] == [a["id"] for a in ALBUMS] and [p for _, p in ids] == ["1", "2", "4", "5"]   # unnumbered: after the last
    forms = re.findall(r'action="/records/([^"]+)".*?name="shelf_pos" value="([^"]+)".*?title="move (up|down)"', html)
    got = {(urllib.parse.unquote(r), d): p for r, p, d in forms}
    assert got[(ALBUMS[0]["id"], "down")] == "3"        # between 2 and 4
    assert got[(ALBUMS[1]["id"], "up")] == "0"          # before the first
    assert got[(ALBUMS[2]["id"], "up")] == "1.5"        # between 1 and 2
    assert got[(ALBUMS[2]["id"], "down")] == "6"        # after the last
    assert (ALBUMS[0]["id"], "up") not in got and (ALBUMS[3]["id"], "down") not in got
    assert 'data-back="/library/shelf?name=Post-punk"' in html


def test_shelf_page_and_its_live_fragment(console):  # noqa: F811
    console.login()
    st, _, body = console.req("GET", "/library/shelf?name=Post-punk")
    assert st == 200 and '<div id="live">' in body and "Unknown Pleasures" in body and "nsLd" in body
    st, _, frag = console.req("GET", "/library/shelf.live?name=Post-punk")
    assert st == 200 and frag.startswith('<div class="llist"') and "<html" not in frag
    tok = console.csrf()
    st, h, _ = console.req("POST", f"/records/{Q}", {"csrf": tok, "shelf_pos": "3", "shelf_pos_was": "12",
                                                     "back": "/library/shelf?name=Post-punk"})
    assert h["Location"].startswith("/library/shelf?name=Post-punk&msg=Moved") and console.fake.calls[-1][2] == {"shelf_pos": 3.0}


def test_cover_picker_from_the_editor_goes_back_to_it(console):  # noqa: F811
    console.login()
    import test_console_review as R
    T.FakeComponents.__call__ = R._fake
    try:
        _, _, body = console.req("GET", f"/records/{Q}/covers?from=library")
        assert "← Back to the record" in body and 'name="from" value="library"' in body
        _, h, _ = console.req("POST", f"/records/{Q}/cover", {"csrf": console.csrf(), "option": "caa-release-group-0", "from": "library"})
        assert h["Location"].startswith(f"/library/record?id={Q}&msg=Cover")
    finally:
        T.FakeComponents.__call__ = R._orig


def test_library_routes_are_contract_operations():
    assert P.routes("ACTIONS")[r"/records/(?P<id>[^/]+)"][0] == "updateRecord" and P.routes("ACTIONS")[r"/records/(?P<id>[^/]+)/delete"][0] == "deleteRecord"


def test_filtered_rows_really_hide():
    """The filters set `hidden`; a row's own display (flex) must never override it (2026-12-23: search did nothing)."""
    from needlestack.console import pages
    assert pages.CSS.startswith("[hidden]{display:none!important}")
    assert "r.hidden=!ok" in library.LIST_JS
