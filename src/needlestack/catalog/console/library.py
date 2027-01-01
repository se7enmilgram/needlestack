"""The catalog's Library pages: every record with search and filters, a record editor, and each shelf in order (drag,
or up/down, to move a record). Reads are getCatalog / getRecord; every change is one updateRecord or deleteRecord. A
record's plays and recordings card holds the fingerprint store's and the archive's blocks (prints.console,
archive.console), each when that component is configured."""
from __future__ import annotations

import re
import urllib.parse

from needlestack.console.pages import _act, _img, _mmss, e, side_times, sides_line, where

KINDS = ("LP", '7"', "10\"", '12"')
RPMS = (33, 45, 78)

CSS = """<style>.lbar{display:flex;gap:.5em;flex-wrap:wrap;align-items:center;margin:.3em 0 .8em}.lbar label{white-space:nowrap}
.lrow{display:flex;gap:.6em;align-items:center;padding:.3em .4em;border-bottom:1px solid #262626;color:#eee;text-decoration:none}
.lrow:hover{background:#1c1c1c}.lrow .thumb,.litem .thumb{width:40px;height:40px}.lrow .grow{flex:1;min-width:0}
.chips a{margin-right:.8em}.litem{display:flex;gap:.6em;align-items:center;margin:.3em 0;padding:.35em .6em}
.litem .grow{flex:1;min-width:0}.litem .n{color:#888;width:2.2em;text-align:right;font-variant-numeric:tabular-nums}
.ed label{display:block;margin:.45em 0 .1em;color:#aaa;font-size:.9em}.ed input,.ed select{min-width:18em}
.edtop{display:flex;gap:1em;align-items:flex-start;flex-wrap:wrap}.edtop img,.edtop .big{width:180px;height:180px;object-fit:cover;border-radius:6px;background:#333}
.measured{color:#db8}.rec h4{margin:.7em 0 .2em}.rec .take{display:flex;gap:.6em;align-items:center;flex-wrap:wrap;padding:.25em 0;
border-bottom:1px solid #262626}.rec .take .grow{flex:1;min-width:14em}.rec .take form{display:inline}.rec .role{font-weight:bold;min-width:4.5em}
.rec .best{color:#8c8}.rec .gone{color:#888}</style>"""

# filters run in the page (a few hundred rows); they're remembered for this tab so ← Library comes back to them
LIST_JS = """<script>(()=>{const q=document.getElementById('lq'),sh=document.getElementById('lshelf'),k=document.getElementById('lkind'),
nc=document.getElementById('lnocover'),nl=document.getElementById('lnolen'),cnt=document.getElementById('lcount'),sv=document.getElementById('lshelfview');
const p=new URLSearchParams(location.search.slice(1)||sessionStorage.getItem('nsLib')||'');
q.value=p.get('q')||'';sh.value=p.get('shelf')||'';k.value=p.get('kind')||'';nc.checked=p.get('nocover')==='1';nl.checked=p.get('nolen')==='1';
function run(){const t=q.value.trim().toLowerCase().split(/\\s+/).filter(Boolean);let n=0;
for(const r of document.querySelectorAll('.lrow')){const d=r.dataset;
const ok=t.every(w=>d.s.includes(w))&&(!sh.value||(sh.value==='-'?!d.shelf:d.shelf===sh.value))&&(!k.value||d.kind===k.value)
&&(!nc.checked||d.nocover)&&(!nl.checked||d.nolen);r.hidden=!ok;if(ok)n++}
cnt.textContent=n;const s=new URLSearchParams();if(q.value.trim())s.set('q',q.value.trim());if(sh.value)s.set('shelf',sh.value);
if(k.value)s.set('kind',k.value);if(nc.checked)s.set('nocover','1');if(nl.checked)s.set('nolen','1');
sessionStorage.setItem('nsLib',s.toString());history.replaceState(null,'','/library'+(s.toString()?'?'+s:''));
sv.hidden=!sh.value||sh.value==='-';sv.href='/library/shelf?name='+encodeURIComponent(sh.value)}
for(const el of [q,sh,k,nc,nl])el.addEventListener('input',run);
document.querySelectorAll('.chips a').forEach(a=>a.addEventListener('click',ev=>{ev.preventDefault();const c=new URLSearchParams(a.search.slice(1));
q.value='';sh.value=c.get('shelf')||'';k.value='';nc.checked=c.get('nocover')==='1';nl.checked=c.get('nolen')==='1';run()}));run()})()</script>"""

