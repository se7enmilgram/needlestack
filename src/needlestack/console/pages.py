"""HTML for the console: server-rendered, a little plain JavaScript, no build step."""
from __future__ import annotations

import html
import urllib.parse
import time
from datetime import datetime
from zoneinfo import ZoneInfo

CSS = """[hidden]{display:none!important}img[data-zoom]{cursor:zoom-in}#nszoom{position:fixed;inset:0;z-index:50;background:rgba(0,0,0,.94);display:flex;flex-direction:column}#nszoom .zw{flex:1;overflow:auto;display:flex;align-items:center;justify-content:center;-webkit-overflow-scrolling:touch}#nszoom.big .zw{display:block;cursor:grab}#nszoom img{max-width:100vw;max-height:calc(100vh - 3.5em);object-fit:contain;cursor:zoom-in;user-select:none;-webkit-user-drag:none}#nszoom.big img{max-width:none;max-height:none;cursor:zoom-out}#nszoom .zx{position:absolute;top:.3em;right:.3em;z-index:2;font-size:1.5em;line-height:1;padding:.2em .5em;border-radius:6px;background:#333;color:#eee;border:1px solid #555}#nszoom .zh{text-align:center;padding:.5em;color:#aaa;font-size:.9em}body{font:15px/1.45 system-ui,sans-serif;margin:0;background:#111;color:#eee}
header{display:flex;flex-wrap:wrap;gap:.4em 1em;align-items:center;padding:.6em 1em;background:#1c1c1c;border-bottom:1px solid #333}
header b{margin-right:auto}a{color:#9cf}nav a{margin-right:.8em}main{padding:1em;max-width:52em}
.card{background:#1c1c1c;border:1px solid #333;border-radius:8px;padding:.7em .9em;margin:.6em 0}
.muted{color:#999;font-size:.9em}.msg{background:#243;border:1px solid #475;padding:.5em .8em;border-radius:6px}
.err{background:#422;border-color:#744}button{font:inherit;padding:.35em .8em;border-radius:6px;border:1px solid #555;
background:#2a2a2a;color:#eee;cursor:pointer}button.go{background:#264;border-color:#386}form{display:inline}form.card{display:block}
input{font:inherit;padding:.3em .5em;background:#222;color:#eee;border:1px solid #555;border-radius:6px}
.row{display:flex;gap:.5em;flex-wrap:wrap;align-items:center;margin-top:.4em}main.wide{max-width:84em}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:1em;align-items:start}@media(max-width:820px){.cols{grid-template-columns:1fr}}
.cols h3{margin:.4em 0}select{font:inherit;padding:.25em;background:#222;color:#eee;border:1px solid #555;border-radius:6px;max-width:100%}
table.tl{border-collapse:collapse;margin:.3em 0;font-size:.92em}table.tl td{padding:.05em .5em .05em 0}table.tl td.r{text-align:right}
.deckmark{color:#8d8}button.prep{background:#553;border-color:#aa6}.prepnote{color:#dd8;font-size:.9em;margin-top:.3em}#ns-toast{position:fixed;right:1em;bottom:1em;max-width:28em;padding:.6em .9em;border-radius:8px;background:#243;
border:1px solid #475;transition:opacity .4s;opacity:0;z-index:9}#ns-toast.bad{background:#422;border-color:#744}.grip{display:none;cursor:grab;color:#888;margin-right:.4em;user-select:none;font-size:1.1em}
@media(min-width:821px){.grip{display:inline;touch-action:none}}.pitem.dragging{opacity:.45;border-style:dashed}
.badge{background:#a63;color:#fff;border-radius:9px;padding:0 .45em;font-size:.8em;margin-left:.25em}
.cand{display:flex;gap:.7em;align-items:flex-start;padding:.45em 0;border-top:1px solid #2c2c2c}.cand:first-of-type{border-top:0}
.thumb{width:56px;height:56px;object-fit:cover;border-radius:4px;background:#333;flex:none}.cand .grow{flex:1;min-width:0}
.score{font-variant-numeric:tabular-nums;color:#8d8}.score.lo{color:#db8}.reasons{margin:.1em 0 0 1em;padding:0;color:#999;font-size:.88em}
.cgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:.8em}.cgrid .card{margin:0}
.cgrid img{width:100%;aspect-ratio:1;object-fit:contain;background:#000;border-radius:4px}.cur{outline:2px solid #386}"""

# Live planning: pick a side and the From/To lists show only its tracks; the preview counts them (untimed = 3:00).
PLAN_JS = """<script>function nsPlan(f){const s=f.side.value;for(const sel of [f.from,f.to]){let a=null,z=null;
for(const o of sel.options){o.hidden=o.disabled=o.dataset.side!==s;if(!o.hidden){a=a||o;z=o}}
if(!sel.selectedOptions[0]||sel.selectedOptions[0].hidden)(sel===f.from?a:z).selected=true}
let on=false,n=0,t=0,k=0,ok=false;for(const o of f.from.options){if(o.hidden)continue;if(o.value===f.from.value)on=true;
if(on){n++;const l=+o.dataset.len;if(l)t+=l;else{t+=180;k++}}if(o.value===f.to.value){ok=on;break}}
t=Math.round(t);const m=Math.floor(t/60)+':'+String(t%60).padStart(2,'0');
f.querySelector('.pv').textContent=ok?n+' track'+(n==1?'':'s')+' · '+(k?'≈':'')+m+(k?' ('+k+' at 3:00)':''):'To is before From'}
document.addEventListener('change',ev=>{const f=ev.target.form;if(f&&f.classList.contains('plan'))nsPlan(f)})
let nsDragEl=null;window.nsDrag=false;
document.addEventListener('pointerdown',ev=>{const g=ev.target.closest&&ev.target.closest('.grip');if(g)g.closest('.pitem').draggable=true});
document.addEventListener('pointerup',()=>{if(!nsDragEl)document.querySelectorAll('.pitem[draggable=true]').forEach(c=>c.draggable=false)});
document.addEventListener('dragstart',ev=>{const c=ev.target.closest&&ev.target.closest('.pitem');if(!c)return;nsDragEl=c;window.nsDrag=true;
c.classList.add('dragging');ev.dataTransfer.effectAllowed='move';ev.dataTransfer.setData('text/plain',c.dataset.rid)});
document.addEventListener('dragover',ev=>{if(!nsDragEl)return;const l=nsDragEl.parentElement;if(!l.contains(ev.target))return;ev.preventDefault();
const o=ev.target.closest('.pitem');if(!o||o===nsDragEl)return;const r=o.getBoundingClientRect();
l.insertBefore(nsDragEl,ev.clientY>r.top+r.height/2?o.nextSibling:o)});
document.addEventListener('drop',ev=>{if(nsDragEl)ev.preventDefault()});
document.addEventListener('dragend',async()=>{const c=nsDragEl;if(!c)return;nsDragEl=null;c.draggable=false;c.classList.remove('dragging');
const l=c.parentElement,ids=[...l.querySelectorAll('.pitem')].map(x=>x.dataset.rid);
try{await fetch('/plan/order',{method:'POST',credentials:'same-origin',body:new URLSearchParams({csrf:l.dataset.csrf,ids:JSON.stringify(ids)})});
const r=await fetch('/requests.live',{credentials:'same-origin'});if(r.ok)document.getElementById('live').innerHTML=await r.text()}catch(_){}
window.nsDrag=false})
document.addEventListener('input',ev=>{const f=ev.target.form;if(!f||!f.classList.contains('addreq'))return;
const o=[...(ev.target.list||f).querySelectorAll('option')].find(x=>x.value===ev.target.value);
f.record_id.value=o?o.dataset.id:'';f.querySelector('button').disabled=!o});
function nsToast(t,bad){let d=document.getElementById('ns-toast');if(!d){d=document.createElement('div');d.id='ns-toast';document.body.appendChild(d)}
d.textContent=t;d.className=bad?'bad':'';d.style.opacity=1;clearTimeout(d._t);d._t=setTimeout(()=>d.style.opacity=0,4000)}
async function nsLive(){const r=await fetch(location.pathname+'.live'+location.search,{credentials:'same-origin'});
if(r.ok)document.getElementById('live').innerHTML=await r.text()}
document.addEventListener('submit',async ev=>{const f=ev.target;if(!(f.closest('#live')||f.classList.contains('dyn')))return;
ev.preventDefault();const b=ev.submitter;if(b)b.disabled=true;
try{const r=await fetch(b&&b.hasAttribute('formaction')?b.formAction:f.action,{method:'POST',credentials:'same-origin',body:new URLSearchParams(new FormData(f))});
const u=new URL(r.url),m=u.searchParams.get('msg');
if(r.redirected&&m!==null)nsToast(m,u.searchParams.get('err')==='1');else nsToast(r.ok?'Done.':(await r.text()).slice(0,200),!r.ok);
if(f.classList.contains('addreq')&&u.searchParams.get('err')!=='1'){f.reset();f.record_id.value=''}
await nsLive()}catch(_){f.submit();return}if(b&&!f.closest('#live'))b.disabled=f.classList.contains('addreq')})</script>"""


