"""web-api's console part (decision 111): the Requests page (the party, the queue, on deck) and the set planner
beside it. Reads getNow; every change is one web-api operation, except the planner's own routes (console state only,
webapi.planner). Where a request is shelved and its track list come from the catalog when it is configured."""
from __future__ import annotations

import re
import time
import urllib.parse
from datetime import datetime
from zoneinfo import ZoneInfo

from needlestack.console.pages import PLAN_JS, _act, _btn, _clock, _mmss, e, side_times, sides_line, where

def _plan_form(rid, tracks, csrf, side=None, frm=None, to=None, label="Add to plan"):
    """Side / From / To over one record's tracks (a range never crosses sides). Without JS every track is listed and
    the server checks the range; with it, From/To show only the chosen side's tracks and a preview counts them."""
    from .planner import EST_S, sides, span
    by = sides(tracks)
    if not by:
        return ""
    side = side if side in by else next(iter(by))
    ns = [str(t.get("n") or "") for t in by[side]]
    frm = frm if frm in ns else ns[0]
    to = to if to in ns else ns[-1]
    sel = lambda name, cur: (f'<select name="{name}">' + "".join(
        f'<option value="{e(t.get("n"))}" data-side="{e(s)}" data-len="{e(t.get("len") or 0)}"'
        + (" hidden disabled" if s != side else "") + (" selected" if s == side and str(t.get("n")) == cur else "")
        + f'>{e(t.get("n"))} {e(t.get("title"))}</option>' for s, ts in by.items() for t in ts) + "</select>")
    ts = span(tracks, side, frm, to) or []
    k = sum(1 for t in ts if not t.get("len"))
    sec = sum(float(t.get("len") or EST_S) for t in ts)
    pv = f'{len(ts)} track{"" if len(ts) == 1 else "s"} · {"≈" if k else ""}{_mmss(sec)}' + (f" ({k} at 3:00)" if k else "")
    label_of = lambda s: s if s.startswith(("disc", "total")) else f"Side {s}"
    return (f'<form method="post" action="/plan/add" class="plan"><input type="hidden" name="csrf" value="{e(csrf)}">'
            f'<input type="hidden" name="request_id" value="{e(rid)}"><div class="row">'
            '<select name="side">' + "".join(f'<option value="{e(s)}"{" selected" if s == side else ""}>{e(label_of(s))}</option>'
                                            for s in by) + "</select></div>"
            f'<div class="row">From {sel("from", frm)}</div><div class="row">To {sel("to", to)}</div>'
            f'<div class="row"><span class="pv muted">{e(pv)}</span><button class="go">{e(label)}</button></div></form>')


