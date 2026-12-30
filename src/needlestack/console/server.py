"""The console's HTTP server. Every state-changing route is declared in ACTIONS against exactly one API operation;
reads are declared in VIEWS. Run: python -m needlestack.console.server [--listen 0.0.0.0:8090]"""
from __future__ import annotations

import argparse
import os
import re
import sys
import urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import needlestack.contracts as vc

from . import components, find, intake, library, pages
from .plan import PlanStore, plan_items, span
from .client import Api
from .guard import Backoff, Guard, Sessions, passphrase_ok

COOKIE = "ns_console"
BODY_MAX = 4096
UPLOAD_MAX = 30 << 20                                   # one photo, straight from a phone camera


def _act(*parts):
    return pages._act(*parts)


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
    rel = (f.get("release") or "").strip()
    if rel and rel != f.get("release_was", ""):
        from needlestack import cli
        try:
            rel = cli.release_ref(rel) if rel.startswith("https://") else rel
        except ValueError:
            pass
        out["release"] = rel
    return out


def _intake_body(f):
    """The intake record form -> an updateIntake / fileIntake body: what the form carries (empty clears)."""
    out = {}
    for k in ("artist", "title", "label", "catno", "shelf"):
        if k in f:
            out[k] = f[k].strip() or None
    if f.get("kind"):
        out["kind"] = f["kind"]
    if f.get("ref", "").strip():                             # fileIntake: picked from its lookup, a link, or "printed"
        out["ref"] = f["ref"].strip()
    if f.get("played_side", "").strip():
        out["played_side"] = f["played_side"].strip().upper()
    sides = {}
    for k, v in f.items():
        what, _, item = k.partition("_")
        if what in ("side", "title") and item.isdigit():
            sides.setdefault(int(item), {"item": int(item)})
            if what == "side" and v.strip():
                sides[int(item)]["side"] = v.strip().upper()
            elif what == "title":
                sides[int(item)]["title"] = v.strip() or None
    if sides:
        out["sides"] = [sides[i] for i in sorted(sides)]
    return out


def _intake_back(m, f):
    """Intake forms return to Intake, or to Review when the photo was taken from a Review card."""
    return "/review" if f.get("from") == "review" else "/intake"


def _lib_back(m, f):
    """Where a Library change returns: the page it came from (a Library page only), else the record's editor."""
    b = f.get("back") or ""
    if re.fullmatch(r"/library(/shelf|/record|/lengths)?(\?[A-Za-z0-9%=&._~+-]*)?", b):
        return b
    return "/library/record?id=" + urllib.parse.quote(m["id"], safe="")


def _rec_back(m, f):
    """Where a take / play change returns: the Library record page or the Unfiled page it came from (only those),
    else the Library."""
    b = f.get("back") or ""
    return b if re.fullmatch(r"/library/record\?id=[A-Za-z0-9%._~+-]+|/unfiled|/review", b) else "/library"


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


def _join_body(f):
    """joinPlays from a form: plays = "511,512", record_id and side optional."""
    plays = [int(x) for x in f.get("plays", "").replace(" ", "").split(",") if x.isdigit()][:20]
    return {"plays": plays, **({"record_id": f["record_id"]} if f.get("record_id") else {}),
            **({"side": f["side"].strip().upper()[:8]} if f.get("side", "").strip() else {})}