# the magnifier (any img with data-zoom: the full-size image, or "" = its own src). Outside #live, so a refresh
# doesn't close it. Tap: full screen; tap again: magnified at that spot (drag or swipe to move); tap: back to fit.
ZOOM = """<div id="nszoom" hidden><button type="button" class="zx" aria-label="Close">×</button><div class="zw"><img alt=""></div>
<div class="zh">Tap the photo to magnify that spot · drag to move · tap again to fit · × or Esc closes</div></div>
<script>(()=>{const z=document.getElementById('nszoom'),w=z.querySelector('.zw'),im=w.querySelector('img');let big=false,drag=null,moved=false;
function fit(){big=false;z.classList.remove('big');im.style.width=''}
function open(src){im.src=src;fit();z.hidden=false;document.body.style.overflow='hidden'}
function close(){z.hidden=true;im.removeAttribute('src');document.body.style.overflow=''}
document.addEventListener('click',ev=>{const t=ev.target.closest&&ev.target.closest('img[data-zoom]');if(!t||z.contains(t))return;
ev.preventDefault();open(t.dataset.zoom||t.currentSrc||t.src)});
im.addEventListener('click',ev=>{ev.stopPropagation();if(moved){moved=false;return}if(big){fit();return}
const r=im.getBoundingClientRect(),fx=(ev.clientX-r.left)/r.width,fy=(ev.clientY-r.top)/r.height;
big=true;z.classList.add('big');im.style.width=Math.max(r.width*2.5,im.naturalWidth||0)+'px';
requestAnimationFrame(()=>{w.scrollLeft=fx*im.offsetWidth-w.clientWidth/2;w.scrollTop=fy*im.offsetHeight-w.clientHeight/2})});
w.addEventListener('mousedown',ev=>{if(!big)return;drag={x:ev.clientX,y:ev.clientY,l:w.scrollLeft,t:w.scrollTop};moved=false;ev.preventDefault()});
addEventListener('mousemove',ev=>{if(!drag)return;const dx=ev.clientX-drag.x,dy=ev.clientY-drag.y;if(Math.abs(dx)+Math.abs(dy)>5)moved=true;
w.scrollLeft=drag.l-dx;w.scrollTop=drag.t-dy});addEventListener('mouseup',()=>{drag=null});
w.addEventListener('click',ev=>{if(ev.target===w&&!moved)close()});z.querySelector('.zx').addEventListener('click',close);
document.addEventListener('keydown',ev=>{if(ev.key==='Escape'&&!z.hidden)close()})})()</script>"""


def e(s):
    return html.escape("" if s is None else str(s), quote=True)


def page(title, body, nav=True, msg=None, err=False, refresh=None, script="", wide=False, review_n=None):
    # the refresh waits while a form in it is open or being used (it would throw away the selection)
    js = f"""<script>setInterval(async()=>{{const a=document.activeElement;
if(window.nsDrag||document.querySelector('#live details[open]')||(a&&a.closest&&a.closest('#live form')&&a.tagName!=='BUTTON'))return;
try{{const r=await fetch('{refresh}',{{credentials:'same-origin'}});
if(r.ok){{document.getElementById('live').innerHTML=await r.text()}}}}catch(_){{}}}},4000)</script>""" if refresh else ""
    badge = f'<span class="badge">{review_n}</span>' if review_n else ""
    links = (f'<nav><a href="/requests">Requests</a><a href="/review">Review{badge}</a><a href="/library">Library</a><a href="/intake">Intake</a><a href="/sessions">Sessions</a><a href="/components">Components</a></nav>'
             '<form method="post" action="/logout"><button>Log out</button></form>') if nav else ""
    note = f'<p class="msg{" err" if err else ""}">{e(msg)}</p>' if msg else ""
    cls = ' class="wide"' if wide else ""
    return (f'<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta name="robots" content="noindex"><title>{e(title)}</title><style>{CSS}</style></head><body>'
            f'<header><b>{e(title)}</b>{links}</header><main{cls}>{note}{body}</main>{ZOOM if nav else ""}{js}{script}</body></html>')


def login(title, msg=None):
    return page(title, '<form method="post" action="/login" class="card"><p>Passphrase</p>'
                       '<div class="row"><input type="password" name="passphrase" autofocus autocomplete="current-password">'
                       '<button class="go">Log in</button></div></form>', nav=False, msg=msg, err=bool(msg))