# moving a record on a shelf: drop it between two others and it takes the position halfway between theirs
SHELF_JS = """<script>let nsLd=null;
document.addEventListener('pointerdown',ev=>{const g=ev.target.closest&&ev.target.closest('.grip');if(g)g.closest('.litem').draggable=true});
document.addEventListener('pointerup',()=>{if(!nsLd)document.querySelectorAll('.litem[draggable=true]').forEach(c=>c.draggable=false)});
document.addEventListener('dragstart',ev=>{const c=ev.target.closest&&ev.target.closest('.litem');if(!c)return;nsLd=c;window.nsDrag=true;
c.classList.add('dragging');c._from=[...c.parentElement.children].indexOf(c);ev.dataTransfer.effectAllowed='move';ev.dataTransfer.setData('text/plain',c.dataset.id)});
document.addEventListener('dragover',ev=>{if(!nsLd)return;const l=nsLd.parentElement;if(!l.contains(ev.target))return;ev.preventDefault();
const o=ev.target.closest('.litem');if(!o||o===nsLd)return;const r=o.getBoundingClientRect();
l.insertBefore(nsLd,ev.clientY>r.top+r.height/2?o.nextSibling:o)});
document.addEventListener('drop',ev=>{if(nsLd)ev.preventDefault()});
document.addEventListener('dragend',async()=>{const c=nsLd;if(!c)return;nsLd=null;c.draggable=false;c.classList.remove('dragging');
const a=c.previousElementSibling,b=c.nextElementSibling,pa=a&&+a.dataset.pos,pb=b&&+b.dataset.pos;
const pos=a&&b?(pa+pb)/2:a?pa+1:b?pb-1:1,l=c.parentElement;
if([...l.children].indexOf(c)!==c._from){try{const r=await fetch('/records/'+encodeURIComponent(c.dataset.id),{method:'POST',
credentials:'same-origin',body:new URLSearchParams({csrf:l.dataset.csrf,shelf_pos:String(pos),shelf_pos_was:c.dataset.pos,back:l.dataset.back})});
const u=new URL(r.url);nsToast(u.searchParams.get('msg')||'Moved.',u.searchParams.get('err')==='1')}catch(_){}}
await nsLive();window.nsDrag=false})</script>"""


def _num(x):
    """A shelf position as the form carries it (12.0 -> "12", 12.5 -> "12.5")."""
    return "" if x is None else (str(int(x)) if float(x).is_integer() else repr(float(x)))


def shelves(albums):
    """{shelf name: records on it, in shelf order}."""
    out = {}
    for a in albums or []:
        if a.get("shelf"):
            out.setdefault(a["shelf"], []).append(a)
    for v in out.values():
        v.sort(key=lambda a: (a.get("shelf_pos") is None, a.get("shelf_pos") or 0, a["artist"].lower(), a["title"].lower()))
    return dict(sorted(out.items(), key=lambda kv: kv[0].lower()))


def no_lengths(a):
    return any(t.get("len") is None for t in a.get("tracks") or []) or not a.get("tracks")


def _sides_area(prefix, sides, note):
    return "".join(f'<label>Side {s}<textarea name="{prefix}{s}" rows="5" cols="40" placeholder="{e(note)}"></textarea></label>'
                   for s in sides)


