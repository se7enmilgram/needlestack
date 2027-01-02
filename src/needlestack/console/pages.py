"""The console's shared rendering toolkit (decision 111): the layout and nav, the CSS and page scripts, escaping, forms
and buttons, times and lengths. Every part renders with these; what a page shows is the part's business."""
from __future__ import annotations

import html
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


def page(title, body, nav=None, msg=None, err=False, refresh=None, script="", wide=False):
    """A whole page. nav = [(label, href, badge count or None)]: the loaded parts' entries, built by the shell; None =
    no header (the login page)."""
    # the refresh waits while a form in it is open or being used (it would throw away the selection)
    js = f"""<script>setInterval(async()=>{{const a=document.activeElement;
if(window.nsDrag||document.querySelector('#live details[open]')||(a&&a.closest&&a.closest('#live form')&&a.tagName!=='BUTTON'))return;
try{{const r=await fetch('{refresh}',{{credentials:'same-origin'}});
if(r.ok){{document.getElementById('live').innerHTML=await r.text()}}}}catch(_){{}}}},4000)</script>""" if refresh else ""
    links = ('<nav>' + "".join(f'<a href="{e(href)}">{e(label)}' + (f'<span class="badge">{n}</span>' if n else "") + "</a>"
                               for label, href, n in nav) + '</nav>'
             '<form method="post" action="/logout"><button>Log out</button></form>') if nav is not None else ""
    note = f'<p class="msg{" err" if err else ""}">{e(msg)}</p>' if msg else ""
    cls = ' class="wide"' if wide else ""
    return (f'<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta name="robots" content="noindex"><title>{e(title)}</title><style>{CSS}</style></head><body>'
            f'<header><b>{e(title)}</b>{links}</header><main{cls}>{note}{body}</main>{ZOOM if nav is not None else ""}{js}{script}</body></html>')


def login(title, msg=None):
    return page(title, '<form method="post" action="/login" class="card"><p>Passphrase</p>'
                       '<div class="row"><input type="password" name="passphrase" autofocus autocomplete="current-password">'
                       '<button class="go">Log in</button></div></form>', msg=msg, err=bool(msg))


def wrong_host(title, host):
    """The 403 for a name the console doesn't answer to (the DNS rebinding guard): which key to add it to."""
    name = host.rsplit(":", 1)[0] if not host.startswith("[") and host.count(":") == 1 else host
    return page(title, f'<div class="card"><p>The console doesn\'t answer to the name <b>{e(name)}</b>.</p>'
                       '<p>Use its address, or add the name to <code>[http] allowed_hosts</code> in needlestack.toml '
                       f'(<code>allowed_hosts = ["{e(name.rstrip("."))}"]</code>) and restart the console. '
                       'This stops another site from pointing its own name at this address (DNS rebinding).</p></div>',
                msg="Not this name", err=True)


def _act(*parts):
    """A form action URL with each id percent-encoded."""
    import urllib.parse
    return "/" + "/".join(urllib.parse.quote(str(p), safe="") for p in parts)


def _btn(action, label, csrf, cls="", **fields):
    hidden = "".join(f'<input type="hidden" name="{e(k)}" value="{e(v)}">' for k, v in fields.items())
    return (f'<form method="post" action="{e(action)}"><input type="hidden" name="csrf" value="{e(csrf)}">{hidden}'
            f'<button class="{cls}">{e(label)}</button></form>')


def _choice(form, note):
    return f'<div class="row">{form}<span class="muted">{e(note)}</span></div>'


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


def _hms(sec):
    sec = int(sec or 0)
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


def _when(iso, tz):
    if not iso:
        return ""
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(ZoneInfo(tz)).strftime("%a %d %b %H:%M")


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


def rec_back(m, f):
    """Where a take / play change returns: the Library record page or Review, whichever it came from (only those),
    else the Library. (An ACTIONS "back" for the archive and the fingerprint store's parts.)"""
    import re
    b = f.get("back") or ""
    return b if re.fullmatch(r"/library/record\?id=[A-Za-z0-9%._~+-]+|/review", b) else "/library"
