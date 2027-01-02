"""intake's console part (decision 111): the Intake page (take or choose photos of records, check what was read,
file each record: it then waits in your records), and on Review the camera on a card and what its photo read. Uploads
go one photo at a time to uploadIntakePhoto; everything else is one intake operation per form. What the catalog found
for a record (its lookup) is the catalog part's block, shown when the catalog looked it up."""
from __future__ import annotations

import urllib.parse

from needlestack.console.pages import PLAN_JS, _act, _btn, e

KINDS = ('7"', '10"', '12"', "LP")

CSS = """<style>.icrops{display:flex;gap:.5em;flex-wrap:wrap}.icrop{display:flex;flex-direction:column;gap:.25em;align-items:center}
.icrop img{width:150px;height:150px;object-fit:cover;border-radius:6px;background:#000}.icrop .row{margin:0}
.ifields{display:grid;grid-template-columns:repeat(auto-fill,minmax(14em,1fr));gap:.3em .8em;margin:.4em 0}
.ifields label{display:flex;flex-direction:column;color:#aaa;font-size:.88em}.iside{display:flex;gap:.4em;align-items:center;margin:.2em 0}
.iside input[name^=title]{flex:1}.busy{color:#db8}.filed{display:flex;gap:.6em;align-items:center;padding:.25em 0;border-bottom:1px solid #262626}
.filed img{width:40px;height:40px;object-fit:cover;border-radius:4px}#iup{display:flex;gap:.6em;flex-wrap:wrap;align-items:center}
#iup .button{display:inline-block;padding:.5em 1em;border-radius:6px;border:1px solid #555;background:#2a2a2a}#iup .go .button{background:#264;border-color:#386}</style>"""

# uploads: each chosen photo is sent as it is (raw body), one after another; reading is polled while anything is busy
# and nothing is being edited (a refresh would throw your typing away)
JS = """<script>(()=>{const st=document.getElementById('iupst');
async function send(files){const csrf=document.getElementById('iup').dataset.csrf;let n=0,bad=0;
for(const f of files){n++;st.textContent='Sending '+n+' of '+files.length+'…';
try{const r=await fetch('/intake/photos',{method:'POST',credentials:'same-origin',
headers:{'Content-Type':f.type||'image/jpeg','X-CSRF-Token':csrf},body:f});const j=await r.json().catch(()=>({}));if(!r.ok){bad++;nsToast(j.error||('upload: '+r.status),true)}}
catch(_){bad++;nsToast('upload failed: check the connection',true)}}
st.textContent=bad?bad+' of '+files.length+' failed':files.length+' sent: reading…';await nsLive();poll()}
for(const id of ['icam','ipick'])document.getElementById(id).addEventListener('change',ev=>{const fs=[...ev.target.files];ev.target.value='';if(fs.length)send(fs)});
document.addEventListener('input',ev=>{const f=ev.target.form;if(f&&f.closest('#live'))f.dataset.dirty='1'});
let t=null;function poll(){clearTimeout(t);t=setTimeout(async()=>{const live=document.getElementById('live');
if(live.querySelector('[data-busy]')){if(!live.querySelector('form[data-dirty]')&&!window.nsDrag)await nsLive();poll()}},3000)}poll()})()</script>"""


def _crop(file):
    return (f'<img src="/intake/crops/{e(file)}" alt="" loading="lazy" data-zoom="" title="Tap to magnify">' if file
            else '<span class="thumb"></span>')


def _side_row(s, kind):
    item = s["item"]
    letters = "".join(f'<option{" selected" if s.get("side") == x else ""}>{x}</option>' for x in "ABCD")
    if s["type"] == "cover":
        return ""
    return (f'<div class="iside"><select name="side_{item}" title="side">{letters}</select>'
            f'<input name="title_{item}" value="{e(s.get("title") or "")}" placeholder="{"song on this side" if kind != "LP" else "album (this label)"}">'
            + ('<span class="busy">reading…</span>' if s["status"] == "reading" else "")
            + (f'<span class="muted" title="{e(s.get("error"))}">couldn\'t read it</span>' if s["status"] == "failed" else "") + "</div>")