def add_by_hand(csrf):
    """A record typed in (manual_record on addRecord): made as typed, never looked up. Sides A and B, C and D under
    More sides; one track per line, an optional "A1." in front and "3:45" at the end."""
    note = "one track per line: A1. Title 3:45 (position and length optional)"
    kinds = "".join(f'<option{" selected" if k == "LP" else ""}>{e(k)}</option>' for k in KINDS)
    return (f'<details class="card"><summary><b>Add a record by hand</b> <span class="muted">typed in, never looked up'
            f'</span></summary><form method="post" action="/records" class="ed" style="display:block">'
            f'<input type="hidden" name="csrf" value="{e(csrf)}"><input type="hidden" name="manual" value="1">'
            '<label>Artist</label><input name="artist" required><label>Title</label><input name="title" required>'
            f'<div class="row"><span><label>Kind</label><select name="kind">{kinds}</select></span>'
            '<span><label>Year</label><input name="year" size="5" pattern="[0-9]{4}" placeholder="1971"></span></div>'
            f'<div class="row">{_sides_area("side_", "AB", note)}</div>'
            f'<details><summary class="muted">More sides</summary><div class="row">{_sides_area("side_", "CD", note)}</div></details>'
            '<div class="row"><button class="go">Add it (now)</button><span class="muted">Adds it to your records now; a record '
            'you already have says so instead.</span></div></form></details>')


def library(albums, lookups=True, csrf=None):
    """Every record, filterable here in the page: text, shelf (or not shelved), kind, no cover, missing track lengths.
    Adding a record by search or link needs lookups; without them records come in through Intake (typed in)."""
    albums = sorted(albums or [], key=lambda a: (a["artist"].lower(), a["title"].lower(), a["id"]))
    sh = shelves(albums)
    bare = sum(1 for a in albums if not a.get("cover"))
    loose = sum(1 for a in albums if not a.get("shelf"))
    short = sum(1 for a in albums if no_lengths(a))
    kinds = sorted({a["kind"] for a in albums}, key=lambda k: (k not in KINDS, KINDS.index(k) if k in KINDS else 0, k))
    chips = (('<div class="row"><a href="/find">Add a record… (search MusicBrainz / Discogs, or a link)</a></div>' if lookups else "")
             + (add_by_hand(csrf) if csrf else "")
             + f'<div class="chips muted"><a href="/library?shelf=-">{loose} not shelved</a><a href="/library?nocover=1">{bare} without a cover</a>'
             f'<a href="/library?nolen=1">{short} missing track lengths</a><a href="/library">all {len(albums)}</a></div>')
    bar = ('<div class="lbar"><input id="lq" type="search" placeholder="Search artist or title" size="28" autocomplete="off">'
           '<select id="lshelf"><option value="">All shelves</option><option value="-">Not shelved</option>'
           + "".join(f'<option value="{e(n)}">{e(n)} ({len(v)})</option>' for n, v in sh.items()) + "</select>"
           '<select id="lkind"><option value="">Any kind</option>' + "".join(f'<option>{e(k)}</option>' for k in kinds) + "</select>"
           '<label><input type="checkbox" id="lnocover"> no cover</label><label><input type="checkbox" id="lnolen"> missing lengths</label>'
           '<a id="lshelfview" hidden href="#">Shelf view (in order) →</a></div>')
    rows = []
    for a in albums:
        flags = (' data-nocover="1"' if not a.get("cover") else "") + (' data-nolen="1"' if no_lengths(a) else "")
        place = e(a["shelf"]) if a.get("shelf") else '<span class="measured">not shelved</span>'
        rows.append(f'<a class="lrow" href="/library/record?id={urllib.parse.quote(a["id"], safe="")}" data-s="{e((a["artist"] + " " + a["title"]).lower())}" '
                    f'data-shelf="{e(a.get("shelf") or "")}" data-kind="{e(a["kind"])}"{flags}>{_img(a.get("cover"))}<span class="grow">'
                    f'<b>{e(a["artist"])}</b> – {e(a["title"])}' + (f' <span class="muted">({e(a["year"])})</span>' if a.get("year") else "")
                    + f'<div class="muted">{e(a["kind"])} · {place}</div></span></a>')
    return (CSS + chips + bar + f'<p class="muted"><span id="lcount">{len(albums)}</span> records</p><div>{"".join(rows)}</div>' + LIST_JS)


def _move(rid, pos_was, pos, back, csrf, label):
    return (f'<form method="post" class="dyn" action="{e(_act("records", rid))}"><input type="hidden" name="csrf" value="{e(csrf)}">'
            f'<input type="hidden" name="shelf_pos" value="{e(_num(pos))}"><input type="hidden" name="shelf_pos_was" value="{e(_num(pos_was))}">'
            f'<input type="hidden" name="back" value="{e(back)}"><button title="move {e(label)}">{"↑" if label == "up" else "↓"}</button></form>')