# route pattern -> (operationId, path params from the match, body from the form, page to return to)
ACTIONS = {
    r"/lookups": ("lookupRecord", lambda m, f: {}, lambda f: {"for": "review:" + f.get("item", ""), "item": f.get("item", "")}, "/review"),
    r"/records": ("addRecord", lambda m, f: {}, lambda f: {"url": f.get("url", "").strip()}, "/find"),
    r"/party": ("setParty", lambda m, f: {}, lambda f: {"prep": f["prep"] == "on"} if "prep" in f else {"mode": f.get("mode", "")}, "/requests"),
    r"/requests/(?P<id>[^/]+)/fill": ("fillRequest", lambda m, f: {"id": m["id"]}, lambda f: {"how": f.get("how", "")}, "/requests"),
    r"/party/requests": ("hostRequest", lambda m, f: {}, lambda f: {"record_id": f.get("record_id", "").strip()}, "/requests"),
    r"/requests/(?P<id>[^/]+)/drop": ("dropRequest", lambda m, f: {"id": m["id"]}, lambda f: None, "/requests"),
    r"/questions/(?P<id>[^/]+)/answer": ("answerQuestion", lambda m, f: {"id": m["id"]},
                                         lambda f: _record(f) if f.get("answer") == "record" else {"answer": f.get("answer", "")}, "/questions"),
    r"/candidates/(?P<id>[^/]+)/confirm": ("confirmCandidate", lambda m, f: {"id": m["id"]}, lambda f: None, "/candidates"),
    r"/candidates/(?P<id>[^/]+)/reject": ("rejectCandidate", lambda m, f: {"id": m["id"]}, lambda f: None, "/candidates"),
    r"/review/(?P<id>[^/]+)/answer": ("answerReview", lambda m, f: {"id": m["id"]},
                                      lambda f: _record(f) if f.get("answer") == "record" else {"answer": f.get("answer", "")}, "/review"),
    r"/records/(?P<id>[^/]+)/cover": ("setCover", lambda m, f: {"id": m["id"]}, lambda f: {"option": f.get("option", "")},
                                      lambda m, f: "/nocover/next?after=" + urllib.parse.quote(m["id"], safe="")
                                      if f.get("from") == "nocover" else "/library/record?id=" + urllib.parse.quote(m["id"], safe="")
                                      if f.get("from") == "library" else "/review"),
    r"/records/(?P<id>[^/]+)": ("updateRecord", lambda m, f: {"id": m["id"]}, _edit, _lib_back),
    r"/records/(?P<id>[^/]+)/lengths": ("setLengths", lambda m, f: {"id": m["id"]},
                                        lambda f: {"option": f.get("option", ""), "mode": f.get("mode") or "fill"},
                                        lambda m, f: "/library/lengths?id=" + urllib.parse.quote(m["id"], safe="")),
    r"/records/(?P<id>[^/]+)/delete": ("deleteRecord", lambda m, f: {"id": m["id"]}, lambda f: None, "/library"),
    r"/intake/(?P<id>[0-9]+)": ("updateIntake", lambda m, f: {"id": m["id"]}, _intake_body, _intake_back),
    r"/intake/(?P<id>[0-9]+)/file": ("fileIntake", lambda m, f: {"id": m["id"]}, _intake_body, _intake_back),
    r"/intake/(?P<id>[0-9]+)/merge": ("mergeIntake", lambda m, f: {"id": m["id"]},
                                      lambda f: {"with": int(f["with"]) if f.get("with", "").isdigit() else f.get("with")}, "/intake"),
    r"/intake/(?P<id>[0-9]+)/dismiss": ("dismissIntake", lambda m, f: {"id": m["id"]}, lambda f: None, "/intake"),
    r"/intake/items/(?P<id>[0-9]+)/rotate": ("rotateIntakeItem", lambda m, f: {"id": m["id"]},
                                             lambda f: {"by": int(f["by"]) if f.get("by", "").isdigit() else f.get("by")}, _intake_back),
    r"/intake/items/(?P<id>[0-9]+)/read": ("readIntakeItem", lambda m, f: {"id": m["id"]}, lambda f: None, _intake_back),
    r"/intake/items/(?P<id>[0-9]+)/split": ("splitIntakeItem", lambda m, f: {"id": m["id"]}, lambda f: None, "/intake"),
    r"/intake/photos/(?P<id>[0-9]+)/retry": ("retryIntakePhoto", lambda m, f: {"id": m["id"]}, lambda f: None, "/intake"),
    r"/sessions": ("startSession", lambda m, f: {}, lambda f: {"title": f["title"].strip()} if f.get("title", "").strip() else {}, "/sessions"),
    r"/sessions/current/stop": ("stopSession", lambda m, f: {}, lambda f: None, "/sessions"),
    r"/sessions/(?P<id>[0-9]{8}-[0-9]{6})/share": ("shareSession", lambda m, f: {"id": m["id"]}, lambda f: None, "/sessions"),
    r"/sessions/(?P<id>[0-9]{8}-[0-9]{6})/share/delete": ("unshareSession", lambda m, f: {"id": m["id"]}, lambda f: None, "/sessions"),
    r"/sessions/(?P<id>[0-9]{8}-[0-9]{6})/delete": ("deleteSession", lambda m, f: {"id": m["id"]}, lambda f: None, "/sessions"),
    r"/takes/(?P<take>[A-Za-z0-9_-]{1,64})/pin": ("pinTake", lambda m, f: {"take": m["take"]}, lambda f: None, _rec_back),
    r"/takes/(?P<take>[A-Za-z0-9_-]{1,64})/pin/delete": ("unpinTake", lambda m, f: {"take": m["take"]}, lambda f: None, _rec_back),
    r"/takes/(?P<take>[A-Za-z0-9_-]{1,64})/delete": ("deleteTake", lambda m, f: {"take": m["take"]}, lambda f: None, _rec_back),
    r"/plays/(?P<id>[0-9]{1,12})/reject": ("rejectPlay", lambda m, f: {"id": m["id"]},
                                          lambda f: {"reason": f["reason"].strip()[:200]} if f.get("reason", "").strip() else {}, _rec_back),
    r"/plays/(?P<id>[0-9]{1,12})/restore": ("restorePlay", lambda m, f: {"id": m["id"]}, lambda f: None, _rec_back),
    r"/takes/(?P<take>[A-Za-z0-9_-]{1,64})/session": ("saveTakeSession", lambda m, f: {"take": m["take"]},
                                                      lambda f: {"title": f["title"].strip()[:200]} if f.get("title", "").strip() else {}, "/review"),
    r"/takes/(?P<take>[A-Za-z0-9_-]{1,64})/file": ("fileTake", lambda m, f: {"take": m["take"]}, lambda f: None, "/review"),
    r"/takes/(?P<take>[A-Za-z0-9_-]{1,64})/unfile": ("unfileTake", lambda m, f: {"take": m["take"]},
                                                     lambda f: {"then": f["then"] if f.get("then") in ("review", "session", "delete") else "review"},
                                                     _rec_back),
    r"/plays/(?P<id>[0-9]{1,12})/join": ("joinPlays", lambda m, f: {"id": m["id"]}, _join_body, "/review"),
    r"/plays/(?P<id>[0-9]{1,12})/label": ("labelPlay", lambda m, f: {"id": m["id"]},
                                         lambda f: {"record_id": f.get("record_id", ""), **({"side": f["side"].strip().upper()[:8]}
                                                    if f.get("side", "").strip() else {})}, "/review"),
}
# a component's action (runComponentAction at that component's URL; the console's own card answers in-process)
COMPONENT_ACTION = (r"/components/(?P<name>[a-z][a-z0-9-]{0,39})/(?P<action>[a-z][a-z0-9-]{0,39})", "runComponentAction")
# console-local routes (the set planner): private state, never an API operation -> (what, page to return to)
LOCAL_ACTIONS = {r"/plan/add": "add", r"/plan/clear": "clear", r"/plan/order": "order", r"/plan/(?P<id>[^/]+)/(?P<op>up|down|remove)": "item"}
VIEWS = {"/requests": "getNow", "/requests.live": "getNow", "/review": "listReview", "/review.live": "listReview", "/library": "getCatalog", "/library/shelf": "getCatalog",
         "/library/shelf.live": "getCatalog", "/library/record": "getCatalog", "/intake": "listIntake", "/intake.live": "listIntake", "/questions": "listQuestions", "/candidates": "listCandidates",
         "/sessions": "listSessions", "/sessions.live": "listSessions"}
DOWNLOADS = {r"/sessions/(?P<id>[0-9]{8}-[0-9]{6})/audio": "getSessionAudio", r"/sessions/(?P<id>[0-9]{8}-[0-9]{6})/cue": "getSessionCue",
             r"/covers/(?P<file>[A-Za-z0-9._-]{1,80})": "getCover", r"/intake/crops/(?P<file>[0-9]+-r[0-9]{1,3}\.jpg)": "getIntakeCrop",
             r"/takes/(?P<take>[A-Za-z0-9_-]{1,64})/audio": "getTakeAudio"}
