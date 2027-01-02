"""The catalog's console part (decision 111): Review (every question and heard record, and the archive's unfiled
recordings, in one queue), the Library (records, shelves, a record's editor with its plays and recordings), Find
(search to answer a question or add a record), the cover picker and track lengths. Reads and changes are catalog
operations; the archive, fingerprint store and intake parts draw their own cards into these pages when configured.

With lookups off (`[catalog] lookups = []`: no outbound lookups) nothing here offers to search MusicBrainz / Discogs
or take a link: Find searches your records, and records come in through Intake."""
from __future__ import annotations

import re
import time
import urllib.parse
from pathlib import Path

from needlestack.console.pages import PLAN_JS, _act, e

from . import find, library, review


def lookups_on(cfg):
    """Outbound lookups are on unless [catalog] lookups is an empty list (read defensively: a missing key = the
    default, which looks up)."""
    v = (cfg.get("catalog") or {}).get("lookups", ["musicbrainz"])
    return bool(v)


def lookups(con, clock=time.time):
    """Are outside lookups on? What the catalog says in its own status (its `lookups` detail starts with "off" when
    they're off), asked at most once a minute; the config when the catalog doesn't answer."""
    t = clock()
    at, on = con._lookups
    if at is None or t - at > 60:
        on = None
        p = con.board.probe("catalog")
        det = {d["label"]: d["value"] for d in ((p or {}).get("status") or {}).get("details") or []}
        if "lookups" in det:
            on = not str(det["lookups"]).startswith("off")
        if on is None:
            on = lookups_on(con.cfg)
        con._lookups = (t, on)
    return on


def artwork_on(cfg):
    v = (cfg.get("catalog") or {}).get("artwork", ["musicbrainz"])
    return bool(v)


# ---------- state kept on the console ----------

def attach(con):
    from .decided import Decided
    c = con.cfg["console"]
    con.decided = Decided(Path(c["plan_file"]).with_name("decided.json"))   # decision 88: hide what you acted on
    con._review = (None, None)                          # (fetched at, how many items wait)
    con._plays = {}                                     # review item id -> its play id (from the last listReview)
    con._lookups = (None, None)                         # (asked at, on?): what the catalog says in its status


def queue_lists(con, items=None):
    """(review items or None, unfiled takes or None): both lists Review is made of (no takes without the archive).
    Settles what you decided when both were read (a card that's gone is done)."""
    if items is None:
        code, out = con.api("listReview")
        items = out["items"] if code == 200 else None
    arch = con.part("archive")
    takes = arch.incoming(con) if arch else []
    if items is not None:
        con._plays = {it["id"]: str(it["play_id"]) for it in items if it.get("play_id") is not None}
        if takes is not None:
            con.decided.settle(review.queue_keys(items, takes))
    return items, takes


def review_count(con, clock=None, fresh=False):
    """How many cards Review shows (the nav badge), cached a minute; None if the catalog can't say."""
    t = (clock or time.time)()
    at, n = con._review
    if fresh or at is None or t - at > 60:
        try:
            items, takes = queue_lists(con)
            n = review.queue_count(items, takes, con.decided) if items is not None else None
        except Exception:
            n = None
        con._review = (t, n)
    return n


def mark(con, op_id, raw, payload, f, note):
    """Remember an action taken from Review (or on a recording anywhere), so its card hides while it happens."""
    k = review.rec_key
    if op_id == "unfileTake" and (payload or {}).get("then") == "review":
        return                                          # it's for Review to decide: show it there now
    if op_id in ("fileTake", "deleteTake", "saveTakeSession", "unfileTake"):
        keys = [k(raw["take"])]
    elif op_id in ("labelPlay", "restorePlay"):
        keys = [k(raw["id"])]
    elif op_id == "joinPlays":
        keys = [k(raw["id"])] + [k(x) for x in (payload or {}).get("plays") or []]
    elif op_id == "answerReview":
        play = con._plays.get(raw["id"]) or (f.get("rec") if re.fullmatch(r"[0-9]{1,12}", f.get("rec", "")) else None)
        keys = [review.item_key(raw["id"])] + ([k(play)] if play else [])
    else:
        return
    quiet = op_id == "answerReview" and (payload or {}).get("answer") == "skip" and raw["id"].startswith("cand-")
    con.decided.add(keys, note, quiet=quiet)
    con._review = (None, None)