def shelf_live(albums, name, csrf):
    """One shelf in order. Up/down (and a drag on wide screens) moves a record to halfway between its new neighbours."""
    row = shelves(albums).get(name) or []
    if not row:
        return '<p class="muted">Nothing on this shelf.</p>'
    pos, last = [], 0.0
    for a in row:                                          # an unnumbered record counts as just after the one before it
        last = a["shelf_pos"] if a.get("shelf_pos") is not None else last + 1
        pos.append(last)
    back = "/library/shelf?name=" + urllib.parse.quote(name, safe="")
    out = []
    for i, a in enumerate(row):
        up = None if i == 0 else (pos[i - 1] - 1 if i == 1 else (pos[i - 2] + pos[i - 1]) / 2)
        down = None if i == len(row) - 1 else (pos[i + 1] + 1 if i == len(row) - 2 else (pos[i + 1] + pos[i + 2]) / 2)
        out.append(f'<div class="card litem" data-id="{e(a["id"])}" data-pos="{e(_num(pos[i]))}"><span class="grip" title="drag to move">⠿</span>'
                   f'<span class="n">{i + 1}</span>{_img(a.get("cover"))}<span class="grow"><b>{e(a["artist"])}</b> – {e(a["title"])}'
                   f'<div class="muted">{e(a["kind"])}</div></span>'
                   + (_move(a["id"], a.get("shelf_pos"), up, back, csrf, "up") if up is not None else "")
                   + (_move(a["id"], a.get("shelf_pos"), down, back, csrf, "down") if down is not None else "")
                   + f'<a href="/library/record?id={urllib.parse.quote(a["id"], safe="")}">edit</a></div>')
    return f'<div class="llist" data-csrf="{e(csrf)}" data-back="{e(back)}">{"".join(out)}</div>'


def shelf_page(albums, name, csrf):
    sh = shelves(albums)
    pick = ('<select onchange="location=\'/library/shelf?name=\'+encodeURIComponent(this.value)">'
            + "".join(f'<option{" selected" if n == name else ""} value="{e(n)}">{e(n)} ({len(v)})</option>' for n, v in sh.items())
            + "</select>")
    return (CSS + f'<div class="row"><a href="/library">← Library</a>{pick}<span class="muted">left to right as on the shelf · '
            'drag ⠿ or use ↑ ↓ to move one</span></div>'
            f'<h3>{e(name)}</h3><div id="live">{shelf_live(albums, name, csrf)}</div>')


def recordings(rec, plays, takes, csrf, tz="UTC", has=None):
    """Per side: the plays the fingerprint store keeps (and set aside), and the archive's takes (master, fills,
    spares). plays / takes = None when that component didn't answer. has = the configured parts (None = both): a
    component that isn't configured has no block, and no "didn't answer"."""
    back = "/library/record?id=" + urllib.parse.quote(rec["id"], safe="")
    pr, ar = has is None or "prints" in has, has is None or "archive" in has
    if not pr:
        plays = []
    if not ar:
        takes = {"sides": [], "waiting": 0}
    lens = {k: s for k, s, full in side_times(rec.get("tracks") or []) if full and s}
    order = [k for k, _, _ in side_times(rec.get("tracks") or []) if not k.startswith(("disc", "total"))]
    by_t = {x.get("side"): x for x in (takes or {}).get("sides", [])}
    by_p = {}
    for p in plays or []:
        by_p.setdefault(p.get("side"), []).append(p)
    for k in sorted(set(by_t) | set(by_p), key=lambda s: (s is None, s or "")):
        if k not in order:
            order.append(k)
    about = ["Plays = what the fingerprint store learned from each time a side was played"] if pr else []
    about += ["recordings = the archive's audio (the master goes to the music library)"] if ar else []
    title = "Plays and recordings" if pr and ar else "Plays" if pr else "Recordings"
    out = [f'<div class="card rec"><b>{title}</b><div class="muted">{"; ".join(about)}.</div>']
    if plays is None:
        out.append('<div class="muted">The fingerprint store didn\'t answer: no plays shown.</div>')
    if takes is None:
        out.append('<div class="muted">The archive didn\'t answer: no recordings shown.</div>')
    for k in order:
        ps, ts = by_p.get(k) or [], (by_t.get(k) or {}).get("takes") or []
        if not ps and not ts:
            continue
        out.append(f'<h4>Side {e(k)}' + (f' <span class="muted">({_mmss(lens[k])})</span>' if k in lens else "") + "</h4>")
        if ts:
            from needlestack.archive.console import side_takes
            out.append(side_takes(ts, lens.get(k), csrf, back, tz))
        elif takes is not None and ar:
            out.append('<div class="muted">No recording of this side.</div>')
        if ps:
            from needlestack.prints.console import side_plays
            out.append(side_plays(ps, csrf, back, tz))
    if not any(by_p.values()) and not any((x.get("takes") for x in by_t.values())) and plays is not None and takes is not None:
        out.append('<div class="muted">Not played yet.</div>')
    if (takes or {}).get("waiting"):
        n = takes["waiting"]
        out.append(f'<div class="muted">{n} recording{"" if n == 1 else "s"} waiting to be filed under a side.</div>')
    return "".join(out) + "</div>"