def _act(*parts):
    """A form action URL with each id percent-encoded."""
    import urllib.parse
    return "/" + "/".join(urllib.parse.quote(str(p), safe="") for p in parts)


def _btn(action, label, csrf, cls="", **fields):
    hidden = "".join(f'<input type="hidden" name="{e(k)}" value="{e(v)}">' for k, v in fields.items())
    return (f'<form method="post" action="{e(action)}"><input type="hidden" name="csrf" value="{e(csrf)}">{hidden}'
            f'<button class="{cls}">{e(label)}</button></form>')


def side_times(tracks):
    """[(label, seconds, complete)] per side from a record's tracks: "A1"/"A" -> side A, "AA 1" -> AA, "1-3" -> disc 1,
    plain numbers -> one total. complete = every track on it has a length (else the time is a lower bound)."""
    import re
    order, acc = [], {}
    for t in tracks or []:
        n = str(t.get("n") or "")
        m = re.match(r"^([A-Z]{1,3})\s*\d*$", n)
        d = re.match(r"^(\d+)-\d+$", n)
        label = m.group(1) if m else f"disc {d.group(1)}" if d else "total"
        if label not in acc:
            order.append(label)
            acc[label] = [0.0, True, 0]
        a = acc[label]
        if t.get("len"):
            a[0] += float(t["len"])
            a[2] += 1
        else:
            a[1] = False
    return [(k, acc[k][0] if acc[k][2] else None, acc[k][1]) for k in order]


def _mmss(sec):
    sec = int(round(sec))
    return f"{sec // 3600}:{sec // 60 % 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"


def sides_line(st):
    if not st:
        return ""
    parts = [f'{e(k if k.startswith(("disc", "total")) else "side " + k)} '
             + ("?" if sec is None else _mmss(sec) + ("" if full else "+")) for k, sec, full in st]
    return '<div class="muted">' + " · ".join(parts) + "</div>"


def where(rec, albums):
    """Where a record lives, as the public catalog page says it: "Shelf · between X and Y" (neighbours are the quickest
    way to find a spine). None if it isn't shelved."""
    if not rec or not rec.get("shelf"):
        return None
    row = sorted((a for a in albums if a.get("shelf") == rec["shelf"]),
                 key=lambda a: (a.get("shelf_pos") is None, a.get("shelf_pos") or 0))
    i = next((k for k, a in enumerate(row) if a["id"] == rec["id"]), None)
    left = row[i - 1] if i else None
    right = row[i + 1] if i is not None and i + 1 < len(row) else None
    name = lambda a: f"<i>{e(a['title'])}</i>"
    near = (f"between {name(left)} and {name(right)}" if left and right else f"after {name(left)} (end of shelf)" if left
            else f"before {name(right)} (start of shelf)" if right else "")
    return e(rec["shelf"]) + (" · " + near if near else "")


def _clock(ts, tz):
    return datetime.fromtimestamp(ts, ZoneInfo(tz)).strftime("%H:%M")