CHANGES_RECORDS = ("setCover", "updateRecord", "deleteRecord", "setLengths", "answerReview", "addRecord", "fileIntake")


def acted(con, op_id, raw, payload, f, note):
    """Any part's action went through: shelves, covers and track lists may have changed; Review hides its card."""
    if op_id in CHANGES_RECORDS:
        con.forget_catalog()
    if op_id == "fileIntake":
        review_count(con, fresh=True)
    mark(con, op_id, raw, payload, f, note)


# ---------- pages ----------

def _has(con):
    return set(con.parts)


def review_view(h, m):
    out = h.read("listReview")
    if out is None:
        return
    con, csrf = h.con, h.s["csrf"]
    items, takes = queue_lists(con, out["items"])
    ink = con.part("intake")
    ph, audio = (ink.review_photos(con) if ink else {}), {t["take"] for t in takes or []}
    if h.path == "/review.live":
        return h.send(200, review.review_live(items, csrf, con.tz, ph, audio, takes, con.albums(), con.decided,
                                              _has(con), lookups(con)))
    msg, err = h.msg()
    return h.send(200, h.page(review.review(items, csrf, con.tz, con.albums(), ph, audio, takes, con.decided,
                                            _has(con), lookups(con)), msg=msg, err=err, script=PLAN_JS))


def library_view(h, m):
    cat = h.read("getCatalog")
    if cat is None:
        return
    con, csrf, albums = h.con, h.s["csrf"], cat["albums"]
    msg, err = h.msg()
    if h.path == "/library":
        return h.send(200, h.page(library.library(albums, lookups(con), csrf), msg=msg, err=err))
    if h.path == "/library/shelf.live":
        return h.send(200, library.shelf_live(albums, h.arg("name"), csrf))
    return h.send(200, h.page(library.shelf_page(albums, h.arg("name"), csrf), msg=msg, err=err,
                              script=PLAN_JS + library.SHELF_JS))


def record_view(h, m):
    cat = h.read("getCatalog")
    if cat is None:
        return
    con, csrf = h.con, h.s["csrf"]
    msg, err = h.msg()
    try:
        code, rec = con.api("getRecord", id=h.arg("id"))
    except Exception as ex:
        return h.send(200, h.page(f'<p class="msg err">{e(ex)}</p>'))
    if code != 200:
        return h.send(404 if code == 404 else 200, h.page(
            f'<p><a href="/library">← Library</a></p><p class="msg err">{e((rec or {}).get("error", code))}</p>', msg=msg, err=err))
    have = [n for n in ("prints", "archive") if con.part(n)]
    recs = ""
    if have:
        plays, takes = _recordings(con, rec["id"])
        recs = library.recordings(rec, plays, takes, csrf, con.tz, have)
    return h.send(200, h.page(library.editor(rec, cat["albums"], csrf, recs, lookups(con)), msg=msg, err=err))


def _recordings(con, rid):
    """(the record's plays from the fingerprint store, its takes from the archive): each None when its component
    doesn't answer (or isn't configured). Asked together, so a host that's down costs one timeout, not two."""
    from concurrent.futures import ThreadPoolExecutor
    pr, ar = con.part("prints"), con.part("archive")
    with ThreadPoolExecutor(2) as ex:
        p = ex.submit(pr.record_plays, con, rid) if pr else None
        t = ex.submit(ar.record_takes, con, rid) if ar else None
        return (p.result() if p else None), (t.result() if t else None)