def _tracks_rows(r):
    """An LP's tracks typed per side (updateIntake tracks: filed as printed with them). A and B, C and D folded."""
    typed = {t.get("side"): t.get("text") or "\n".join(x.get("title", "") for x in t.get("tracks") or [])
             for t in r.get("tracks") or []}
    area = lambda s: (f'<label>Side {s} tracks<textarea name="tracks_{s}" rows="4" cols="34" placeholder="one a line: '   # noqa: E731
                      f'A1. Title 3:45 (position, length optional)">{e(typed.get(s) or "")}</textarea></label>')
    more = "".join(area(s) for s in "CD")
    return (f'<div class="ifields">{area("A")}{area("B")}</div><details{" open" if typed.get("C") or typed.get("D") else ""}>'
            f'<summary class="muted">More sides</summary><div class="ifields">{more}</div></details>')


def record_card(r, csrf, others, shelves_id="shelves", lk=None, offline=False):
    """offline = nothing can be looked up (lookups off, or no catalog part): filing is as typed ("printed")."""
    rid = r["id"]
    busy = r["status"] == "reading" or any(s["status"] == "reading" for s in r["sides"])
    act = _act("intake", rid)
    crops = []
    for s in r["sides"]:
        it = s["item"]
        tools = (_btn(_act("intake", "items", it, "rotate"), "↻", csrf, by="90") + _btn(_act("intake", "items", it, "read"), "read again", csrf)
                 + (_btn(_act("intake", "items", it, "split"), "split", csrf) if len(r["sides"]) > 1 else ""))
        tools = tools.replace("<form ", '<form class="dyn" ')      # (no backslash inside an f-string: Python 3.11)
        crops.append(f'<div class="icrop">{_crop(s.get("crop"))}<span class="muted">{e(s.get("side") or "")}'
                     f'{" · sleeve" if s["type"] == "cover" else ""}</span><div class="row">{tools}</div></div>')
    kind = "".join(f'<option{" selected" if r["kind"] == k else ""}>{e(k)}</option>' for k in KINDS)
    form = (f'<form method="post" class="dyn" action="{e(act)}" id="if{rid}"><input type="hidden" name="csrf" value="{e(csrf)}">'
            '<div class="ifields">'
            f'<label>Artist<input name="artist" value="{e(r.get("artist") or "")}"></label>'
            f'<label>{"Album" if r["kind"] == "LP" else "Title (optional: from the sides)"}<input name="title" value="{e(r.get("title") or "")}"></label>'
            f'<label>Kind<select name="kind">{kind}</select></label>'
            f'<label>Label<input name="label" value="{e(r.get("label") or "")}"></label>'
            f'<label>Catalog number<input name="catno" value="{e(r.get("catno") or "")}"></label>'
            f'<label>Shelf<input name="shelf" list="{shelves_id}" value="{e(r.get("shelf") or "")}" placeholder="not shelved"></label></div>'
            + "".join(_side_row(s, r["kind"]) for s in r["sides"])
            + (_tracks_rows(r) if r["kind"] == "LP" else "")
            + '<div class="row"><button>Save</button>'
            + (f'<button class="go" formaction="{e(_act("intake", rid, "file"))}"{" disabled" if busy else ""}>Add to my records (now)</button>'
               if not offline and (not lk or lk["status"] == "failed") else "")
            + (f'<button class="go" name="ref" value="printed" formaction="{e(_act("intake", rid, "file"))}"{" disabled" if busy else ""}>'
               'Add it as typed (now)</button>' if offline or (r.get("tracks") and not lk) else "") + '</div></form>')
    if lk:                                                   # what the catalog found for it: pick one to file it (decision 73)
        from needlestack.catalog.console import lookup as L
        form += L.options(lk, csrf, None, printed_ok=r["kind"] != "LP" and any(s.get("title") for s in r["sides"]))
    merge = ""
    if others:
        merge = (f'<form method="post" class="dyn" action="{e(_act("intake", rid, "merge"))}"><input type="hidden" name="csrf" value="{e(csrf)}">'
                 '<select name="with"><option value="">Same record as…</option>'
                 + "".join(f'<option value="{o["id"]}">{e(o.get("artist") or "?")} – {e(_name(o))}</option>' for o in others if o["id"] != rid)
                 + "</select><button>Join</button></form>")
    gone = _btn(_act("intake", rid, "dismiss"), "Not a record", csrf).replace("<form ", '<form class="dyn" ')
    err = f'<p class="msg err">{e(r["error"])}</p>' if r.get("error") else ""
    return (f'<div class="card"{" data-busy" if busy else ""}>{err}<div class="icrops">{"".join(crops)}</div>{form}'
            f'<div class="row">{merge}{gone}</div></div>')