def side_text(tracks, side):
    """One side's tracks as the text a side's textarea holds (updateRecord tracks): "A1. Title 3:45" a line."""
    return "\n".join(f'{t["n"]}. {t["title"]}' + (f' {_mmss(t["len"])}' if t.get("len") else "")
                     for t in tracks if re.match(r"^([A-H])", str(t.get("n") or "")) and str(t["n"])[0] == side)


def side_editors(rid, tracks, csrf, back):
    """Type a side's tracks (it replaces that side's titles and lengths), or a side that isn't there yet."""
    have = sorted({str(t["n"])[0] for t in tracks if re.match(r"^[A-H]", str(t.get("n") or ""))})
    act, out = _act("records", rid), []
    for s in have + [None]:
        text = side_text(tracks, s) if s else ""
        side = (f'<input type="hidden" name="tracks_side" value="{s}">' if s
                else '<label>Side <input name="tracks_side" size="2" maxlength="1" pattern="[A-Ha-h]" required></label>')
        label = f"Type side {s}'s tracks" if s else "Type a side that isn't here"
        out.append(f'<details><summary class="muted">{e(label)}</summary>'
                   f'<form method="post" action="{e(act)}" class="row"><input type="hidden" name="csrf" value="{e(csrf)}">'
                   f'<input type="hidden" name="back" value="{e(back)}">{side}'
                   f'<input type="hidden" name="tracks_was" value="{e(text)}">'
                   f'<textarea name="tracks_text" rows="{max(4, text.count(chr(10)) + 2)}" cols="44" required>{e(text)}</textarea>'
                   '<button>Save this side</button><span class="muted">Replaces the side\'s titles and lengths now; one '
                   'track a line, "A1." in front and "3:45" at the end optional.</span></form></details>')
    return "".join(out)