def find_view(h, m):
    """/find?item=&artist=&title=: search MusicBrainz / Discogs (or, lookups off, your records) to answer a review
    item or add a record. /library/lengths?id=: a record's track-length options."""
    con, csrf = h.con, h.s["csrf"]
    arg = lambda k: h.arg(k).strip()                   # noqa: E731
    msg, err = h.msg()
    try:
        if h.path == "/library/lengths":
            code, out = con.api("listLengthOptions", id=arg("id"))
            if code == 200:
                rc, rec = con.api("getRecord", id=arg("id"))
                out = {**out, "release": rec.get("release") if rc == 200 else None}
                return h.send(200, h.page(find.lengths_page(out, csrf, lookups(con)), msg=msg, err=err))
        else:
            if not arg("artist"):
                return h.send(200, h.page(find.find_page(None, csrf, arg("item") or None, arg("intake") or None, lookups(con),
                                                         guest=arg("guest") == "1"), msg=msg, err=err))
            code, out = con.api("searchSources", query={"artist": arg("artist"), "title": arg("title")})
            if code == 200:
                return h.send(200, h.page(find.find_page({**out, "artist": arg("artist"), "title": arg("title")}
                                                         if arg("intake") or not lookups(con) else out, csrf, arg("item") or None,
                                                         arg("intake") or None, lookups(con), guest=arg("guest") == "1"),
                                          msg=msg, err=err))
    except Exception as ex:
        return h.send(200, h.page(f'<p class="msg err">{e(ex)}</p>'))
    return h.send(200, h.page(f'<p class="msg err">{code}: {e((out or {}).get("error"))}</p>'))


def next_bare(h, m):
    """Working through the records without a cover: the next one's picker (in list order), or Review when done."""
    con = h.con
    after, (msg, err) = h.arg("after"), h.msg()
    bare = review.bare(con.albums())
    ids = [a["id"] for a in bare]
    if after in ids:                                   # skipped: the one after it
        ids = ids[ids.index(after) + 1:]
    elif after:                                        # just got a cover: the one that followed it
        albums = con.albums() or []
        key = next((review.bare_key(a) for a in albums if a["id"] == after), None)
        ids = [a["id"] for a in bare if key is None or review.bare_key(a) > key]
    tail = ("&err=1" if err else "") + ("&msg=" + urllib.parse.quote(msg) if msg else "")
    if not ids:
        done = (msg + " " if msg else "") + "That was the last record without a cover."
        return h.go("/review?msg=" + urllib.parse.quote(done))
    return h.go(_act("records", ids[0], "covers") + "?from=nocover" + tail)


def picker(h, m):
    """The cover picker: a record's cover options, one click each (the catalog fetches only what it listed)."""
    con, rid, came = h.con, urllib.parse.unquote(m["id"]), h.arg("from")
    msg, err = h.msg()
    try:
        code, out = con.api("listCoverOptions", id=rid)
        rc, rec = con.api("getRecord", id=rid)
    except Exception as ex:
        return h.send(200, h.page(f'<p class="msg err">{e(ex)}</p>'))
    if code != 200:
        return h.send(200, h.page(f'<p class="msg err">listCoverOptions: {code} {e((out or {}).get("error"))}</p>'))
    left = len(review.bare(con.albums())) if came == "nocover" else None
    return h.send(200, h.page(review.cover_picker(rec if rc == 200 else {"id": rid}, out["options"], h.s["csrf"], left,
                                                  came == "library", artwork_on(con.cfg)), msg=msg, err=err))


def forget_decided(h, m, f):
    keys = [x for x in f.get("key", "").split(",") if re.fullmatch(r"(rec|item):[A-Za-z0-9:._-]{1,200}", x)]
    h.con.decided.forget(*keys)
    h.con._review = (None, None)
    return h.go("/review?msg=" + urllib.parse.quote("Its card is back now; what you chose still happens."))


# ---------- the part ----------

NAV = [("Review", "/review", review_count), ("Library", "/library", None)]
GET = {r"/review(\.live)?": review_view, r"/library(/shelf(\.live)?)?": library_view, r"/library/record": record_view,
       r"/find|/library/lengths": find_view, r"/nocover/next": next_bare, r"/records/(?P<id>[^/]+)/covers": picker}