def _name(r):
    return r.get("title") or " / ".join(s["title"] for s in r["sides"] if s.get("title")) or "unread"


def filed_row(r):
    res = r.get("result") or {}
    where = ("already yours: nothing added" if res.get("status") == "owned" and not res.get("review") else
             f'answered Review item {res.get("review")}' if res.get("review") else
             (f'added to your records (<a href="/library/record?id={e(res["record_id"])}">see it</a>)' if res.get("record_id") else
              'added to your records') + ("" if res.get("matched") else " (made from the labels: no source had it)"))
    face = next((s.get("crop") for s in r["sides"] if s.get("crop")), None)
    return (f'<div class="filed">{_crop(face)}<span><b>{e(res.get("artist") or r.get("artist"))}</b> – {e(res.get("title") or _name(r))}'
            f' <span class="muted">· {where}</span></span></div>')


def intake_live(page, csrf, lookups=None, offline=False):
    """lookups = {intake record id: its lookup}. Photos taken for a Review item are on Review's card, not here."""
    lookups = lookups or {}
    out = []
    page = {**page, "photos": [p for p in page["photos"] if not p.get("review")],
            "records": [r for r in page["records"] if not (r.get("review") and r["status"] in ("open", "reading"))]}
    busy = [p for p in page["photos"] if p["status"] in ("queued", "reading")]
    failed = [p for p in page["photos"] if p["status"] == "failed"]
    if busy:
        out.append(f'<p class="busy" data-busy>Finding labels in {len(busy)} photo{"s" if len(busy) > 1 else ""}…</p>')
    for p in failed:
        out.append(f'<div class="card"><b>Photo {p["id"]} couldn\'t be read</b> <span class="muted">{e(p.get("error"))}</span><div class="row">'
                   + _btn(_act("intake", "photos", p["id"], "retry"), "Try again", csrf).replace("<form ", '<form class="dyn" ') + "</div></div>")
    open_ = [r for r in page["records"] if r["status"] in ("open", "reading")]
    filed = [r for r in page["records"] if r["status"] == "filed"]
    if open_:
        out.append(f'<h3>To check ({len(open_)})</h3>' + "".join(record_card(r, csrf, open_, lk=lookups.get(r["id"]), offline=offline) for r in open_))
    elif not busy:
        out.append('<p class="muted">Nothing to check. Take a photo above.</p>')
    if filed:
        out.append(f'<details class="card"><summary><b>Filed this week</b> <span class="muted">({len(filed)})</span></summary>'
                   + "".join(filed_row(r) for r in filed) + "</details>")
    return "".join(out)


def intake_page(page, csrf, shelves, lookups=None, offline=False):
    reader = page.get("reader")
    how = ("Nothing is read automatically (reader: manual): each photo becomes one record for you to fill in." if reader == "manual"
           else "Labels and sleeves are found and read for you; check each record, then file it.")
    up = (f'<div class="card"><b>Add records from photos</b><p class="muted">Up to four 45s laid flat, labels up, filling the frame '
          f'(no glare); or one label close up; or an LP sleeve. Photograph the other sides in another photo: they pair up by '
          f'catalog number. {e(how)}</p><div id="iup" data-csrf="{e(csrf)}">'
          '<label class="go" style="cursor:pointer"><input id="icam" type="file" accept="image/*" capture="environment" hidden>'
          '<span class="button">📷 Take a photo</span></label>'
          '<label style="cursor:pointer"><input id="ipick" type="file" accept="image/*" multiple hidden><span class="button">Choose photos…</span></label>'
          '<span id="iupst" class="muted"></span></div></div>')
    dl = '<datalist id="shelves">' + "".join(f'<option value="{e(s)}">' for s in shelves) + "</datalist>"
    from needlestack.catalog.console import lookup as L
    return CSS + L.CSS + up + dl + f'<div id="live">{intake_live(page, csrf, lookups, offline)}</div>' + JS