def editor(rec, albums, csrf, recs="", lookups=True):
    """One record: what it is, where it lives, which pressing; its cover; its track list; remove it. The pressing (a
    MusicBrainz / Discogs release) is asked only with lookups on: changing it re-reads the track list from there."""
    rid, sh = rec["id"], shelves(albums)
    act = _act("records", rid)
    back = "/library/record?id=" + urllib.parse.quote(rid, safe="")
    ends = {n: _num(max((a["shelf_pos"] or 0) for a in v) + 1) for n, v in sh.items()}
    hid = lambda k, v: f'<input type="hidden" name="{k}" value="{e(v)}">'
    kinds = list(KINDS) + ([rec["kind"]] if rec["kind"] not in KINDS else [])
    kind = "".join(f'<option{" selected" if k == rec["kind"] else ""}>{e(k)}</option>' for k in kinds)
    rpm = "".join(f'<option{" selected" if r == rec.get("rpm") else ""}>{r}</option>' for r in RPMS)
    near = where(rec, albums)
    top = ('<div class="row"><a href="/library">← Library</a>'
           + (f'<a href="/library/shelf?name={urllib.parse.quote(rec["shelf"], safe="")}">Shelf view →</a>' if rec.get("shelf") else "")
           + "</div><div class=\"edtop\">" + (_img(rec.get("cover"), "") if rec.get("cover") else '<span class="big"></span>')
           + f'<div><h3 style="margin:.2em 0">{e(rec["artist"])} – {e(rec["title"])}' + (f' <span class="muted">({e(rec["year"])})</span>' if rec.get("year") else "")
           + f'</h3><div class="muted">{near or "not shelved"}</div><div class="muted">{e(rid)}</div>'
           f'<div class="row"><a href="{e(_act("records", rid, "covers"))}?from=library">Change cover…</a>'
           f'<a href="/library/lengths?id={urllib.parse.quote(rid, safe="")}">Track lengths…</a></div></div></div>')
    form = (f'<form method="post" action="{e(act)}" class="card ed" style="display:block"><input type="hidden" name="csrf" value="{e(csrf)}">'
            + hid("back", back) + hid("artist_was", rec["artist"]) + hid("title_was", rec["title"]) + hid("kind_was", rec["kind"])
            + hid("rpm_was", rec.get("rpm") or "") + hid("shelf_was", rec.get("shelf") or "") + hid("shelf_pos_was", _num(rec.get("shelf_pos")))
            + hid("release_was", rec.get("release") or "")
            + f'<label>Artist</label><input name="artist" value="{e(rec["artist"])}" required>'
            f'<label>Title</label><input name="title" value="{e(rec["title"])}" required>'
            f'<div class="row"><span><label>Kind</label><select name="kind">{kind}</select></span>'
            f'<span><label>Speed</label><select name="rpm">{rpm}</select></span></div>'
            f'<label>Shelf</label><input name="shelf" list="shelves" value="{e(rec.get("shelf") or "")}" placeholder="not shelved" '
            'oninput="const o=[...this.list.options].find(x=>x.value===this.value),p=this.form.shelf_pos;'
            'if(this.value===this.form.shelf_was.value)p.value=this.form.shelf_pos_was.value;else p.value=o?o.dataset.end:(this.value?\'1\':\'\')">'
            '<datalist id="shelves">' + "".join(f'<option value="{e(n)}" data-end="{e(ends[n])}">' for n in sh) + "</datalist>"
            f'<label>Position on the shelf <span class="muted">(lower is further left; a new shelf puts it at the end)</span></label>'
            f'<input name="shelf_pos" value="{e(_num(rec.get("shelf_pos")))}" inputmode="decimal" size="8" style="min-width:6em">'
            + ('<label>Pressing <span class="muted">(a MusicBrainz or Discogs release link, or mb:… / discogs:…, or pick one under Track lengths; changing it re-reads the track list)</span></label>'
               f'<input name="release" value="{e(rec.get("release") or "")}" placeholder="https://musicbrainz.org/release/…" size="48">'
               if lookups else "")
            + '<div class="row"><button class="go">Save</button></div></form>')
    tracks = rec.get("tracks") or []
    tl = (f'<div class="card"><b>Tracks</b>{sides_line(side_times(tracks))}<table class="tl">'
          + "".join(f'<tr><td>{e(t["n"])}</td><td>{e(t["title"])}</td><td class="r">'
                    + (f'<span class="measured" title="measured from a play">{_mmss(t["len"])}*</span>' if t.get("measured") and t.get("len")
                       else _mmss(t["len"]) if t.get("len") else '<span class="muted">—</span>') + "</td></tr>" for t in tracks)
          + '</table><div class="muted">* measured from your plays · — no length yet (learned after a play)</div>'
          + side_editors(rid, tracks, csrf, back) + '</div>')
    gone = (f'<form method="post" action="{e(_act("records", rid, "delete"))}" onsubmit="return confirm(\'Remove this record from the catalog?\')">'
            f'<input type="hidden" name="csrf" value="{e(csrf)}"><button>Remove from the catalog</button></form>')
    return CSS + top + form + tl + recs + f'<div class="row">{gone}</div>'