VIEWS = {"/review": "listReview", "/library": "getCatalog", "/library/record": "getCatalog"}
PICKERS = {r"/records/(?P<id>[^/]+)/covers": "listCoverOptions"}
POST = {r"/decided/forget": forget_decided}
DOWNLOADS = {r"/covers/(?P<file>[A-Za-z0-9._-]{1,80})": "getCover"}


def _edit(f):
    """The record editor's form -> an updateRecord body with only what changed (each field travels with its *_was)."""
    out = {}
    for k in ("artist", "title", "kind"):
        v = (f.get(k) or "").strip()
        if k in f and v and v != f.get(k + "_was", ""):
            out[k] = v
    if "rpm" in f and f["rpm"] != f.get("rpm_was", ""):
        out["rpm"] = int(f["rpm"]) if f["rpm"].isdigit() else f["rpm"]
    if "shelf" in f and f["shelf"].strip() != f.get("shelf_was", ""):
        out["shelf"] = f["shelf"].strip() or None
    if "shelf_pos" in f and f["shelf_pos"].strip() != f.get("shelf_pos_was", ""):
        v = f["shelf_pos"].strip()
        try:
            out["shelf_pos"] = float(v) if v else None
        except ValueError:
            out["shelf_pos"] = v                          # the contract says why it's wrong
    if "shelf" in out and out["shelf"] is None:
        out["shelf_pos"] = None                           # off the shelf: no position either
    side, text = (f.get("tracks_side") or "").strip().upper(), (f.get("tracks_text") or "").strip()
    if side and text and text != (f.get("tracks_was") or "").strip():    # one side's tracks, typed
        out["tracks"] = [{"side": side, "text": text}]
    rel = (f.get("release") or "").strip()
    if rel and rel != f.get("release_was", ""):
        from needlestack import cli
        try:
            rel = cli.release_ref(rel) if rel.startswith("https://") else rel
        except ValueError:
            pass
        out["release"] = rel
    return out


SIDES = "ABCDEFGH"


def _manual(f):
    """The Add-by-hand form -> a manual_record addRecord body: each side's textarea that has something in it."""
    out = {"artist": f.get("artist", "").strip(), "title": f.get("title", "").strip(), "kind": f.get("kind") or "LP",
           "sides": [{"side": s, "text": f["side_" + s].strip()} for s in SIDES if f.get("side_" + s, "").strip()]}
    if f.get("year", "").strip():
        out["year"] = f["year"].strip()
    return out


def _lib_back(m, f):
    """Where a Library change returns: the page it came from (a Library page only), else the record's editor."""
    b = f.get("back") or ""
    if re.fullmatch(r"/library(/shelf|/record|/lengths)?(\?[A-Za-z0-9%=&._~+-]*)?", b):
        return b
    return "/library/record?id=" + urllib.parse.quote(m["id"], safe="")


def _record(f):
    if f.get("ref", "").strip():                             # picked on /find, or a pasted MusicBrainz / Discogs link
        side = f.get("side", "").strip().upper()
        return {"answer": "record", "record": {"ref": f["ref"].strip(), **({"side": side} if side else {})}}
    if f.get("record_id"):                                   # a button naming a catalog record (and side)
        rec = {"record_id": f["record_id"].strip()}
        side = f.get("side", "").strip().upper()
        return {"answer": "record", "record": {**rec, **({"side": side} if side else {})}}
    rec = {"artist": f.get("artist", "").strip(), "title": f.get("title", "").strip()}
    side = f.get("side", "").strip().upper()
    if side:
        rec["side"] = side
    return {"answer": "record", "record": rec}


def _answer(f):
    """A review answer from a form: a record (or a guest's record, when one is named), else the word."""
    a = f.get("answer", "")
    if a == "record" or (a == "guest" and any(f.get(k, "").strip() for k in ("ref", "record_id", "artist", "title"))):
        return {**_record(f), "answer": a}
    return {"answer": a}


def _cover_back(m, f):
    if f.get("from") == "nocover":
        return "/nocover/next?after=" + urllib.parse.quote(m["id"], safe="")
    if f.get("from") == "library":
        return "/library/record?id=" + urllib.parse.quote(m["id"], safe="")
    return "/review"