# ---------- on Review's cards ----------

def photo_read(r, csrf):
    """A photo taken for a Review item, as read: its crops (turn, read again) and the fields, which can be put right
    (saving looks it up again)."""
    rid = r["id"]
    crops = []
    for s in r["sides"]:
        it = s["item"]
        tools = (_btn(_act("intake", "items", it, "rotate"), "↻", csrf, by="90", **{"from": "review"})
                 + _btn(_act("intake", "items", it, "read"), "read again", csrf, **{"from": "review"}))
        src = (f'<img src="/intake/crops/{e(s["crop"])}" alt="" loading="lazy" data-zoom="" title="Tap to magnify">'
               if s.get("crop") else '<span class="thumb"></span>')
        crops.append(f'<div class="crop">{src}<div class="row">{tools}</div>'
                     + ('<span class="busy" data-busy>reading…</span>' if s["status"] == "reading" else "") + "</div>")
    busy = r["status"] == "reading"
    fields = "".join(f'<label>{lab}<input name="{k}" value="{e(r.get(k) or "")}"></label>'
                     for k, lab in (("artist", "Artist"), ("title", "Album"), ("catno", "Catalog number"), ("label", "Label")))
    form = (f'<form method="post" action="{e(_act("intake", rid))}" class="read"><input type="hidden" name="csrf" value="{e(csrf)}">'
            '<input type="hidden" name="from" value="review">'
            f'<div class="muted">{"Reading the photo…" if busy else "Read from your photo (put it right and save: it is looked up again)"}</div>'
            f'<div class="f">{fields}</div><div class="row"><button{" disabled" if busy else ""}>Save</button></div></form>')
    return f'<div class="lkph"{" data-busy" if busy else ""}>{"".join(crops)}{form}</div>'


def camera(item, csrf):
    return (f'<label class="lkcam"><input class="lkshot" type="file" accept="image/*" capture="environment" hidden '
            f'data-review="{e(item)}" data-csrf="{e(csrf)}"><span class="button">📷 Photo of it</span></label>')


def review_photos(con):
    """Photos taken from Review cards: {item id: {"records": what was read, "pending": photos not read yet}}."""
    try:
        code, page = con.api("listIntake")
    except Exception:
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


# ---------- the part ----------

NAV = [("Intake", "/intake", None)]
UPLOAD_MAX = 30 << 20                                   # one photo, straight from a phone camera


def _lookups(con):
    """{intake record id: its lookup} (the catalog's listLookups); {} without the catalog or when it can't be read."""
    if not con.has("catalog"):
        return {}
    try:
        code, out = con.api("listLookups")
    except Exception:
        return {}
    if code != 200:
        return {}
    return {d["intake"]: d for d in out["lookups"] if d["for"].startswith("intake:") and d.get("intake")}


def _offline(con):
    """Nothing can be looked up: no catalog part, or the catalog says its lookups are off."""
    if not con.has("catalog"):
        return True
    from needlestack.catalog.console import lookups
    return not lookups(con)


def intake_view(h, m):
    page_ = h.read("listIntake")
    if page_ is None:
        return
    con, csrf = h.con, h.s["csrf"]
    lks, off = _lookups(con), _offline(con)
    if h.path == "/intake.live":
        return h.send(200, intake_live(page_, csrf, lks, off))
    shelves = sorted({a["shelf"] for a in con.albums() or [] if a.get("shelf")}, key=str.lower)
    msg, err = h.msg()
    return h.send(200, h.page(intake_page(page_, csrf, shelves, lks, off), msg=msg, err=err, script=PLAN_JS, wide=True))