def planned(plan, csrf, tz="UTC", deck_id=None, tracks=None):
    """The Planned column: total time and clock span, then each item's tracks with presumptive times."""
    items = plan["items"]
    if not items:
        return ('<h3>Planned</h3><p class="muted">Nothing planned. <b>Plan songs…</b> on a request picks a side and the '
                'tracks to play, and moves it here.</p>')
    est = f' ({plan["est"]} at 3:00, not yet timed)' if plan["est"] else ""
    out = [f'<h3>Planned <span class="muted">· total {"≈" if plan["est"] else ""}{_mmss(plan["total"])} · '
           f'~{_clock(plan["start"], tz)}–{_clock(plan["end"], tz)}</span></h3>'
           f'<div class="muted">{len(items)} record{"" if len(items) == 1 else "s"} · {plan["tracks"]} track'
           f'{"" if plan["tracks"] == 1 else "s"}{est}. Times are presumptive: vinyl runs a little off the published '
           f'lengths, and a minute is allowed between records.</div>', f'<div class="plist" data-csrf="{e(csrf)}">']
    for i, it in enumerate(items, 1):
        rid = it["request_id"]
        side = it["side"] if it["side"].startswith(("disc", "total")) else f'side {it["side"]}'
        rows = "".join(f'<tr><td>{e(r["n"])}</td><td>{e(r["title"])}</td><td class="muted">{_clock(r["at"], tz)}</td>'
                       f'<td class="r">{"≈" if r["est"] else ""}{_mmss(r["len"])}</td></tr>' for r in it["rows"])
        on = rid == deck_id
        btns = ([] if on else [_btn(_act("requests", rid, "fill"), "I'll put these on", csrf, "go", how="turntable")])
        btns += [_btn(_act("plan", rid, "up"), "▲", csrf), _btn(_act("plan", rid, "down"), "▼", csrf),
                 _btn(_act("plan", rid, "remove"), "Take off the plan" if on else "Back to queue", csrf)]
        edit = ('<details><summary class="muted">Edit</summary>'
                + _plan_form(rid, (tracks or {}).get(rid), csrf, it["side"], it["from"], it["to"], "Change") + "</details>"
                if not on and (tracks or {}).get(rid) else "")
        out.append(f'<div class="card pitem" data-rid="{e(rid)}"><span class="grip" title="Drag to reorder">⠿</span>'
                   f'<b>{i}</b> · <b>{e(it["artist"])} – {e(it["title"])}</b> '
                   f'<span class="muted">{e(side)} · {"≈" if it["est"] else ""}{_mmss(it["total"])}</span>'
                   + (' <span class="deckmark">▶ on deck</span>' if on else "")
                   + f'<table class="tl">{rows}</table>' + (f'<div class="muted">{it["est"]} at 3:00</div>' if it["est"] else "")
                   + '<div class="row">' + "".join(btns) + "</div>" + edit + "</div>")
    out.append("</div>")
    out.append('<div class="row">' + _btn("/plan/clear", "Clear the plan", csrf) + "</div>")
    return "".join(out)


def add_request(albums, csrf):
    """Add any catalog record to the queue as the host (a fresh request, one vote): type to find it."""
    if not albums:
        return ""
    label = lambda a: f'{a["artist"]} – {a["title"]}' + (f' ({a["kind"]})' if a.get("kind") and a["kind"] != "LP" else "")
    opts = "".join(f'<option value="{e(label(a))}" data-id="{e(a["id"])}"></option>'
                   for a in sorted((a for a in albums if not a.get("visitor")), key=lambda a: (a["artist"].lower(), a["title"].lower())))
    return (f'<form method="post" action="/party/requests" class="card addreq dyn"><input type="hidden" name="csrf" value="{e(csrf)}">'
            '<input type="hidden" name="record_id" value=""><b>Add a request</b> <span class="muted">a record from the catalog, '
            'as a new request with one vote</span><div class="row"><input name="pick" list="ns-albums" placeholder="Artist or title…" '
            f'autocomplete="off" size="40"><button class="go" disabled>Add to the queue</button></div><datalist id="ns-albums">{opts}</datalist></form>')


def gone_card(gone, csrf):
    if not gone:
        return ""
    return ('<div class="card"><b>Recently closed</b> <span class="muted">played, declined or dropped; re-adding starts it '
            'again at one vote</span>' + "".join(
                f'<div class="row">{e(r["artist"])} – {e(r["title"])}'
                + _btn("/party/requests", "Re-add", csrf, record_id=r.get("record_id") or r["id"]) + "</div>" for r in gone) + "</div>")