# admin reads with a path parameter (each one page): console path -> operationId
PICKERS = {r"/records/(?P<id>[^/]+)/covers": "listCoverOptions"}
DONE = {"setParty": "Requests are now {mode}.", "fillRequest": "On deck: the identifier will expect it.", "fillRequest:archive": "Playing it from the archive.", "dropRequest": "Request declined.", "hostRequest": "Added to the queue.",
        "answerQuestion": "Answered.", "confirmCandidate": "Added to the catalog.", "rejectCandidate": "Marked not yours.",
        "answerReview": "Answered.", "lookupRecord": "Looking it up: what it finds appears on the card in a moment.", "setCover": "Cover changed.", "updateRecord": "Saved.", "deleteRecord": "Removed.", "setLengths": "Lengths set.", "addRecord": "Added.",
        "updateIntake": "Saved.", "fileIntake": "Filed.", "mergeIntake": "Joined: one record now.", "dismissIntake": "Set aside.",
        "rotateIntakeItem": "Turned.", "readIntakeItem": "Reading it again…", "splitIntakeItem": "Split into a record of its own.",
        "retryIntakePhoto": "Reading the photo again…",
        "startSession": "Recording. Stop it here (or: needlestack session stop) when you're done.",
        "stopSession": "Stopped. Chapters are being built; the download appears below in a moment.",
        "deleteSession": "Session deleted.",
        "shareSession": "Share link ready: anyone with it can listen and download until you stop sharing.",
        "unshareSession": "Stopped sharing: that link no longer works.",
        "pinTake": "Chosen as the master: the archive keeper makes it so within a few minutes, and the music library follows.",
        "unpinTake": "The archive keeper chooses this side's master again (on its next run).",
        "deleteTake": "Moved to the archive's trash now: deleted for good after the trash's time limit.",
        "saveTakeSession": "Copying it to Sessions: there in a minute or two (longer for a long one), then it leaves Review.",
        "unfileTake:review": "Not this record: its play is set aside now, and the recording is in Review now: name it, keep "
                             "it or delete it there.",
        "unfileTake:session": "Not this record: its play is set aside now; the recording is being copied to Sessions (a "
                              "minute or two, longer for a long one), then it leaves the archive.",
        "unfileTake:delete": "Not this record: its play is set aside and the recording moved to the archive's trash, now.",
        "fileTake": "Filed under its side now. The music library picks it up within 5 minutes.",
        "labelPlay": "Named. Its recording is filed under that side at the archive keeper's next run (within 5 minutes); "
                     "until then its card says so.",
        "joinPlays": "Joined into one play. The recordings are spliced into one at the archive keeper's next run (within "
                     "5 minutes); until then the cards say so.",
        "restorePlay": "Brought back and judged again. If it carries a record side, its recording is filed at the archive "
                       "keeper's next run (within 5 minutes); until then its card says so.",
        "rejectPlay": "Set aside: its prints no longer count."}