REC = r"/records/(?P<id>[^/]+)"
ACTIONS = {
    r"/lookups": ("lookupRecord", lambda m, f: {}, lambda f: {"for": "review:" + f.get("item", ""), "item": f.get("item", "")}, "/review"),
    r"/records": ("addRecord", lambda m, f: {}, lambda f: _manual(f) if "manual" in f else {"url": f.get("url", "").strip()},
                  lambda m, f: "/library" if "manual" in f else "/find"),
    r"/review/(?P<id>[^/]+)/answer": ("answerReview", lambda m, f: {"id": m["id"]},
                                      _answer, "/review"),
    REC + "/cover": ("setCover", lambda m, f: {"id": m["id"]}, lambda f: {"option": f.get("option", "")}, _cover_back),
    REC: ("updateRecord", lambda m, f: {"id": m["id"]}, _edit, _lib_back),
    REC + "/lengths": ("setLengths", lambda m, f: {"id": m["id"]},
                       lambda f: {"option": f.get("option", ""), "mode": f.get("mode") or "fill"},
                       lambda m, f: "/library/lengths?id=" + urllib.parse.quote(m["id"], safe="")),
    REC + "/delete": ("deleteRecord", lambda m, f: {"id": m["id"]}, lambda f: None, "/library"),
}
NOTHING = {"updateRecord": "Nothing changed."}         # an empty body: nothing to send
DONE = {"answerReview": "Answered.", "lookupRecord": "Looking it up: what it finds appears on the card in a moment.",
        "setCover": "Cover changed.", "updateRecord": "Saved.", "deleteRecord": "Removed.", "setLengths": "Lengths set.",
        "addRecord": "Added."}


def retry(op_id, raw, f, back):
    """Where a failed action goes: a cover pick stays on its picker."""
    if op_id == "setCover":
        return _act("records", raw["id"], "covers") + (f"?from={f['from']}" if f.get("from") in ("nocover", "library") else "")
    return back


def after(h, op_id, code, payload, out, raw, f, back):
    """The notes that depend on what was answered. -> (note or None for the usual one, back)."""
    ok = 200 <= code < 300
    if op_id == "answerReview":
        review_count(h.con, fresh=True)
    if ok and op_id == "answerReview":
        r = (out or {}).get("record")
        return (f"Labelled as {r['artist']} - {r['title']}, a guest's record (kept out of your collection)."
                if r and out.get("answer") == "guest"
                else f"Confirmed: {r['artist']} - {r['title']}." if r and payload.get("record", {}).get("record_id")
                else f"Filed as {r['artist']} - {r['title']}." if r
                else {"undo": "Undone: removed from the catalog.", "guest": "Marked as a guest's record.",
                      "skip": "Skipped.", "not_mine": "Marked not yours."}.get((out or {}).get("answer"), "Answered.")), back
    if ok and op_id == "setCover":
        return f"Cover set: {out['artist']} – {out['title']}.", back
    if ok and op_id == "updateRecord":
        if "tracks" in payload:
            return f"Side {payload['tracks'][0]['side']}'s tracks saved: {out['artist']} – {out['title']}.", back
        return (f"Moved: {out['title']}." if set(payload) == {"shelf_pos"} else f"Saved: {out['artist']} – {out['title']}."), back
    if ok and op_id == "addRecord":
        return (f"Added: {out.get('artist')} – {out.get('title')}.",
                "/library/record?id=" + urllib.parse.quote(out.get("record_id") or out.get("id") or "", safe=""))
    if code == 409 and op_id == "addRecord":
        return f"{(out or {}).get('error', 'already in the catalog')}", back
    if ok and op_id == "setLengths":
        n = len(out.get("changed") or [])
        return (f"{n} track length{'' if n == 1 else 's'} set." if n else "Nothing changed: those tracks already had lengths."), back
    if ok and op_id == "deleteRecord":
        return f"Removed from the catalog: {out['artist']} – {out['title']}.", back
    if op_id == "setCover":                           # a failed pick: stay on the picker to try another
        return None, retry(op_id, raw, f, back)
    return None, back