def requests_live(now, csrf, tz="UTC", sides=None, where=None, tracks=None, plan=None, gone=None):
    """The requests view. With a plan (the console passes one), two columns: the queue, and the Planned list."""
    mode = now.get("requests_mode", "auto")
    head = (f'<div class="card"><b>Party</b> {"on" if now.get("party") else "off"} · requests <b>{e(mode)}</b>'
            + (f' · ends {datetime.fromtimestamp(now["party_ends"], ZoneInfo(tz)):%H:%M}' if now.get("party_ends") else "")
            + '<div class="row">' + "".join(_btn("/party", f"Requests {m}", csrf, "go" if m == mode else "", mode=m)
                                           for m in ("auto", "open", "closed"))
            + _btn("/party", "Prep: on" if now.get("prep") else "Prep: off", csrf, "prep" if now.get("prep") else "",
                   prep="off" if now.get("prep") else "on")
            + "</div>" + ('<div class="prepnote">Prep mode: playing records doesn\'t fill requests (on deck still does).</div>'
                          if now.get("prep") else "") + "</div>")
    deck = now.get("on_deck")
    if deck:
        rid = deck["id"]
        since = datetime.fromtimestamp(deck["at"], ZoneInfo(tz)).strftime("%H:%M")
        head += (f'<div class="card"><b>On deck:</b> {e(deck["artist"])} – {e(deck["title"])} '
                 f'<span class="muted">since {since}: the identifier will expect it</span>'
                 + sides_line((sides or {}).get(rid))
                 + (f'<div class="muted">📍 {(where or {})[rid]}</div>' if (where or {}).get(rid) else "")
                 + '<div class="row">' + _btn(_act("requests", rid, "drop"), "Not putting it on", csrf) + "</div></div>")
    in_plan = {it["request_id"] for it in (plan or {}).get("items", [])}
    reqs = [r for r in now.get("requests") or [] if r["id"] not in in_plan]
    rows = []
    for r in reqs:
        age = max(0, int(time.time() - r.get("at", time.time())) // 60)
        rid = r["id"]
        form = _plan_form(rid, (tracks or {}).get(rid), csrf) if plan is not None else ""
        rows.append(f'<div class="card"><b>{e(r["artist"])} – {e(r["title"])}</b> '
                    f'<span class="muted">{r["votes"]} vote(s) · {age} min ago</span>{sides_line((sides or {}).get(rid))}'
                    + (f'<div class="muted">📍 {(where or {})[rid]}</div>' if (where or {}).get(rid) else "")
                    + '<div class="row">'
                    + _btn(_act("requests", rid, "fill"), "I'll put it on", csrf, "go", how="turntable")
                    + _btn(_act("requests", rid, "drop"), "Decline", csrf) + "</div>"
                    + (f'<details><summary>Plan songs…</summary>{form}</details>' if form else "") + "</div>")
    queue = "".join(rows) or '<p class="muted">No requests waiting.</p>'
    queue += gone_card(gone, csrf)
    if plan is None:
        return head + queue
    if not in_plan and not reqs:
        return head + queue
    return (head + f'<div class="cols"><div><h3>Requests</h3>{queue}</div>'
            f'<div>{planned(plan, csrf, tz, (deck or {}).get("id"), tracks)}</div></div>')


# ---------- the part ----------

def shown(con):
    """Requests is there when anything can make one: party requests on ([web_api] requests), or listeners (public
    configured). Otherwise nothing could ever be in it: no nav entry, no page."""
    return bool(con.cfg["web_api"]["requests"]) or "public" in con.board.targets


def nav(con):
    return [("Requests", "/requests", None)] if shown(con) else []


def attach(con):
    """The planner's state, and the requests seen open / seen leaving (for re-adding), kept on the console."""
    from .planner import PlanStore
    c = con.cfg["console"]
    con.plan = PlanStore(c["plan_file"])
    con._open, con._gone = {}, {}
    con.changeover_s = c["changeover_s"]


def record_of(r):
    """The catalog record a request (or on deck) names, or None for a request for something not in the catalog."""
    return r.get("record_id") or (r["id"] if re.match(r"^[a-z][a-z0-9]*:.+$", r["id"]) else None)


def _reqs(now):
    return (now.get("requests") or []) + ([now["on_deck"]] if now.get("on_deck") else [])


def tracks_for(con, now, clock=None):
    """{request id: tracks} for every request (and on deck) naming a catalog record the catalog can describe."""
    out = {}
    for r in _reqs(now):
        rid = record_of(r)
        if rid:
            ts = con.tracks(rid, clock)[0]
            if ts:
                out[r["id"]] = ts
    return out


def plan_for(con, now, clock=None):
    """The plan as shown: entries whose request is gone (played after "I'll put these on", declined, dropped) or
    whose record left the catalog drop off. Pruned only while a party is on (otherwise the queue is just hidden)."""
    from .planner import plan_items
    t = (clock or time.time)()
    live = {r["id"]: r for r in _reqs(now)}
    if now.get("party"):
        keep = {k for k, r in live.items() if not (record_of(r) and con.tracks(record_of(r), clock)[1])}
        con.plan.prune(keep)
    items = [it for it in con.plan.items() if it["request_id"] in live]
    tracks = {it["record_id"]: con.tracks(it["record_id"], clock)[0] for it in items}
    return plan_items(items, tracks, t, con.changeover_s)


def plan_put(con, now, f, clock=None):
    """Add (or change) a request's planned range. -> (ok, message)."""
    from .planner import span
    rid = (f.get("request_id") or "").strip()
    r = next((x for x in now.get("requests") or [] if x["id"] == rid), None)
    if r is None:
        return False, "That request isn't waiting any more."
    rec = record_of(r)
    ts = con.tracks(rec, clock)[0] if rec else None
    if not ts:
        return False, "No track list for that record: put it on, or decline."
    side, frm, to = (f.get(k, "").strip() for k in ("side", "from", "to"))
    picked = span(ts, side, frm, to)
    if picked is None:
        return False, "Pick From and To on the same side, From first (a range never crosses sides)."
    known = any(it["request_id"] == rid for it in con.plan.items())
    con.plan.put({"request_id": rid, "record_id": rec, "side": side, "from": frm, "to": to,
                  "artist": r["artist"], "title": r["title"]})
    what = f"{r['artist']} - {r['title']}, {frm}" + (f"–{to}" if to != frm else "")
    return True, ("Changed: " if known else "Planned: ") + what + "."


def gone_for(con, now, clock=None, keep_s=7200, most=8):
    """Requests that left the queue recently (played, declined, dropped), newest first, for one-click re-adding.
    Remembered by this console from what it has seen; only while a party is on (otherwise the queue is hidden)."""
    t = (clock or time.time)()
    if not now.get("party"):
        return []
    live = {r["id"]: r for r in _reqs(now)}
    for rid, r in con._open.items():
        if rid not in live and record_of(r):
            con._gone[rid] = (r, t)
    for rid in live:
        con._gone.pop(rid, None)
    con._open = live
    con._gone = {k: v for k, v in con._gone.items() if t - v[1] <= keep_s}
    return [r for r, _ in sorted(con._gone.values(), key=lambda x: -x[1])][:most]


def where_for(con, now, clock=None):
    """Where each requested record is shelved ("Shelf · between X and Y"), from the catalog (getCatalog: one call
    for every record and its neighbours), cached 10 min (1 min after a failure). Unshelved records stay blank."""
    reqs = _reqs(now)
    if not reqs:
        return {}
    albums = con.albums(clock)
    if not albums:
        return {}
    by_id = {a["id"]: a for a in albums}
    out = {}
    for r in reqs:
        rid = r.get("record_id") or r["id"]
        w = where(by_id.get(rid), albums)
        if w:
            out[r["id"]] = w
    return out


def requests_view(h, m):
    if not shown(h.con):
        return h.send(404, h.page("<p>Not here.</p>"))
    now = h.read("getNow")
    if now is None:
        return
    con, csrf = h.con, h.s["csrf"]
    tracks = tracks_for(con, now)
    live = requests_live(now, csrf, con.tz, {k: side_times(v) for k, v in tracks.items()},
                         where_for(con, now), tracks, plan_for(con, now), gone_for(con, now))
    if h.path.endswith(".live"):
        return h.send(200, live)
    add = add_request(con.albums(), csrf) if now.get("party") else ""
    msg, err = h.msg()
    return h.send(200, h.page(f'{add}<div id="live">{live}</div>', msg=msg, err=err,
                              refresh="/requests.live", script=PLAN_JS, wide=True))


def _back(h, note, ok=True):
    return h.go("/requests" + ("?" if ok else "?err=1&") + "msg=" + urllib.parse.quote(note))


def plan_order(h, m, f):
    """A drag (desktop): the whole order at once. The planner's routes are console state only."""
    import json
    try:
        ids = json.loads(f.get("ids") or "")
    except ValueError:
        ids = None
    if not (isinstance(ids, list) and len(ids) <= 200 and all(isinstance(i, str) for i in ids)):
        return _back(h, "That order didn't make sense: reload the page.", False)
    return _back(h, "Reordered." if h.con.plan.reorder(ids) else "Not in the plan.")


def plan_clear(h, m, f):
    h.con.plan.clear()
    return _back(h, "Plan cleared.")


def plan_item(h, m, f):
    rid = urllib.parse.unquote(m["id"])
    if m["op"] == "remove":
        return _back(h, "Back in the queue." if h.con.plan.remove(rid) else "Not in the plan.")
    return _back(h, "Moved." if h.con.plan.move(rid, -1 if m["op"] == "up" else 1) else "Not in the plan.")


def plan_add(h, m, f):
    """The one API call the planner makes is a read (getNow)."""
    try:
        code, now = h.con.api("getNow")
    except Exception as ex:
        return _back(h, str(ex), False)
    if code != 200:
        return _back(h, f"getNow: {code}", False)
    ok, note = plan_put(h.con, now, f)
    return _back(h, note, ok)


GET = {r"/requests(\.live)?": requests_view}
VIEWS = {"/requests": "getNow"}                           # the read each page is made of (for checks)
# console-local routes (the set planner): private state, never an API operation
POST = {r"/plan/add": plan_add, r"/plan/clear": plan_clear, r"/plan/order": plan_order,
        r"/plan/(?P<id>[^/]+)/(?P<op>up|down|remove)": plan_item}
# route pattern -> (operationId, path params from the match, body from the form, page to return to)
ACTIONS = {
    r"/party": ("setParty", lambda m, f: {}, lambda f: {"prep": f["prep"] == "on"} if "prep" in f else {"mode": f.get("mode", "")}, "/requests"),
    r"/requests/(?P<id>[^/]+)/fill": ("fillRequest", lambda m, f: {"id": m["id"]}, lambda f: {"how": f.get("how", "")}, "/requests"),
    r"/party/requests": ("hostRequest", lambda m, f: {}, lambda f: {"record_id": f.get("record_id", "").strip()}, "/requests"),
    r"/requests/(?P<id>[^/]+)/drop": ("dropRequest", lambda m, f: {"id": m["id"]}, lambda f: None, "/requests"),
}
DONE = {"setParty": "Requests are now {mode}.", "fillRequest": "On deck: the identifier will expect it.",
        "dropRequest": "Request declined.", "hostRequest": "Added to the queue."}


def after(h, op_id, code, payload, out, raw, f, back):
    """The notes that depend on what was sent or answered. -> (note or None for the usual one, back)."""
    ok, note = 200 <= code < 300, None
    if ok and op_id == "setParty" and "prep" in payload:
        note = ("Prep mode on: playing records won't fill requests (on deck still does)." if payload["prep"]
                else "Prep mode off: playing a requested record fills its request again.")
    elif code == 200 and op_id == "hostRequest":
        note = "Already in the queue: counted your vote."
    elif ok and op_id == "fillRequest" and (payload or {}).get("how") == "archive":
        note = "Playing it from the archive."
    elif code == 409 and op_id == "fillRequest":
        note = "No archived recording of that one yet: put the record on, or decline."
    return note, back