class Console:
    RECORDED_S = 30.0                                  # how long the archive's list of unfiled takes is reused

    def recorded(self):
        """Take ids the archive has an unfiled recording of (Review shows a player for those plays); empty when the
        archive doesn't answer. Cached briefly: Review refreshes every few seconds."""
        import time
        hit = getattr(self, "_recorded", None)
        if hit and time.monotonic() - hit[0] < self.RECORDED_S:
            return hit[1]
        try:
            code, out = self.api("listIncoming")
            ids = {t["take"] for t in out["takes"]} if code == 200 else set()
        except Exception:
            ids = set()
        self._recorded = (time.monotonic(), ids)
        return ids

    def __init__(self, cfg, api, passphrase):
        c = cfg["console"]
        self.cfg, self.api, self.passphrase = cfg, api, passphrase
        self.title, self.tz = c["title"], cfg["site"]["timezone"]
        self.guard = Guard(c["allow"], c["trusted_proxies"])
        self.sessions = Sessions(c["session_hours"],               # kept beside the planner: logins survive restarts
                                 path=Path(c["plan_file"]).with_name("sessions.json") if c["plan_file"] else None)
        self.backoff = Backoff()
        self._tracks = {}                                   # record id -> (fetched at, tracks or None, gone from the catalog)
        self._catalog = (None, None)                        # (fetched at, albums or None): for where requests are shelved
        self.plan = PlanStore(c["plan_file"])
        self._open, self._gone = {}, {}                     # requests seen open / seen leaving: for re-adding
        self.changeover_s = c["changeover_s"]
        self._review = (None, None)                         # (fetched at, how many items wait)
        from .decided import Decided
        self.decided = Decided(Path(c["plan_file"]).with_name("decided.json"))   # decision 88: hide what you acted on
        self._plays = {}                                    # review item id -> its play id (from the last listReview)
        self.board = components.Board(cfg)

    def review_count(self, clock=None, fresh=False):
        """How many cards Review shows (the nav badge), cached a minute; None if the catalog can't say."""
        import time
        t = (clock or time.time)()
        at, n = self._review
        if fresh or at is None or t - at > 60:
            try:
                items, takes = self.queue_lists()
                n = pages.queue_count(items, takes, self.decided) if items is not None else None
            except Exception:
                n = None
            self._review = (t, n)
        return n

    def queue_lists(self, items=None):
        """(review items or None, unfiled takes or None): both lists Review is made of. Settles what you decided when
        both were read (a card that's gone is done)."""
        if items is None:
            code, out = self.api("listReview")
            items = out["items"] if code == 200 else None
        try:
            code, inc = self.api("listIncoming")
            takes = inc["takes"] if code == 200 else None
        except Exception:
            takes = None
        if items is not None:
            self._plays = {it["id"]: str(it["play_id"]) for it in items if it.get("play_id") is not None}
            if takes is not None:
                self.decided.settle(pages.queue_keys(items, takes))
        return items, takes

    def mark(self, op_id, raw, payload, f, note):
        """Remember an action taken from Review (or on a recording anywhere), so its card hides while it happens."""
        k = pages.rec_key
        if op_id == "unfileTake" and (payload or {}).get("then") == "review":
            return                                          # it's for Review to decide: show it there now
        if op_id in ("fileTake", "deleteTake", "saveTakeSession", "unfileTake"):
            keys = [k(raw["take"])]
        elif op_id in ("labelPlay", "restorePlay"):
            keys = [k(raw["id"])]
        elif op_id == "joinPlays":
            keys = [k(raw["id"])] + [k(x) for x in (payload or {}).get("plays") or []]
        elif op_id == "answerReview":
            play = self._plays.get(raw["id"]) or (f.get("rec") if re.fullmatch(r"[0-9]{1,12}", f.get("rec", "")) else None)
            keys = [pages.item_key(raw["id"])] + ([k(play)] if play else [])
        elif op_id in ("confirmCandidate", "rejectCandidate"):
            keys = [pages.item_key("cand-" + raw["id"])]
        else:
            return
        quiet = op_id == "answerReview" and (payload or {}).get("answer") == "skip" and raw["id"].startswith("cand-")
        self.decided.add(keys, note, quiet=quiet)
        self._review = (None, None)

    @staticmethod
    def record_of(r):
        """The catalog record a request (or on deck) names, or None for a request for something not in the catalog."""
        return r.get("record_id") or (r["id"] if re.match(r"^[a-z][a-z0-9]*:.+$", r["id"]) else None)

    def tracks(self, rid, clock=None):
        """(tracks or None, gone) for a record, from the catalog (getRecord), cached: lengths rarely change and the
        requests view refreshes every few seconds. gone = the catalog says there's no such record (404)."""
        import time
        t = (clock or time.time)()
        hit = self._tracks.get(rid)
        if hit is None or t - hit[0] > (600 if hit[1] is not None else 60):
            try:
                code, rec = self.api("getRecord", id=rid)
                hit = (t, rec["tracks"] if code == 200 else None, code == 404)
            except Exception:
                hit = (t, None, False)
            self._tracks[rid] = hit
        return hit[1], hit[2]

    def _reqs(self, now):
        return (now.get("requests") or []) + ([now["on_deck"]] if now.get("on_deck") else [])

    def tracks_for(self, now, clock=None):
        """{request id: tracks} for every request (and on deck) naming a catalog record the catalog can describe."""
        out = {}
        for r in self._reqs(now):
            rid = self.record_of(r)
            if rid:
                ts = self.tracks(rid, clock)[0]
                if ts:
                    out[r["id"]] = ts
        return out

    def sides_for(self, now, clock=None):
        """Side times of each requested record ({request id: side_times}). A record the catalog can't give stays blank."""
        return {k: pages.side_times(ts) for k, ts in self.tracks_for(now, clock).items()}

    def plan_for(self, now, clock=None):
        """The plan as shown: entries whose request is gone (played after "I'll put these on", declined, dropped) or
        whose record left the catalog drop off. Pruned only while a party is on (otherwise the queue is just hidden)."""
        import time
        t = (clock or time.time)()
        live = {r["id"]: r for r in self._reqs(now)}
        if now.get("party"):
            keep = {k for k, r in live.items() if not (self.record_of(r) and self.tracks(self.record_of(r), clock)[1])}
            self.plan.prune(keep)
        items = [it for it in self.plan.items() if it["request_id"] in live]
        tracks = {it["record_id"]: self.tracks(it["record_id"], clock)[0] for it in items}
        return plan_items(items, tracks, t, self.changeover_s)

    def plan_put(self, now, f, clock=None):
        """Add (or change) a request's planned range. -> (ok, message)."""
        rid = (f.get("request_id") or "").strip()
        r = next((x for x in now.get("requests") or [] if x["id"] == rid), None)
        if r is None:
            return False, "That request isn't waiting any more."
        rec = self.record_of(r)
        ts = self.tracks(rec, clock)[0] if rec else None
        if not ts:
            return False, "No track list for that record: put it on, or decline."
        side, frm, to = (f.get(k, "").strip() for k in ("side", "from", "to"))
        picked = span(ts, side, frm, to)
        if picked is None:
            return False, "Pick From and To on the same side, From first (a range never crosses sides)."
        known = any(it["request_id"] == rid for it in self.plan.items())
        self.plan.put({"request_id": rid, "record_id": rec, "side": side, "from": frm, "to": to,
                       "artist": r["artist"], "title": r["title"]})
        what = f"{r['artist']} - {r['title']}, {frm}" + (f"–{to}" if to != frm else "")
        return True, ("Changed: " if known else "Planned: ") + what + "."

    def albums(self, clock=None):
        """The catalog's records (getCatalog), cached 10 min (1 min after a failure); None if it can't be read."""
        import time
        t = (clock or time.time)()
        at, albums = self._catalog
        if at is None or t - at > (600 if albums is not None else 60):
            try:
                code, cat = self.api("getCatalog")
                albums = cat["albums"] if code == 200 else None
            except Exception:
                albums = None
            self._catalog = (t, albums)
        return albums

    def gone_for(self, now, clock=None, keep_s=7200, most=8):
        """Requests that left the queue recently (played, declined, dropped), newest first, for one-click re-adding.
        Remembered by this console from what it has seen; only while a party is on (otherwise the queue is hidden)."""
        import time
        t = (clock or time.time)()
        if not now.get("party"):
            return []
        live = {r["id"]: r for r in self._reqs(now)}
        for rid, r in self._open.items():
            if rid not in live and self.record_of(r):
                self._gone[rid] = (r, t)
        for rid in live:
            self._gone.pop(rid, None)
        self._open = live
        self._gone = {k: v for k, v in self._gone.items() if t - v[1] <= keep_s}
        return [r for r, _ in sorted(self._gone.values(), key=lambda x: -x[1])][:most]

    def where_for(self, now, clock=None):
        """Where each requested record is shelved ("Shelf · between X and Y"), from the catalog (getCatalog: one call
        for every record and its neighbours), cached 10 min (1 min after a failure). Unshelved records stay blank."""
        import time
        t = (clock or time.time)()
        reqs = (now.get("requests") or []) + ([now["on_deck"]] if now.get("on_deck") else [])
        if not reqs:
            return {}
        albums = self.albums(clock)
        if not albums:
            return {}
        by_id = {a["id"]: a for a in albums}
        out = {}
        for r in reqs:
            rid = r.get("record_id") or r["id"]
            w = pages.where(by_id.get(rid), albums)
            if w:
                out[r["id"]] = w
        return out


