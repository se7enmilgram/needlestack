"""The console's Intake page: take or choose photos of records, check what was read, file each record (it then waits
in your records). Uploads go one photo at a time to uploadIntakePhoto; everything else is one intake operation per form."""
from __future__ import annotations

import urllib.parse

from . import lookup as L
from .pages import _act, _btn, e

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
try{const r=await fetch('/intake/photos?csrf='+encodeURIComponent(csrf),{method:'POST',credentials:'same-origin',
headers:{'Content-Type':f.type||'image/jpeg'},body:f});const j=await r.json().catch(()=>({}));if(!r.ok){bad++;nsToast(j.error||('upload: '+r.status),true)}}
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
            + (f'<span class="busy">reading…</span>' if s["status"] == "reading" else "")
            + (f'<span class="muted" title="{e(s.get("error"))}">couldn\'t read it</span>' if s["status"] == "failed" else "") + "</div>")


def record_card(r, csrf, others, shelves_id="shelves", lk=None):
    rid = r["id"]
    busy = r["status"] == "reading" or any(s["status"] == "reading" for s in r["sides"])
    act = _act("intake", rid)
    crops = []
    for s in r["sides"]:
        it = s["item"]
        tools = (_btn(_act("intake", "items", it, "rotate"), "↻", csrf, by="90") + _btn(_act("intake", "items", it, "read"), "read again", csrf)
                 + (_btn(_act("intake", "items", it, "split"), "split", csrf) if len(r["sides"]) > 1 else ""))
        crops.append(f'<div class="icrop">{_crop(s.get("crop"))}<span class="muted">{e(s.get("side") or "")}'
                     f'{" · sleeve" if s["type"] == "cover" else ""}</span><div class="row">{tools.replace("<form ", "<form class=\"dyn\" ")}</div></div>')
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
            + '<div class="row"><button>Save</button>'
            + (f'<button class="go" formaction="{e(_act("intake", rid, "file"))}"{" disabled" if busy else ""}>Add to my records (now)</button>'
               if not lk or lk["status"] == "failed" else "") + '</div></form>')
    if lk:                                                   # what the catalog found for it: pick one to file it (decision 73)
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


def intake_live(page, csrf, lookups=None):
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
        out.append(f'<h3>To check ({len(open_)})</h3>' + "".join(record_card(r, csrf, open_, lk=lookups.get(r["id"])) for r in open_))
    elif not busy:
        out.append('<p class="muted">Nothing to check. Take a photo above.</p>')
    if filed:
        out.append(f'<details class="card"><summary><b>Filed this week</b> <span class="muted">({len(filed)})</span></summary>'
                   + "".join(filed_row(r) for r in filed) + "</details>")
    return "".join(out)


def intake_page(page, csrf, shelves, lookups=None):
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
    return CSS + L.CSS + up + dl + f'<div id="live">{intake_live(page, csrf, lookups)}</div>' + JS