def _plan_form(rid, tracks, csrf, side=None, frm=None, to=None, label="Add to plan"):
    """Side / From / To over one record's tracks (a range never crosses sides). Without JS every track is listed and
    the server checks the range; with it, From/To show only the chosen side's tracks and a preview counts them."""
    from .plan import EST_S, sides, span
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
        edit = (f'<details><summary class="muted">Edit</summary>'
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


def questions(qs, csrf):
    if not qs:
        return '<p class="muted">No open questions.</p>'
    out = []
    for q in qs:
        qid = q["question_id"]
        if q.get("kind") == "which_side" and q.get("sides") and q.get("candidates"):
            rid = q["candidates"][0]["record_id"]
            out.append(f'<div class="card"><b>{e(q["prompt"])}</b><div class="row">'
                       + "".join(_btn(_act("questions", qid, "answer"), f'Side {x["side"]} – {x["title"]}', csrf, "go",
                                      answer="record", record_id=rid, side=x["side"]) for x in q["sides"])
                       + _btn(_act("questions", qid, "answer"), "Skip", csrf, answer="skip") + "</div></div>")
            continue
        if q.get("kind") == "confirm_record":
            out.append(_confirm(q, csrf))
            continue
        out.append(f'<div class="card"><b>{e(q["prompt"])}</b><form method="post" action="{e(_act('questions', qid, 'answer'))}" class="row">'
                   f'<input type="hidden" name="csrf" value="{e(csrf)}"><input type="hidden" name="answer" value="record">'
                   '<input name="artist" placeholder="Artist" required><input name="title" placeholder="Album" required>'
                   '<input name="side" placeholder="Side" size="3"><button class="go">That\'s it</button></form><div class="row">'
                   + _btn(_act("questions", qid, "answer"), "A guest's record", csrf, answer="guest")
                   + _btn(_act("questions", qid, "answer"), "Skip", csrf, answer="skip") + "</div></div>")
    return "".join(out)


def _confirm(q, csrf):
    """"Added X automatically. Right?": one click when it's right; undo / guest / skip; or name what it really was."""
    qid, act = q["question_id"], _act("questions", q["question_id"], "answer")
    c = (q.get("candidates") or [None])[0]
    if c is None:                                            # its record is gone: nothing to confirm
        return (f'<div class="card"><b>{e(q["prompt"])}</b><p class="muted">That record is no longer in the catalog.</p>'
                f'<div class="row">{_btn(act, "Dismiss", csrf, answer="skip")}</div></div>')
    return (f'<div class="card"><b>{e(q["prompt"])}</b><div class="row">'
            + _btn(act, "Yes, that's right", csrf, "go", answer="record", record_id=c["record_id"])
            + _btn(act, "Wrong – undo it", csrf, answer="undo")
            + _btn(act, "A guest's record", csrf, answer="guest")
            + _btn(act, "Skip", csrf, answer="skip") + "</div>"
            f'<details><summary class="muted">It was something else</summary><form method="post" action="{e(act)}" class="row">'
            f'<input type="hidden" name="csrf" value="{e(csrf)}"><input type="hidden" name="answer" value="record">'
            '<input name="artist" placeholder="Artist" required><input name="title" placeholder="Album" required>'
            '<input name="side" placeholder="Side" size="3"><button>That\'s the one</button></form></details></div>')


def candidates(cs, csrf):
    if not cs:
        return '<p class="muted">No candidates.</p>'
    return "".join(
        f'<div class="card"><b>{e(c["artist"])} – {e(c["title"])}</b><div class="muted">'
        + (f'first heard {e(c["first_heard"][:10])} · ' if c.get("first_heard") else "")
        + f'{e("; ".join(c.get("evidence", [])))}</div>'
        f'<div class="row">' + _btn(_act("candidates", c["id"], "confirm"), "Mine – add it", csrf, "go")
        + _btn(_act("candidates", c["id"], "reject"), "Not mine", csrf) + "</div></div>" for c in cs)


def _hms(sec):
    sec = int(sec or 0)
    return f"{sec // 3600}:{sec // 60 % 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"


def _when(iso, tz):
    if not iso:
        return ""
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(ZoneInfo(tz)).strftime("%a %d %b %H:%M")


def sessions_live(page, csrf, tz="UTC"):
    """The recording card (refreshed every few seconds while a session runs) or the start form."""
    r = page.get("recording")
    if r:
        tap = "recording" if r["connected"] else "waiting for the capture tap…"
        return (f'<div class="card"><b>● {e(r["title"])}</b> <span class="muted">{e(tap)} · {_hms(r["audio_s"])}'
                + (f' · {r["dropouts"]} dropout(s)' if r.get("dropouts") else "") + f' · since {e(_when(r["started"], tz))}</span>'
                f'<div class="row">' + _btn("/sessions/current/stop", "Stop session", csrf, "go") + "</div></div>")
    return (f'<form method="post" action="/sessions" class="card"><input type="hidden" name="csrf" value="{e(csrf)}">'
            '<b>Start a listening session</b><p class="muted">Records everything you play to an MP3 with a chapter per track, '
            'until you stop it. Private: listeners and visitors never see it.</p><div class="row">'
            '<input name="title" placeholder="Title (optional)" maxlength="200"><button class="go">Start recording</button></div></form>')


def share_row(x, csrf, base=""):
    """A finished session's share link (copy it, or stop sharing), or the button that makes one."""
    sid, sh = x["id"], x.get("share")
    if not sh:
        return ('<div class="row">' + _btn(_act("sessions", sid, "share"), "Make a share link", csrf)
                + '<span class="muted">anyone with the link can listen and download</span></div>')
    url = (base.rstrip("/") + sh["path"]) if base else sh["path"]
    return (f'<div class="row">🔗 <input readonly value="{e(url)}" size="52" onclick="this.select()">'
            f'<button type="button" onclick="navigator.clipboard.writeText(this.previousElementSibling.value);this.textContent=\'Copied\'">Copy</button>'
            + _btn(_act("sessions", sid, "share", "delete"), "Stop sharing", csrf) + "</div>")


def sessions(page, csrf, tz="UTC", share_base=""):
    out = [f'<div id="live">{sessions_live(page, csrf, tz)}</div>']
    done = [x for x in page.get("sessions") or [] if x["status"] != "recording"]
    if not done:
        out.append('<p class="muted">No finished sessions yet.</p>')
    for x in done:
        sid = x["id"]
        head = (f'<div class="card"><b>{e(x["title"])}</b> <span class="muted">{e(_when(x["started"], tz))} · {_hms(x["audio_s"])}'
                + (f' · {x["bytes"] / 1e6:.0f} MB' if x.get("bytes") else "") + "</span>")
        if x["status"] == "finishing":
            out.append(head + '<p class="muted">Building chapters… reload in a moment.</p></div>')
            continue
        if x["status"] == "failed":
            out.append(head + f'<p class="msg err">{e(x.get("error") or "failed")}</p><div class="row">'
                       + _btn(_act("sessions", sid, "delete"), "Delete", csrf) + "</div></div>")
            continue
        chs = "".join(f'<li><span class="muted">{_hms(c["start_s"])}</span> '
                      + (f'{e(c["artist"])} – ' if c.get("artist") else "") + f'{e(c["title"])}'
                      + (' <span class="muted">~</span>' if c.get("how") == "estimated" else "") + "</li>" for c in x["chapters"])
        out.append(head + f'<details><summary>{len(x["chapters"])} chapter(s)</summary><ol>{chs}</ol></details>'
                   f'<div class="row"><a href="{e(_act("sessions", sid, "audio"))}">Download MP3</a>'
                   f'<a href="{e(_act("sessions", sid, "cue"))}">Cue sheet</a>'
                   + _btn(_act("sessions", sid, "delete"), "Delete", csrf) + "</div>" + share_row(x, csrf, share_base) + "</div>")
    return "".join(out)


def big_image(src):
    """The larger version of an outside cover thumbnail, when its source serves one (Cover Art Archive: -250/-500 ->
    -1200); otherwise the same image (Discogs thumbnails are signed: no other size can be asked for)."""
    import re
    return re.sub(r"(coverartarchive\.org/.*?)-(250|500)(\.jpg)?$", r"\1-1200\3", src or "")


def _img(cover, cls="thumb", zoom=False):
    """A catalog cover (proxied through the console) or an outside image (cover options), or a blank square."""
    if not cover:
        return f'<span class="{cls}"></span>'
    src = cover if cover.startswith("https://") else "/" + cover.lstrip("/")
    return f'<img class="{cls}" src="{e(src)}" alt="" loading="lazy" referrerpolicy="no-referrer"' + (f' data-zoom="{e(big_image(src))}" title="Tap to magnify"' if zoom else "") + '>'


def _cand(it, c, csrf, act):
    """One ranked guess: cover, name, how sure, why, and the one click that says it was this."""
    own = it["id"] == "cand-" + c["record_id"]                 # a heard record's own row: "yes, it's mine"
    label = ("Mine – add it" if own else "It was this one" if it["kind"] == "candidate"
             else "This one" if c["owned"] else "This one (adds it)")
    side = c.get("side")
    pct = round(c["score"] * 100)
    cover = (f' · <a href="{e(_act("records", c["record_id"], "covers"))}">cover…</a>' if c["owned"] else "")
    return (f'<div class="cand">{_img(c.get("cover"), zoom=True)}<div class="grow"><b>{e(c["artist"])} – {e(c["title"])}</b>'
            + (f' <span class="muted">side {e(side)}</span>' if side else "")
            + f' <span class="score{"" if pct >= 50 else " lo"}">{pct}%</span>'
            + ("" if c["owned"] else ' <span class="muted">· not in your catalog yet</span>') + cover
            + ('<ul class="reasons">' + "".join(f"<li>{e(r)}</li>" for r in c["reasons"]) + "</ul>" if c["reasons"] else "")
            + "</div>" + _btn(act, label, csrf, "go", answer="record", record_id=c["record_id"], **({"side": side} if side else {}))
            + "</div>")


def player(take):
    """Listen to an archived take (the archive's FLAC through the console; seeks with byte ranges)."""
    return (f'<audio class="take" controls preload="none" src="{e(_act("takes", take, "audio"))}"></audio>')


def review_card(it, csrf, tz="UTC", ph=None, audio=None, inner=False, stale=None):
    """A review item: its guesses, lookup tools and answers. inner = the part inside a recording's card (the
    recording's own header and player are the card's); stale = you decided it over 30 minutes ago and it's still here."""
    act = _act("review", it["id"], "answer")
    out = []
    if not inner:
        ref = (f'take {it["play_id"]}' if it.get("play_id") is not None
               else f'heard on take {it["heard_on"]}' if it.get("heard_on") is not None else "")
        meta = [x for x in (ref, _when(it.get("when"), tz), (_mmss(it["duration_s"]) + " played") if it.get("duration_s") else "",
                            ("heard: " + ", ".join(it["heard"])) if it["heard"] else "", "; ".join(it.get("evidence") or [])) if x]
        out.append(f'<div class="card"><b>{e(it["prompt"])}</b>' + (f'<div class="muted">{e(" · ".join(meta))}</div>' if meta else ""))
        out.append(_stale(stale, tz))
        if it.get("play_id") is not None and str(it["play_id"]) in (audio or ()):     # its recording, to name it by ear
            out.append(f'<div class="row">{player(it["play_id"])}</div>')
    else:
        out.append(f'<div><b>{e(it["prompt"])}</b>' + (f' <span class="muted">{e("; ".join(it.get("evidence") or []))}</span>'
                                                       if it.get("evidence") else "") + "</div>")
    if it["kind"] == "which_side" and it.get("sides") and it["candidates"]:
        rid = it["candidates"][0]["record_id"]
        out.append('<div class="row">' + "".join(_btn(act, f'Side {x["side"]} – {x["title"]}', csrf, "go", answer="record",
                                                       record_id=rid, side=x["side"]) for x in it["sides"])
                   + f'<span class="muted">{e(ANSWER_DOES["pick"])}</span></div>')
    else:
        if it["candidates"]:
            out.append(f'<div class="muted">{e(ANSWER_DOES["candidate" if it["kind"] == "candidate" else "pick"])}</div>')
        out += [_cand(it, c, csrf, act) for c in it["candidates"]]
        if not it["candidates"]:
            out.append('<p class="muted">No good guesses: name it below.</p>' if it["kind"] != "candidate" else "")
    if it["kind"] != "which_side":                             # look it up: by its songs, by a photo of it (decision 73)
        from . import lookup as L
        lk, recs, pend = it.get("lookup"), (ph or {}).get("records") or [], (ph or {}).get("pending", 0)
        out += [L.photo_read(r, csrf) for r in recs]
        if lk:
            mine = next((r for r in recs if r["id"] == lk.get("intake")), None)
            printed = bool(mine and mine["kind"] != "LP" and any(s.get("title") for s in mine["sides"]))
            out.append(L.options(lk, csrf, it["id"], printed_ok=printed))
        tools = [L.look_button(it["id"], csrf)] if (it["heard"] or it["kind"] == "candidate") and not lk else []   # else: again, in its block
        out.append('<div class="row">' + "".join(tools) + L.camera(it["id"], csrf)
                   + f'<span class="lkst muted"{" data-busy" if pend else ""}>{"Reading the photo…" if pend else ""}</span></div>')
    words = {"candidate": [("Not mine – remove it", "not_mine"), ("Skip", "skip_candidate")],
             "confirm_record": [("Wrong – undo it", "undo"), ("A guest's record", "guest"), ("Skip", "skip")],
             "which_side": [("Skip", "skip")]}.get(it["kind"], [("A guest's record", "guest"), ("Skip", "skip")])
    for label, a in words:
        out.append(_choice(_btn(act, label, csrf, answer=a.replace("_candidate", "")), ANSWER_DOES[a]))
    if it["kind"] != "which_side":
        guess = next((c["artist"] for c in it["candidates"] if c.get("artist")), "")
        q = urllib.parse.urlencode({"item": it["id"], **({"artist": guess} if guess else {})})
        out.append(f'<div class="row"><a href="/find?{e(q)}">It was a record that isn\'t in your catalog: search MusicBrainz / '
                   'Discogs, or paste a link…</a></div>')
    if it["kind"] in ("what_record", "confirm_record") and not inner:
        out.append(f'<details><summary class="muted">It was something else</summary><form method="post" action="{e(act)}" class="row">'
                   f'<input type="hidden" name="csrf" value="{e(csrf)}"><input type="hidden" name="answer" value="record">'
                   '<input name="artist" placeholder="Artist" required><input name="title" placeholder="Album" required>'
                   '<input name="side" placeholder="Side" size="3"><button>That\'s the one</button></form></details>')
    return "".join(out) + ("" if inner else "</div>")


# what answering a review question does, and when (decision 83: no button leaves you guessing)
ANSWER_DOES = {
    "pick": "Picking one labels the play now; its recording is filed under that side at the archive keeper's next run "
            "(within 5 minutes).",
    "candidate": "Picking it adds the record to your catalog now (picking another one of yours says it was that).",
    "skip": "Puts the question away now, unanswered. Its recording (if any) stays here.",
    "skip_candidate": "Not now: hides it for 30 minutes, then it's back.",
    "guest": "Notes it as a guest's record now: never asked about again. Its recording (if any) stays here to keep or "
             "delete.",
    "not_mine": "Removes this card now and notes the record as not yours: it isn't suggested again. Any recording "
                "stays where it is.",
    "undo": "Removes the record from your catalog now (it was added by mistake).",
}


def _stale(d, tz):
    """The banner on a card you decided over 30 minutes ago that is still here."""
    if not d:
        return ""
    return (f'<div class="msg err">You chose this at {e(_clock(d["at"], tz))}: “{e(d["what"])}” It hasn\'t happened yet. '
            'Choose again, or check the Components page (the fingerprint store or the archive may be down).</div>')


def review_live(items, csrf, tz="UTC", photos=None, audio=None, takes=None, albums=None, decided=None):
    """The part of Review that refreshes: the recordings queue, then the record questions. photos = {item id:
    {"records": intake records taken for it, "pending": photos not read yet}}; audio = takes the archive has a
    recording of; takes = the archive's unfiled recordings (None = the archive didn't answer); decided = what you
    chose lately (console.decided.Decided)."""
    return queue(items, takes, csrf, tz, albums, photos, audio, decided)


def review(items, csrf, tz="UTC", albums=None, photos=None, audio=None, takes=None, decided=None):
    """Everything waiting for a decision (decision 88): one card per recording, then the records heard that aren't in
    your catalog, then the records still missing a cover."""
    from . import lookup as L
    body = L.CSS + f'<div id="live">{review_live(items, csrf, tz, photos, audio, takes, albums, decided)}</div>'
    bare_ = bare(albums)
    if bare_:
        body += (f'<details class="card"><summary><b>Records without a cover</b> <span class="muted">({len(bare_)})</span></summary>'
                 f'<div class="row"><a href="/nocover/next">Work through them, one after another →</a></div><div>'
                 + "".join(f'<div><a href="{e(_act("records", a["id"], "covers"))}?from=nocover">{e(a["artist"])} – {e(a["title"])}</a></div>' for a in bare_)
                 + "</div></details>")
    return body + L.JS


def bare_key(a):
    return (a["artist"].lower(), a["title"].lower(), a["id"])


def bare(albums):
    """Records without a cover, in the order the Review page lists them."""
    return sorted((a for a in albums or [] if not a.get("cover")), key=bare_key)


def cover_picker(rec, options, csrf, left=None, from_library=False):
    """A record's cover choices, side by side: the current one marked, any other one click. left = working through
    the records without a cover (how many remain): picking (or skipping) moves on to the next one."""
    rid = rec["id"]
    more = {"from": "nocover"} if left is not None else {"from": "library"} if from_library else {}
    name = f'{rec["artist"]} – {rec["title"]}' if rec.get("artist") else rid
    others = [o for o in options if o["id"] != "current"]
    cards = []
    for o in options:
        cur = o["id"] == "current"
        cards.append(f'<div class="card{" cur" if cur else ""}"><a href="{e(o["url"] if o["url"].startswith("https://") else "/" + o["url"])}" '
                     f'target="_blank" rel="noopener noreferrer">{_img(o["thumb"], "")}</a><div class="muted">{e(o["label"])}</div>'
                     + ('<div class="muted">in use</div>' if cur else
                        _btn(_act("records", rid, "cover"), "Use this cover", csrf, "go", option=o["id"], **more)) + "</div>")
    none = "" if others else '<p class="muted">No other covers found on the Cover Art Archive or Discogs for this record.</p>'
    if left is not None:
        nxt = "/nocover/next?after=" + _act(rid)[1:]
        how = (f'<div class="row"><a href="/review">← Review</a><span class="muted">{left} without a cover · picking one moves on to the next</span>'
               f'<a href="{e(nxt)}">Skip – next record →</a></div>')
    elif from_library:
        how = (f'<div class="row"><a href="/library/record?id={_act(rid)[1:]}">← Back to the record</a>'
               '<span class="muted">picking one takes you back to it</span></div>')
    else:
        how = '<div class="row"><a href="/review">← Review</a><span class="muted">picking one takes you back to Review</span></div>'
    return f'{how}<h3>{e(name)}</h3>{none}<div class="cgrid">{"".join(cards)}</div>'



WHY = {"overlong": "Too long for its side", "incomplete": "Part of a side", "set_aside": "Set aside",
       "waiting": "Waiting for its record", "unidentified": "Nothing named it"}
WHY_MORE = {"overlong": "More music than the side holds: a set, a skip that ran on, two sides without a gap.",
            "incomplete": "Pieced together from several plays of one side, but part of the side never reached the archive.",
            "set_aside": "Its play was set aside by hand (a skip, a dirty record, a set).",
            "waiting": "Its record isn't known yet (or isn't in the catalog): pick a guess, look it up, or name it below.",
            "unidentified": "No recognizer knew it: listen, then name it or keep it as a session."}
NEXT_RUN = "at the archive keeper's next run (within 5 minutes)"
LONGEST_SIDE_S = 1920.0           # = the keeper's SIDE_CAP_S: no vinyl side holds more than this
# what each choice does, and when: shown beside every button (decision 83: no button leaves you guessing)
DOES = {
    "file": "Moves it under that side now, however long or incomplete. The music library picks it up within 5 minutes.",
    "restore": f"Brings the play back with that label; the recording is filed under the side {NEXT_RUN}.",
    "restore_bare": "Brings the play back and judges its prints again now. If they name a record side, the recording "
                    f"is filed {NEXT_RUN}; if not, it waits here for a name.",
    "name": f"Labels the play now; the recording is filed under that side {NEXT_RUN} (it comes back here if it's too "
            "long for that side).",
    "join": f"Makes them one play of that side now; the recordings are spliced into one and filed {NEXT_RUN}.",
    "join_next": f"Makes the two one play now; the recordings are spliced into one {NEXT_RUN}.",
    "session": "Copies it to Sessions (a minute or two, longer for a long one), then removes it from here. "
               "Sessions are never in the music library.",
    "delete": "Moves the audio to the archive's trash now; it's deleted for good after the trash's time limit (7 days "
              "unless set otherwise), or sooner once the trash passes its size limit. Components → archive → Empty the "
              "trash deletes it at once.",
}


def _choice(form, note):
    return f'<div class="row">{form}<span class="muted">{e(note)}</span></div>'


def _coming(c, names, by_take, tz):
    if c["what"] == "file":
        return (f'Decided: filed under {names.get(c["record_id"]) or c["record_id"]} side {c["side"]} {NEXT_RUN}. '
                'Nothing more to do here.')
    if c["what"] == "join":
        into = by_take.get(c["into"])
        when = f'the recording of {_when(into["recorded"], tz)}' if into else f'take {c["into"]}'
        return f"Decided: spliced onto {when} {NEXT_RUN}. Nothing more to do here."
    return f"Decided: its play was thrown out, so the recording is deleted {NEXT_RUN}."


def rec_key(play):
    return f"rec:{play}"


def item_key(item_id):
    return f"item:{item_id}"


def queue_keys(items, takes):
    """Every decided-key Review shows now (for Decided.settle)."""
    keys = {item_key(it["id"]) for it in items}
    keys |= {rec_key(it["play_id"]) for it in items if it.get("play_id") is not None}
    keys |= {rec_key(t["take"]) for t in takes or []}
    return keys


def queue_count(items, takes, decided=None):
    """How many cards Review shows (the nav badge): recordings and record questions not hidden."""
    recs, _, qs = _sorted(items, takes, decided)
    return len(recs) + len(qs)


def _sorted(items, takes, decided):
    """-> (recordings [(key, take or None, review item or None, stale)], hidden [(when, text)], questions
    [(item, stale)]). A recording is a take the archive holds and/or a review item about its play."""
    takes = takes or []
    by_play = {str(it["play_id"]): it for it in items if it.get("play_id") is not None}
    recs, hidden, qs = [], [], []
    seen = set()
    for t in takes:
        ri = by_play.get(str(t["take"]))
        keys = [rec_key(t["take"])] + ([item_key(ri["id"])] if ri else [])
        seen.add(str(t["take"]))
        h = decided.hidden(*keys) if decided else None
        if h:
            hidden.append((h["at"], t, ri, h["what"], keys))
        elif t.get("coming") or t.get("saving"):
            hidden.append((None, t, ri, None, keys))
        else:
            recs.append((t["recorded"], t, ri, decided.stale(*keys) if decided else None))
    for it in items:
        if it.get("play_id") is not None and str(it["play_id"]) in seen:
            continue
        keys = [item_key(it["id"])] + ([rec_key(it["play_id"])] if it.get("play_id") is not None else [])
        h = decided.hidden(*keys) if decided else None
        if h:
            hidden.append((h["at"], None, it, h["what"], keys))
            continue
        st = decided.stale(*keys) if decided else None
        if it.get("play_id") is not None:
            recs.append((it.get("when") or "", None, it, st))
        else:
            qs.append((it, st))
    recs.sort(key=lambda x: x[0] or "", reverse=True)
    return recs, hidden, qs


def queue(items, takes, csrf, tz="UTC", albums=None, photos=None, audio=None, decided=None):
    """Review (decision 88): one card per recording - the archive's unfiled take and the question about its play
    together - then the records heard that aren't in your catalog. A card you acted on is hidden while the change
    works through (at most 30 minutes; "Recently decided" lists them), then shown again, marked, if it's still here."""
    names = {a["id"]: f'{a["artist"]} – {a["title"]}' for a in albums or []}
    photos = photos or {}
    recs, hidden, qs = _sorted(items, takes, decided)
    out = []
    if takes is None:
        out.append('<p class="msg err">The archive didn\'t answer: recordings it holds aren\'t shown, only the questions.</p>')
    if not recs and not qs:
        out.append('<p class="muted">Nothing to decide: every recording is filed and every heard record decided.</p>')
    else:
        out.append(f'<p class="muted">{len(recs)} recording(s) to sort, {len(qs)} record question(s). Each button says what '
                   'it does and when; a card you act on is hidden until that has happened (at most 30 minutes).</p>')
    if hidden:
        rows = []
        for at, t, ri, what, keys in sorted(hidden, key=lambda x: x[0] or 0, reverse=True):
            label = (f'{_when(t["recorded"], tz)} · {_mmss(t.get("music_s") or t["seconds"])}' if t
                     else ri["prompt"])
            if what is None:
                what = (_coming(t["coming"], names, {x["take"]: x for x in takes or []}, tz) if t.get("coming")
                        else "Decided: being copied to Sessions; it leaves here when done.")
                when = ""
            else:
                when = _clock(at, tz) + " · "
            again = "" if at is None else _btn("/decided/forget", "Show it again", csrf, key=",".join(keys))
            rows.append(f'<div class="row"><span class="grow">{e(when)}{e(label)} — {e(what)}</span>{again}</div>'
                        + ("" if at is None else '<div class="muted">Show it again: puts its card back now, as if you hadn\'t '
                           'chosen (what you chose still happens).</div>'))
        out.append(f'<details class="card"><summary><b>Recently decided</b> <span class="muted">({len(hidden)}: hidden while '
                   'it happens, at most 30 minutes)</span></summary>' + "".join(rows) + "</details>")
    live = [t for _, t, _, _ in recs if t]
    asked = {str(ri["play_id"]) for _, t, ri, _ in recs if t and ri and ri.get("play_id") is not None}
    out += _bulk(live, csrf, albums, names, asked, tz)
    out += [_rec_card(t, ri, st, csrf, tz, albums, names, live, photos, audio) for _, t, ri, st in recs]
    if qs:
        out.append('<h3>Records heard that aren\'t in your catalog</h3>')
        out += [review_card(it, csrf, tz, photos.get(it["id"]), audio, stale=st) for it, st in qs]
    if albums:                                                                     # one list for every "Name it"
        label = lambda a: f'{a["artist"]} – {a["title"]}' + (f' ({a["kind"]})' if a.get("kind") and a["kind"] != "LP" else "")
        mine = sorted((a for a in albums if not a.get("visitor")), key=lambda a: (a["artist"].lower(), a["title"].lower()))
        n = {}
        for a in mine:
            n[label(a)] = n.get(label(a), 0) + 1
        name = lambda a: label(a) + (f' · {a["id"].split(":")[0]} {a["id"].split(":", 1)[-1][:12]}' if n[label(a)] > 1 else "")
        out.append('<datalist id="ns-albums">' + "".join(
            f'<option value="{e(name(a))}" data-id="{e(a["id"])}"></option>' for a in mine) + "</datalist>")
    return "".join(out)


def _bulk(live, csrf, albums, names, asked=(), tz="UTC"):
    from needlestack.archive.keeper import side_limits
    from needlestack.identifier import joins
    limit = side_limits({"albums": albums or []})
    names_of = lambda t: f'{names.get(t["record_id"]) or t["record_id"]} side {t["side"]}'   # noqa: E731
    ok = [t for t in live if joins.acceptable(t, limit) == "restore"]         # too-long ones: one at a time
    gone, cut, out = joins.flushable(live, asked), joins.incomplete(live), []

    def bulk(action, label, items, confirm):
        only = sum(1 for t in items if t["only_copy"])
        which = ", ".join(f'take {t["take"]} ({_when(t["recorded"], tz)}, {_mmss(t.get("music_s") or t["seconds"])})'
                          for t in items[:8]) + (f" and {len(items) - 8} more" if len(items) > 8 else "")
        return (f'<form method="post" action="{action}" onsubmit="return confirm(\'{confirm} {len(items)} recording(s)? '
                f'{only} exist nowhere else. {e(which)}\')"><input type="hidden" name="csrf" value="{e(csrf)}">'
                f'<input type="hidden" name="takes" value="{e(",".join(t["take"] for t in items))}">'
                f'<button>{e(label)}</button></form>')
    if ok:
        out.append(f'<div class="card"><b>{len(ok)} set aside but labelled with a record and side</b>'
                   f'<div class="muted">{e("; ".join(names_of(t) for t in ok))}</div>'
                   + _choice(_btn("/unfiled/accept", f"Accept all {len(ok)}", csrf, cls="go", takes=",".join(t["take"] for t in ok)),
                             "Each play is brought back and its recording filed under its side " + NEXT_RUN
                             + ". Too-long recordings aren't included: decide those one at a time.")
                   + '</div>')
    if cut:
        out.append(f'<div class="card"><b>{len(cut)} incomplete side(s)</b> <span class="muted">pieced together from '
                   f'several plays, part of the side missing: {e("; ".join(names_of(t) for t in cut if t.get("record_id")))}'
                   '</span>' + _choice(bulk("/unfiled/incomplete", f"Move these {len(cut)} to the trash", cut, "Move to the trash:"), DOES["delete"])
                   + '</div>')
    if gone:
        out.append(f'<div class="card"><b>{len(gone)} nothing identified</b> <span class="muted">no song heard, no record '
                   'named, not next to other recordings</span>'
                   + _choice(bulk("/unfiled/flush", f"Move these {len(gone)} to the trash", gone, "Move to the trash:"), DOES["delete"]) + '</div>')
    return out


def _rec_card(t, ri, stale, csrf, tz, albums, names, live, photos, audio):
    """One recording: what the archive holds (t, may be None) and the question about its play (ri, may be None)."""
    if t is None:
        return review_card(ri, csrf, tz, photos.get(ri["id"]), audio, stale=stale)
    from needlestack.archive.keeper import side_limits
    from needlestack.identifier import joins
    limit = side_limits({"albums": albums or []})
    by_take = {x["take"]: x for x in live}
    found = [s for s in joins.suggest(live, albums or []) if any(by_take[x]["why"] == "set_aside" for x in s["takes"])]
    starts = {s["takes"][0]: s for s in found}
    part_of = {x: s["takes"][0] for s in found for x in s["takes"][1:]}
    nxt = {}
    for run in joins.chains(live):
        for x, y in zip(run, run[1:]):
            nxt[x["take"]] = y
    names_of = lambda t: f'{names.get(t["record_id"]) or t["record_id"]} side {t["side"]}'   # noqa: E731
    rec = names.get(t.get("record_id")) or t.get("record_id")
    music = t.get("music_s") or t["seconds"]
    head = [f'take {t["take"]}', _when(t["recorded"], tz), _mmss(music) + " of music", f'{t["bytes"] / 1e6:.0f} MB' if t.get("bytes") else ""]
    more = (t.get("short") or {}).get("why") or (t.get("overlong") or {}).get("why") or WHY_MORE[t["why"]]
    u = t.get("unfiled") or {}
    out = [f'<div class="card"><b>{e(WHY[t["why"]])}</b> <span class="muted">{e(" · ".join(x for x in head if x))}</span>',
           _stale(stale, tz), f'<div class="muted">{e(more)}</div>']
    if u:
        out.append(f'<div class="muted">You said it isn\'t {e(names.get(u.get("record_id")) or u.get("record_id"))} side '
                   f'{e(u.get("side"))} ({e(_when(u.get("at"), tz))}).</div>')
    if rec:
        out.append(f'<div>Labelled: {e(rec)}' + (f' side {e(t["side"])}' if t.get("side") else "") + "</div>")
    if t["songs"]:
        out.append(f'<div class="muted">Heard: {e(", ".join(t["songs"]))}</div>')
    if music > LONGEST_SIDE_S:
        out.append(f'<div class="muted">{_mmss(music)} is more than any vinyl side holds: it is more than one record '
                   '(or both sides).</div>')
    s = starts.get(t["take"])
    if s:
        out.append(f'<div>With the next {len(s["takes"]) - 1} recording(s) this fits {e(s["record"])} side '
                   f'{e(s["side"])}, in order: {e(", ".join(s["songs"]))}</div>')
    if t["take"] in part_of:
        out.append(f'<div class="muted">Fits one side with the recording of '
                   f'{e(_when(by_take[part_of[t["take"]]]["recorded"], tz))}: join them there.</div>')
    out.append(f'<div class="row">{player(t["take"])}</div>')
    if ri:                                                       # the question about its play, inside its card
        out.append(review_card(ri, csrf, tz, photos.get(ri["id"]), audio, inner=True))
    how = joins.acceptable(t, limit)
    if how == "restore":
        out.append(_choice(_btn(_act("plays", t["take"], "restore"), f"Accept as {names_of(t)}", csrf, cls="go",
                                back="/review"), DOES["restore"]))
    elif how == "file" or (t["why"] == "incomplete" and t.get("record_id") and t.get("side")):
        warn = (f" It's {_mmss(music)}: longer than any vinyl side, so it's very likely not one side."
                if music > LONGEST_SIDE_S else "")
        out.append(_choice(_btn(_act("takes", t["take"], "file"), f"File under {names_of(t)} now"
                                + (" anyway" if t["why"] in ("incomplete", "overlong") else ""), csrf, cls="go" if not warn else ""),
                           DOES["file"] + warn))
    if s:
        out.append(_choice(f'<form method="post" action="{e(_act("plays", t["take"], "join"))}">'
                           f'<input type="hidden" name="csrf" value="{e(csrf)}">'
                           f'<input type="hidden" name="plays" value="{e(",".join(s["takes"][1:]))}">'
                           f'<input type="hidden" name="record_id" value="{e(s["record_id"])}">'
                           f'<input type="hidden" name="side" value="{e(s["side"])}">'
                           '<button class="go">Join them as one play of this side</button></form>', DOES["join"]))
    elif t["take"] in nxt and t["take"] not in part_of:
        nb = nxt[t["take"]]
        out.append(_choice(f'<form method="post" action="{e(_act("plays", t["take"], "join"))}">'
                           f'<input type="hidden" name="csrf" value="{e(csrf)}"><input type="hidden" name="plays" value="{e(nb["take"])}">'
                           f'<button>Join with the next recording ({e(_when(nb["recorded"], tz)[-5:])})</button></form>',
                           DOES["join_next"]))
    if albums and t["why"] != "incomplete":   # identified by ear, or named wrongly: name it (also brings a set-aside play back)
        target = (_act("review", ri["id"], "answer") if ri and ri["kind"] in ("what_record", "confirm_record")
                  else _act("plays", t["take"], "label"))
        extra = '<input type="hidden" name="answer" value="record">' if target.startswith("/review/") else ""
        out.append(_choice(f'<form method="post" action="{e(target)}" class="row addreq">'
                           f'<input type="hidden" name="csrf" value="{e(csrf)}"><input type="hidden" name="record_id" value="">{extra}'
                           f'<input type="hidden" name="rec" value="{e(t["take"])}">'
                           '<input name="pick" list="ns-albums" placeholder="It was… (artist or title)" autocomplete="off" size="30">'
                           '<input name="side" placeholder="Side" size="3"><button class="go" disabled>Name it</button></form>',
                           DOES["name"]))
    if t["why"] == "set_aside" and not how:
        out.append(_choice(_btn(_act("plays", t["take"], "restore"), "Bring the play back", csrf, back="/review"),
                           DOES["restore_bare"]))
    out.append(_choice(f'<form method="post" action="{e(_act("takes", t["take"], "session"))}" class="row">'
                       f'<input type="hidden" name="csrf" value="{e(csrf)}"><input name="title" placeholder="Session title (optional)">'
                       '<button>Keep as a session</button></form>', DOES["session"]))
    warn = "Its audio exists nowhere else." if t["only_copy"] else "A session holds a copy."
    out.append(_choice(f'<form method="post" action="{e(_act("takes", t["take"], "delete"))}" onsubmit="return confirm(\'Move this '
                       f'recording to the trash? {e(warn)}\')"><input type="hidden" name="csrf" value="{e(csrf)}">'
                       '<input type="hidden" name="back" value="/review"><button>Move to the trash</button></form>',
                       f'{DOES["delete"]} {warn}') + '</div>')
    return "".join(out)


def unfiled(takes, csrf, tz="UTC", albums=None, decided=None):
    """Recordings only (the queue without questions): kept for callers of the old Unfiled page."""
    return queue([], takes, csrf, tz, albums, decided=decided)