def make_handler(con):
    class H(BaseHTTPRequestHandler):
        server_version = "needlestack-console"

        def log_message(self, fmt, *a):
            pass

        # ---------- plumbing ----------
        def _send(self, code, body="", ctype="text/html; charset=utf-8", headers=()):
            data = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "same-origin")   # no-referrer makes browsers send Origin: null on form POSTs
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                             "img-src 'self' https: data:; media-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'")
            for k, v in headers:
                self.send_header(k, v)
            renew = getattr(self, "renew_cookie", None)
            if renew and not any(k == "Set-Cookie" for k, _ in headers):
                self.send_header("Set-Cookie", renew)             # a renewed session: its cookie lasts as long again
            self.end_headers()
            self.wfile.write(data)

        def _page(self, body, **k):
            return pages.page(con.title, body, review_n=con.review_count(), **k)

        def _go(self, where, cookie=None):
            hs = [("Location", where)] + ([("Set-Cookie", cookie)] if cookie else [])
            self._send(303, "", headers=hs)

        def _allowed(self):
            self.ip = con.guard.client(self.client_address[0], dict(self.headers.items()))
            if self.ip is None:
                self._send(404, "Not found")              # say nothing about being a console
                return False
            return True

        def _session(self):
            c = SimpleCookie(self.headers.get("Cookie") or "")
            self.sid = c[COOKIE].value if COOKIE in c else None
            s = con.sessions.get(self.sid)
            self.renew_cookie = None
            if s and s.pop("renew", False):
                self.renew_cookie = f"{COOKIE}={self.sid}; HttpOnly; SameSite=Strict; Path=/; Max-Age={con.sessions.ttl}"
            return s

        def _form(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > BODY_MAX:
                return None
            return {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(n).decode(errors="replace"), keep_blank_values=True).items()}

        def _same_origin(self):
            """The browser says the request came from this site. Sec-Fetch-Site (set by the browser, not by page
            script) wins when present; else Origin must match Host. Origin "null" (privacy modes, some referrer
            policies) is not same-origin unless Sec-Fetch-Site says so. No header at all = a non-browser client."""
            site = self.headers.get("Sec-Fetch-Site")
            if site is not None:
                return site in ("same-origin", "none")
            o = self.headers.get("Origin")
            return o is None or urllib.parse.urlsplit(o).netloc == (self.headers.get("Host") or "")

        def _msg(self):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            return (q.get("msg") or [None])[0], (q.get("err") or ["0"])[0] == "1"

        # ---------- GET ----------
        def do_GET(self):
            if not self._allowed():
                return
            path = urllib.parse.urlsplit(self.path).path
            if path == "/health":
                return self._send(200, '{"ok": true}', "application/json")
            if path == "/login":
                return self._send(200, pages.login(con.title))
            s = self._session()
            if not s:
                return self._go("/login")
            if path == "/":
                return self._go("/requests")
            for pat, op_id in DOWNLOADS.items():
                m = re.fullmatch(pat, path)
                if m:
                    return self._download(op_id, **m.groupdict())
            if path == "/nocover/next":
                return self._next_bare(s)
            if path in ("/find", "/library/lengths"):
                return self._find(path, s)
            for pat, op_id in PICKERS.items():
                m = re.fullmatch(pat, path)
                if m:
                    q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                    return self._picker(op_id, urllib.parse.unquote(m["id"]), s, (q.get("from") or [""])[0])
            if path in ("/components", "/components.live"):
                probes = con.board.read()
                if path == "/components.live":
                    return self._send(200, components.live(con.board.targets, probes, s["csrf"]))
                msg, err = self._msg()
                return self._send(200, self._page(components.page(con.board.targets, probes, s["csrf"]), msg=msg, err=err,
                                                  refresh="/components.live", wide=True))
            if path == "/unfiled":                       # decision 88: one queue
                q = urllib.parse.urlsplit(self.path).query
                return self._go("/review" + ("?" + q if q else ""))
            if path not in VIEWS:
                return self._send(404, self._page("<p>Not here.</p>"))
            msg, err = self._msg()
            try:
                code, out = con.api(VIEWS[path])
            except Exception as ex:                    # a component down: say so, keep the console up
                return self._send(200, self._page(f'<p class="msg err">{pages.e(ex)}</p>'))
            if code != 200:
                body = f'<p class="msg err">{pages.e(VIEWS[path])}: {code} {pages.e((out or {}).get("error"))}</p>'
                return self._send(200, self._page(body))
            if path in ("/requests", "/requests.live"):
                tracks = con.tracks_for(out)
                live = pages.requests_live(out, s["csrf"], con.tz, {k: pages.side_times(v) for k, v in tracks.items()},
                                           con.where_for(out), tracks, con.plan_for(out), con.gone_for(out))
                if path == "/requests.live":
                    return self._send(200, live)
                add = pages.add_request(con.albums(), s["csrf"]) if out.get("party") else ""
                return self._send(200, self._page(f'{add}<div id="live">{live}</div>', msg=msg, err=err,
                                                  refresh="/requests.live", script=pages.PLAN_JS, wide=True))
            if path in ("/intake", "/intake.live"):
                lks = self._lookups("intake")
                if path == "/intake.live":
                    return self._send(200, intake.intake_live(out, s["csrf"], lks))
                shelves = sorted({a["shelf"] for a in con.albums() or [] if a.get("shelf")}, key=str.lower)
                return self._send(200, self._page(intake.intake_page(out, s["csrf"], shelves, lks), msg=msg, err=err,
                                                  script=pages.PLAN_JS, wide=True))
            if path.startswith("/library"):
                return self._library(path, out, s, msg, err)
            if path in ("/review", "/review.live"):
                items, takes = con.queue_lists(out["items"])
                ph, audio = self._review_photos(), {t["take"] for t in takes or []}
                if path == "/review.live":
                    return self._send(200, pages.review_live(items, s["csrf"], con.tz, ph, audio, takes, con.albums(), con.decided))
                return self._send(200, self._page(pages.review(items, s["csrf"], con.tz, con.albums(), ph, audio, takes, con.decided),
                                                  msg=msg, err=err, script=pages.PLAN_JS))
            if path == "/questions":
                return self._send(200, self._page(pages.questions(out["questions"], s["csrf"]), msg=msg, err=err))
            if path == "/sessions.live":
                return self._send(200, pages.sessions_live(out, s["csrf"], con.tz))
            if path == "/sessions":
                return self._send(200, self._page(pages.sessions(out, s["csrf"], con.tz, con.cfg["console"]["share_base"]), msg=msg, err=err,
                                                  refresh="/sessions.live" if out.get("recording") else None))
            return self._send(200, self._page(pages.candidates(out["candidates"], s["csrf"]), msg=msg, err=err))

        def _lookups(self, kind):
            """{intake record id: its lookup} (the catalog's listLookups); {} when it can't be read."""
            try:
                code, out = con.api("listLookups")
            except Exception:
                return {}
            if code != 200:
                return {}
            return {d["intake"]: d for d in out["lookups"] if d["for"].startswith(kind + ":") and d.get("intake")}

        def _review_photos(self):
            """Photos taken from Review cards: {item id: {"records": what was read, "pending": photos not read yet}}."""
            try:
                code, page = con.api("listIntake")
            except Exception:                              # no intake component: no photos
                return {}
            if code != 200:
                return {}
            out = {}
            for r in page["records"]:
                if r.get("review") and r["status"] in ("open", "reading"):
                    out.setdefault(r["review"], {"records": [], "pending": 0})["records"].append(r)
            for p in page["photos"]:
                if p.get("review") and p["status"] in ("queued", "reading"):
                    out.setdefault(p["review"], {"records": [], "pending": 0})["pending"] += 1
            return out

        def _library(self, path, cat, s, msg, err):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            arg = lambda k: (q.get(k) or [""])[0]
            albums = cat["albums"]
            if path == "/library":
                return self._send(200, self._page(library.library(albums), msg=msg, err=err))
            if path == "/library/shelf.live":
                return self._send(200, library.shelf_live(albums, arg("name"), s["csrf"]))
            if path == "/library/shelf":
                return self._send(200, self._page(library.shelf_page(albums, arg("name"), s["csrf"]), msg=msg, err=err,
                                                  script=pages.PLAN_JS + library.SHELF_JS))
            try:
                code, rec = con.api("getRecord", id=arg("id"))
            except Exception as ex:
                return self._send(200, self._page(f'<p class="msg err">{pages.e(ex)}</p>'))
            if code != 200:
                return self._send(404 if code == 404 else 200, self._page(
                    f'<p><a href="/library">← Library</a></p><p class="msg err">{pages.e((rec or {}).get("error", code))}</p>', msg=msg, err=err))
            plays, takes = self._recordings(rec["id"])
            recs = library.recordings(rec, plays, takes, s["csrf"], con.tz)
            return self._send(200, self._page(library.editor(rec, albums, s["csrf"], recs), msg=msg, err=err))

        def _recordings(self, rid):
            """(the record's plays from the fingerprint store, its takes from the archive): each None when its component
            doesn't answer. Asked together, so a host that's down costs one timeout, not two."""
            from concurrent.futures import ThreadPoolExecutor

            def ask(op, key):
                try:
                    code, out = con.api(op, query={"record_id": rid})
                except Exception:
                    return None
                if code != 200 or not isinstance(out, dict) or (key or "sides") not in out:
                    return None
                return out[key] if key else out
            with ThreadPoolExecutor(2) as ex:
                p, t = ex.submit(ask, "listPlays", "plays"), ex.submit(ask, "listTakes", None)
                return p.result(), t.result()

        def _find(self, path, s):
            """/find?item=&artist=&title=: search MusicBrainz / Discogs to answer a review item. /library/lengths?id=:
            a record's track-length options."""
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            arg = lambda k: (q.get(k) or [""])[0].strip()
            msg, err = self._msg()
            try:
                if path == "/library/lengths":
                    code, out = con.api("listLengthOptions", id=arg("id"))
                    if code == 200:
                        rc, rec = con.api("getRecord", id=arg("id"))
                        out = {**out, "release": rec.get("release") if rc == 200 else None}
                        return self._send(200, self._page(find.lengths_page(out, s["csrf"]), msg=msg, err=err))
                else:
                    if not arg("artist"):
                        return self._send(200, self._page(find.find_page(None, s["csrf"], arg("item") or None,
                                                                         arg("intake") or None), msg=msg, err=err))
                    code, out = con.api("searchSources", query={"artist": arg("artist"), "title": arg("title")})
                    if code == 200:
                        return self._send(200, self._page(find.find_page({**out, "artist": arg("artist"), "title": arg("title")}
                                                                         if arg("intake") else out, s["csrf"], arg("item") or None,
                                                                         arg("intake") or None), msg=msg, err=err))
            except Exception as ex:
                return self._send(200, self._page(f'<p class="msg err">{pages.e(ex)}</p>'))
            return self._send(200, self._page(f'<p class="msg err">{code}: {pages.e((out or {}).get("error"))}</p>'))

        def _next_bare(self, s):
            """Working through the records without a cover: the next one's picker (in list order), or Review when done."""
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            after, msg, err = (q.get("after") or [""])[0], *self._msg()
            bare = pages.bare(con.albums())
            ids = [a["id"] for a in bare]
            if after in ids:                                   # skipped: the one after it
                ids = ids[ids.index(after) + 1:]
            elif after:                                        # just got a cover: the one that followed it
                albums = con.albums() or []
                key = next((pages.bare_key(a) for a in albums if a["id"] == after), None)
                ids = [a["id"] for a in bare if key is None or pages.bare_key(a) > key]
            tail = ("&err=1" if err else "") + ("&msg=" + urllib.parse.quote(msg) if msg else "")
            if not ids:
                done = (msg + " " if msg else "") + "That was the last record without a cover."
                return self._go("/review?msg=" + urllib.parse.quote(done))
            return self._go(_act("records", ids[0], "covers") + "?from=nocover" + tail)

        def _picker(self, op_id, rid, s, came=""):
            """The cover picker: a record's cover options, one click each (the catalog fetches only what it listed)."""
            msg, err = self._msg()
            try:
                code, out = con.api(op_id, id=rid)
                rc, rec = con.api("getRecord", id=rid)
            except Exception as ex:
                return self._send(200, self._page(f'<p class="msg err">{pages.e(ex)}</p>'))
            if code != 200:
                return self._send(200, self._page(f'<p class="msg err">{pages.e(op_id)}: {code} {pages.e((out or {}).get("error"))}</p>'))
            left = len(pages.bare(con.albums())) if came == "nocover" else None
            return self._send(200, self._page(pages.cover_picker(rec if rc == 200 else {"id": rid}, out["options"], s["csrf"], left,
                                                                 came == "library"),
                                              msg=msg, err=err))

        def _download(self, op_id, **params):
            """Stream a file through from its component (never buffered: a session MP3 can be ~1 GB). A player's
            Range is passed on, so it can seek in a recording."""
            import shutil
            rng = self.headers.get("Range")
            try:
                r = con.api.open(op_id, headers={"Range": rng} if rng and re.fullmatch(r"bytes=\d*-\d*", rng) else None, **params)
            except Exception as ex:
                return self._send(502, self._page(f'<p class="msg err">{pages.e(ex)}</p>'))
            with r:
                if r.status not in (200, 206):
                    return self._send(r.status, self._page(f'<p class="msg err">{r.status}: {pages.e(r.read(500))}</p>'))
                self.send_response(r.status)
                for k in ("Content-Type", "Content-Length", "Content-Disposition", "ETag", "Accept-Ranges", "Content-Range"):
                    if r.headers.get(k):
                        self.send_header(k, r.headers[k])
                self.send_header("Cache-Control", "private, max-age=3600" if op_id == "getCover" else "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                try:
                    shutil.copyfileobj(r, self.wfile, 1 << 20)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        # ---------- POST ----------
        def do_POST(self):
            if not self._allowed():
                return
            path = urllib.parse.urlsplit(self.path).path
            if not self._same_origin():
                return self._send(403, "Cross-origin request refused")
            if path == "/intake/photos":
                return self._upload()
            f = self._form()
            if f is None:
                return self._send(413, "Too large")
            if path == "/login":
                if con.backoff.blocked(self.ip):
                    return self._send(429, pages.login(con.title, "Too many tries; wait a minute."))
                if not passphrase_ok(f.get("passphrase"), con.passphrase):
                    con.backoff.fail(self.ip)
                    return self._send(401, pages.login(con.title, "That's not it."))
                con.backoff.ok(self.ip)
                sid = con.sessions.create()
                cookie = f"{COOKIE}={sid}; HttpOnly; SameSite=Strict; Path=/; Max-Age={con.sessions.ttl}"
                return self._go("/requests", cookie)
            s = self._session()
            if path == "/logout":
                con.sessions.drop(self.sid)
                return self._go("/login", f"{COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0")
            if not s:
                return self._go("/login")
            if not con.sessions.csrf_ok(s, f.get("csrf")):
                return self._send(403, "Stale form: reload the page.")
            for pat, what in LOCAL_ACTIONS.items():
                m = re.fullmatch(pat, path)
                if m:
                    return self._local(what, m, f)
            if path in ("/unfiled/accept", "/unfiled/flush", "/unfiled/incomplete"):
                return self._unfiled_bulk(path.rsplit("/", 1)[1], f)
            if path == "/decided/forget":
                keys = [x for x in f.get("key", "").split(",") if re.fullmatch(r"(rec|item):[A-Za-z0-9:._-]{1,200}", x)]
                con.decided.forget(*keys)
                con._review = (None, None)
                return self._go("/review?msg=" + urllib.parse.quote("Its card is back now; what you chose still happens."))
            m = re.fullmatch(COMPONENT_ACTION[0], path)
            if m:
                return self._component_action(m["name"], m["action"])
            for pat, (op_id, params, body, back) in ACTIONS.items():
                m = re.fullmatch(pat, path)
                if not m:
                    continue
                raw = {k: urllib.parse.unquote(v) for k, v in m.groupdict().items()}   # the client re-encodes
                back = back(raw, f) if callable(back) else back
                retry = back                                   # where a failure goes: a cover pick stays on its picker
                if op_id == "setCover":
                    retry = _act("records", raw["id"], "covers") + (f"?from={f['from']}" if f.get("from") in ("nocover", "library") else "")
                rj = "&" if "?" in retry else "?"
                try:
                    payload = body(f)
                    if op_id == "updateRecord" and not payload:
                        return self._go(back + rj + "msg=" + urllib.parse.quote("Nothing changed."))
                    code, out = con.api(op_id, payload, **params(raw, f))
                except vc.ContractError as ex:
                    return self._go(retry + rj + "err=1&msg=" + urllib.parse.quote(f"Not valid: {ex.errors[0]}"))
                except Exception as ex:
                    return self._go(retry + rj + "err=1&msg=" + urllib.parse.quote(str(ex)))
                if op_id in ("answerReview", "answerQuestion", "confirmCandidate", "rejectCandidate"):
                    con.review_count(fresh=True)
                if 200 <= code < 300 and op_id in ("answerQuestion", "answerReview"):
                    r = (out or {}).get("record")
                    note = (f"Confirmed: {r['artist']} - {r['title']}." if r and payload.get("record", {}).get("record_id")
                            else f"Filed as {r['artist']} - {r['title']}." if r
                            else {"undo": "Undone: removed from the catalog.", "guest": "Marked as a guest's record.",
                                  "skip": "Skipped.", "not_mine": "Marked not yours."}.get((out or {}).get("answer"), "Answered."))
                elif 200 <= code < 300 and op_id == "setParty" and "prep" in payload:
                    note = ("Prep mode on: playing records won't fill requests (on deck still does)." if payload["prep"]
                            else "Prep mode off: playing a requested record fills its request again.")
                elif code == 200 and op_id == "hostRequest":
                    note = "Already in the queue: counted your vote."
                elif 200 <= code < 300:
                    key = (f"{op_id}:archive" if op_id == "fillRequest" and (payload or {}).get("how") == "archive"
                           else f"unfileTake:{payload['then']}" if op_id == "unfileTake" else op_id)
                    note = DONE[key].format(**(payload or {}))
                elif code == 409 and op_id == "fillRequest":
                    note = "No archived recording of that one yet: put the record on, or decline."
                else:
                    note = f"{code}: {(out or {}).get('error', 'failed')}"
                if 200 <= code < 300 and op_id in ("setCover", "updateRecord", "deleteRecord", "setLengths", "answerReview", "addRecord"):
                    con._catalog, con._tracks = (None, None), {}   # shelves, covers and track lists change now
                if 200 <= code < 300 and op_id == "setCover":
                    note = f"Cover set: {out['artist']} – {out['title']}."
                elif 200 <= code < 300 and op_id == "fileIntake":
                    res = out.get("result") or {}
                    con.review_count(fresh=True)
                    con._catalog, con._tracks = (None, None), {}
                    note = (f"Answered: it was {res.get('artist')} – {res.get('title')}." if res.get("review")
                            else f"Already yours: {res.get('artist')} – {res.get('title')} (nothing added)." if res.get("status") == "owned"
                            else f"Added to your records: {res.get('artist')} – {res.get('title')}.")
                elif 200 <= code < 300 and op_id == "updateRecord":
                    note = (f"Moved: {out['title']}." if set(payload) == {"shelf_pos"}
                            else f"Saved: {out['artist']} – {out['title']}.")
                elif 200 <= code < 300 and op_id == "addRecord":
                    note = f"Added: {out.get('artist')} – {out.get('title')}."
                    back = "/library/record?id=" + urllib.parse.quote(out.get("record_id") or out.get("id") or "", safe="")
                elif code == 409 and op_id == "addRecord":
                    note = f"{(out or {}).get('error', 'already in the catalog')}"
                elif 200 <= code < 300 and op_id == "setLengths":
                    n = len(out.get("changed") or [])
                    note = f"{n} track length{'' if n == 1 else 's'} set." if n else "Nothing changed: those tracks already had lengths."
                elif 200 <= code < 300 and op_id == "deleteRecord":
                    note = f"Removed from the catalog: {out['artist']} – {out['title']}."
                elif op_id == "setCover":                     # a failed pick: stay on the picker to try another
                    back = retry
                if 200 <= code < 300:
                    con.mark(op_id, raw, payload, f, note)
                j = "&" if "?" in back else "?"
                flag = j if 200 <= code < 300 else j + "err=1&"
                return self._go(back + flag + "msg=" + urllib.parse.quote(note))
            return self._send(404, "Not found")

        def _component_action(self, name, action):
            try:
                code, out = con.board.run(name, action, con.api.token)
            except Exception as ex:
                code, out = 0, {"error": str(ex)}
            out = out or {}
            if code == 202:
                note, ok = f"{name} is restarting: it should answer again in a few seconds.", True
            elif 200 <= code < 300:
                note, ok = f"{name}: {out.get('message', 'done')}.", True
            else:
                note, ok = f"{name}: {code or 'unreachable'} {out.get('error', 'failed')}", False
            return self._go("/components" + ("?" if ok else "?err=1&") + "msg=" + urllib.parse.quote(note))

        def _upload(self):
            """One photo, as the raw body (the page sends each file as it is): -> uploadIntakePhoto."""
            import json
            s = self._session()
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            if not s or not con.sessions.csrf_ok(s, (q.get("csrf") or [""])[0]):
                return self._send(403, json.dumps({"error": "log in again (stale page)"}), "application/json")
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > UPLOAD_MAX:
                return self._send(413, json.dumps({"error": f"photos up to {UPLOAD_MAX >> 20} MB"}), "application/json")
            data = self.rfile.read(n)
            ctype = self.headers.get("Content-Type") or "image/jpeg"
            review = (q.get("review") or [""])[0][:200]              # taken from a Review card (decision 73)
            try:
                code, out = con.api.send_raw("uploadIntakePhoto", data, ctype, query={"review": review} if review else None)
            except Exception as ex:
                return self._send(502, json.dumps({"error": str(ex)}), "application/json")
            return self._send(code, json.dumps(out or {}), "application/json")

        def _unfiled_bulk(self, what, f):
            """Accept every labelled recording, or delete every one nothing identified: only those the page listed
            (`takes`) that still qualify now, one operation each (restorePlay / fileTake, deleteTake)."""
            from needlestack.identifier import joins
            listed = {x for x in f.get("takes", "").split(",") if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", x)}
            try:
                code, out = con.api("listIncoming")
                takes = out["takes"] if code == 200 else []
            except Exception as ex:
                return self._go("/review?err=1&msg=" + urllib.parse.quote(f"The archive didn't answer: {ex}"))
            if what == "accept":
                from needlestack.archive.keeper import side_limits
                limit = side_limits({"albums": con.albums() or []})
                todo = [(t, "restore") for t in takes if t["take"] in listed and joins.acceptable(t, limit) == "restore"]
                calls = [("restorePlay", {"id": t["take"]}) if how == "restore" else ("fileTake", {"take": t["take"]})
                         for t, how in todo]
            else:
                pick = joins.incomplete if what == "incomplete" else joins.flushable
                calls = [("deleteTake", {"take": t["take"]}) for t in pick(takes) if t["take"] in listed]
            done, bad = 0, []
            for op_id, params in calls:
                try:
                    code, out = con.api(op_id, None, **params)
                except Exception as ex:
                    code, out = 0, {"error": str(ex)}
                if 200 <= code < 300:
                    done += 1
                    con.mark(op_id, params, None, {}, "Accepted: filed under its side at the archive keeper's next run (within "
                             "5 minutes)." if what == "accept" else "Moved to the archive's trash now.")
                else:
                    bad.append(f"{next(iter(params.values()))}: {(out or {}).get('error', code)}")
            con._recorded = None
            note = (f"Accepted {done}: each is filed under its side at the archive keeper's next run (within 5 minutes)."
                    if what == "accept"
                    else f"Moved {done} recording(s) to the archive's trash now.") + (f" {len(bad)} failed: " + "; ".join(bad[:3]) if bad else "")
            return self._go("/review?" + ("err=1&" if bad else "") + "msg=" + urllib.parse.quote(note))

        def _local(self, what, m, f):
            """The set planner's own routes: console state only; the one API call is a read (getNow)."""
            back = lambda note, ok=True: self._go("/requests" + ("?" if ok else "?err=1&") + "msg=" + urllib.parse.quote(note))
            if what == "order":                            # a drag (desktop): the whole order at once
                import json
                try:
                    ids = json.loads(f.get("ids") or "")
                except ValueError:
                    ids = None
                if not (isinstance(ids, list) and len(ids) <= 200 and all(isinstance(i, str) for i in ids)):
                    return back("That order didn't make sense: reload the page.", False)
                return back("Reordered." if con.plan.reorder(ids) else "Not in the plan.")
            if what == "clear":
                con.plan.clear()
                return back("Plan cleared.")
            if what == "item":
                rid = urllib.parse.unquote(m["id"])
                if m["op"] == "remove":
                    return back("Back in the queue." if con.plan.remove(rid) else "Not in the plan.")
                return back("Moved." if con.plan.move(rid, -1 if m["op"] == "up" else 1) else "Not in the plan.")
            try:
                code, now = con.api("getNow")
            except Exception as ex:
                return back(str(ex), False)
            if code != 200:
                return back(f"getNow: {code}", False)
            ok, note = con.plan_put(now, f)
            return back(note, ok)
    return H


def serve(con, listen):
    host, port = listen.rsplit(":", 1)
    return ThreadingHTTPServer((host or "0.0.0.0", int(port)), make_handler(con))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Needlestack console (private admin UI)")
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8090"))
    a = ap.parse_args(argv)
    cfg = vc.load_config(a.config)
    token = os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or ""
    phrase = os.environ.get("NEEDLESTACK_CONSOLE_PASSPHRASE") or token
    if not phrase:
        print("console: needs NEEDLESTACK_CONSOLE_PASSPHRASE or NEEDLESTACK_ADMIN_TOKEN", file=sys.stderr)
        return 2
    con = Console(cfg, Api(cfg["urls"], token), phrase)
    srv = serve(con, a.listen)
    print(f"console on {a.listen}, answering {', '.join(cfg['console']['allow'])}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