def upload(h, m):
    """One photo, as the raw body (the page sends each file as it is): -> uploadIntakePhoto."""
    import json
    from needlestack import httpio
    from needlestack.console.server import CSRF_HEADER
    s = h.session()
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(h.path_qs).query)
    if not s or not h.con.sessions.csrf_ok(s, h.headers.get(CSRF_HEADER) or ""):   # a header: never in a URL or log
        return h.send(403, json.dumps({"error": "log in again (stale page)"}), "application/json")
    data, bad = httpio.read_body(h, UPLOAD_MAX)
    if bad or not data:
        return h.send(413, json.dumps({"error": f"photos up to {UPLOAD_MAX >> 20} MB"}), "application/json")
    ctype = h.headers.get("Content-Type") or "image/jpeg"
    review = (q.get("review") or [""])[0][:200]              # taken from a Review card (decision 73)
    try:
        code, out = h.con.api.send_raw("uploadIntakePhoto", data, ctype, query={"review": review} if review else None)
    except Exception as ex:
        return h.send(502, json.dumps({"error": str(ex)}), "application/json")
    return h.send(code, json.dumps(out or {}), "application/json")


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
    typed = [(k[7:], v.strip()) for k, v in f.items() if k.startswith("tracks_") and k[7:] in "ABCDEFGH" and len(k) == 8]
    if typed:                                                # an LP's tracks typed per side; all empty = clear them
        out["tracks"] = [{"side": s, "text": t} for s, t in sorted(typed) if t] or None
    return out


def _intake_back(m, f):
    """Intake forms return to Intake, or to Review when the photo was taken from a Review card."""
    return "/review" if f.get("from") == "review" else "/intake"


GET = {r"/intake(\.live)?": intake_view}
VIEWS = {"/intake": "listIntake"}
UPLOAD = {r"/intake/photos": upload}
ITEM = r"/intake/items/(?P<id>[0-9]+)"
ACTIONS = {
    r"/intake/(?P<id>[0-9]+)": ("updateIntake", lambda m, f: {"id": m["id"]}, _intake_body, _intake_back),
    r"/intake/(?P<id>[0-9]+)/file": ("fileIntake", lambda m, f: {"id": m["id"]}, _intake_body, _intake_back),
    r"/intake/(?P<id>[0-9]+)/merge": ("mergeIntake", lambda m, f: {"id": m["id"]},
                                      lambda f: {"with": int(f["with"]) if f.get("with", "").isdigit() else f.get("with")}, "/intake"),
    r"/intake/(?P<id>[0-9]+)/dismiss": ("dismissIntake", lambda m, f: {"id": m["id"]}, lambda f: None, "/intake"),
    ITEM + "/rotate": ("rotateIntakeItem", lambda m, f: {"id": m["id"]},
                       lambda f: {"by": int(f["by"]) if f.get("by", "").isdigit() else f.get("by")}, _intake_back),
    ITEM + "/read": ("readIntakeItem", lambda m, f: {"id": m["id"]}, lambda f: None, _intake_back),
    ITEM + "/split": ("splitIntakeItem", lambda m, f: {"id": m["id"]}, lambda f: None, "/intake"),
    r"/intake/photos/(?P<id>[0-9]+)/retry": ("retryIntakePhoto", lambda m, f: {"id": m["id"]}, lambda f: None, "/intake"),
}
DOWNLOADS = {r"/intake/crops/(?P<file>[0-9]+-r[0-9]{1,3}\.jpg)": "getIntakeCrop"}
DONE = {"updateIntake": "Saved.", "fileIntake": "Filed.", "mergeIntake": "Joined: one record now.", "dismissIntake": "Set aside.",
        "rotateIntakeItem": "Turned.", "readIntakeItem": "Reading it again…", "splitIntakeItem": "Split into a record of its own.",
        "retryIntakePhoto": "Reading the photo again…"}


def after(h, op_id, code, payload, out, raw, f, back):
    if 200 <= code < 300 and op_id == "fileIntake":
        res = out.get("result") or {}
        return (f"Answered: it was {res.get('artist')} – {res.get('title')}." if res.get("review")
                else f"Already yours: {res.get('artist')} – {res.get('title')} (nothing added)." if res.get("status") == "owned"
                else f"Added to your records: {res.get('artist')} – {res.get('title')}."), back
    return None, back
