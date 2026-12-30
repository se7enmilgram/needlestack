"""Lookups on Review and Intake cards (decision 73): what a record was looked up by, then the records found, best first,
one click each. A lookup that came from a photo files that intake record (fileIntake with the pick); otherwise picking
answers the review item (answerReview with the pick). Photos for a Review item are taken right on its card: the intake
component reads them, and what it read is shown (and can be put right) here."""
from __future__ import annotations

from .pages import _act, _btn, _img, _mmss, e

CSS = """<style>.lk{margin:.5em 0;padding:.45em .7em;border-left:3px solid #386;background:#1b201c;border-radius:4px}
.lk.busy{border-left-color:#a83}.lk.bad{border-left-color:#a33}.lk .by{color:#999;font-size:.9em}
.lk .opt{display:flex;gap:.6em;align-items:flex-start;padding:.4em 0;border-top:1px solid #2a2a2a}.lk .opt:first-of-type{border-top:0}
.lk .opt .grow{flex:1;min-width:0;overflow-wrap:anywhere}.lk .opt img,.lk .opt .thumb{width:56px;height:56px;object-fit:cover;border-radius:4px;background:#222;flex:none}
.lk .opt.best{background:#20301f;border-radius:4px}.lk .src{font-size:.8em;padding:0 .4em;border-radius:3px;background:#333;color:#ccc}
.lk ul.reasons{margin:.15em 0 0 1.1em;padding:0;color:#aaa;font-size:.9em}
.lkph{display:flex;gap:.7em;align-items:flex-start;flex-wrap:wrap;margin:.4em 0}.lkph .crop{display:flex;flex-direction:column;gap:.2em;align-items:center}
.lkph .crop img{width:104px;height:104px;object-fit:cover;border-radius:6px;background:#000}.lkph form.read{flex:1;min-width:15em}
.lkph form.read .f{display:grid;grid-template-columns:repeat(auto-fill,minmax(9em,1fr));gap:.25em .5em}
.lkph form.read label{display:flex;flex-direction:column;color:#aaa;font-size:.85em}
.lkcam{cursor:pointer}.lkcam .button{display:inline-block;padding:.3em .8em;border-radius:6px;border:1px solid #555;background:#2a2a2a}</style>"""

# the Review page: a photo from a card goes to the intake component tagged with that item; then the page polls its live
# part while anything on it is busy (a photo being read, a lookup running) and nothing is being typed into
JS = """<script>(()=>{
document.addEventListener('change',async ev=>{const i=ev.target;if(!i.matches||!i.matches('input.lkshot'))return;
const f=i.files[0];i.value='';if(!f)return;const st=i.closest('.card').querySelector('.lkst');if(st)st.textContent='Sending the photo…';
try{const r=await fetch('/intake/photos?csrf='+encodeURIComponent(i.dataset.csrf)+'&review='+encodeURIComponent(i.dataset.review),
{method:'POST',credentials:'same-origin',headers:{'Content-Type':f.type||'image/jpeg'},body:f});const j=await r.json().catch(()=>({}));
if(!r.ok){nsToast(j.error||('upload: '+r.status),true);if(st)st.textContent='';return}
if(st){st.textContent='Reading the photo…';st.setAttribute('data-busy','')}poll(true)}catch(_){nsToast('upload failed: check the connection',true)}});
document.addEventListener('input',ev=>{const f=ev.target.form;if(f&&f.closest('#live'))f.dataset.dirty='1'});
let t=null;function poll(now){clearTimeout(t);t=setTimeout(async()=>{const live=document.getElementById('live');
if(!live.querySelector('[data-busy]'))return;
if(!live.querySelector('form[data-dirty]')){try{const r=await fetch('/review.live',{credentials:'same-origin'});if(r.ok)live.innerHTML=await r.text()}catch(_){}}
poll()},now?1500:3000)}poll()})()</script>"""


def _evidence(ev):
    """What a lookup went by, in a line."""
    out = []
    if ev.get("songs"):
        n = len(ev["songs"])
        out.append(f"{n} song{'s' if n != 1 else ''} heard")
    if ev.get("flip"):
        out.append(f"{len(ev['flip'])} from the other side")
    if ev.get("secs"):
        out.append(f"a {_mmss(ev['secs'])} side")
    printed = [ev[k] for k in ("artist", "title") if ev.get(k)]
    if printed:
        out.append("printed: " + " – ".join(printed))
    if ev.get("catno"):
        out.append(f"catalog number {ev['catno']}")
    if ev.get("printed_songs"):
        out.append("labels: " + " / ".join(ev["printed_songs"]))
    if ev.get("kind"):
        out.append(ev["kind"])
    return " · ".join(out)


def _pick(o, csrf, lk, item, label):
    """The one click that says it was this: files the photo's intake record, or answers the review item."""
    side = {"side": o["side"]} if o.get("side") else {}
    which = {"record_id": o["record_id"]} if o.get("record_id") else {"ref": o["ref"]}
    if lk.get("intake"):
        return _btn(_act("intake", lk["intake"], "file"), label, csrf, "go", ref=o.get("record_id") or o["ref"],
                    **({"played_side": o["side"]} if o.get("side") and item else {}), **({"from": "review"} if item else {}))
    return _btn(_act("review", item, "answer"), label, csrf, "go", answer="record", **which, **side)


def options(lk, csrf, item=None, printed_ok=False):
    """A lookup's block on a card. item = the review item (None: an Intake card)."""
    ev = lk.get("evidence") or {}
    by = _evidence(ev)
    if lk["status"] == "running":
        return (f'<div class="lk busy" data-busy><b>Looking it up…</b> <span class="by">{e(by)}</span>'
                '<div class="muted">MusicBrainz allows one request a second: this takes a few seconds to a minute.</div></div>')
    if lk["status"] == "failed":
        again = _btn("/lookups", "Look it up again", csrf, item=item) if item else ""
        return f'<div class="lk bad"><b>The lookup failed</b> <span class="muted">{e(lk.get("error"))}</span><div class="row">{again}</div></div>'
    rows = []
    for o in lk["options"]:
        meta = " · ".join(x for x in (o.get("year"), o.get("kind")) if x)
        link = f' <a href="{e(o["url"])}" target="_blank" rel="noopener noreferrer">open ↗</a>' if o.get("url") else ""
        pct = round(o["score"] * 100)
        mine = o.get("record_id")
        label = "That's the one" if mine else "That's the one: add it now" if lk.get("intake") and not item else "That's the one (adds it)"
        rows.append(f'<div class="opt{" best" if o["ref"] == lk.get("best") else ""}">{_img(o.get("thumb"), zoom=True)}<div class="grow">'
                    f'<b>{e(o["artist"])} – {e(o["title"])}</b>'
                    + (f' <span class="muted">side {e(o["side"])}</span>' if o.get("side") else "")
                    + f' <span class="score{"" if pct >= 50 else " lo"}">{pct}%</span> <span class="src">{e(o["source"])}</span>'
                    + (' <span class="muted">· yours</span>' if mine else "")
                    + f'<div class="muted">{e(meta)}{link}</div>'
                    + '<ul class="reasons">' + "".join(f"<li>{e(r)}</li>" for r in o["reasons"]) + "</ul></div>"
                    + _pick(o, csrf, lk, item, label) + "</div>")
    head = (f'<b>Found {len(rows)}</b>' if rows else "<b>Nothing found</b>") + f' <span class="by">by {e(by)}</span>'
    notes = "".join(f'<div class="muted">{e(n)}</div>' for n in lk.get("notes") or [])
    tail = []
    if lk.get("intake"):
        if printed_ok:
            tail.append(_btn(_act("intake", lk["intake"], "file"), "None of these: add it now, as printed", csrf, "",
                             ref="printed", **({"from": "review"} if item else {})))
        tail.append(f'<form method="post" action="{e(_act("intake", lk["intake"], "file"))}" class="row">'
                    f'<input type="hidden" name="csrf" value="{e(csrf)}">' + ('<input type="hidden" name="from" value="review">' if item else "")
                    + '<input name="ref" placeholder="or paste a MusicBrainz / Discogs link" size="36" required><button>Add it from this link (now)</button></form>')
        if not item:
            from .find import find_link
            tail.append(f'<a href="{e(find_link(None, ev.get("artist") or "", ev.get("title") or "", intake=lk["intake"]))}">'
                        'None of these: search MusicBrainz / Discogs yourself…</a>')
    elif item:
        tail.append(_btn("/lookups", "Look it up again", csrf, item=item))
    return (f'<div class="lk">{head}{notes}{"".join(rows)}'
            + (f'<div class="row">{"".join(tail)}</div>' if tail else "") + "</div>")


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


def look_button(item, csrf):
    return _btn("/lookups", "🔎 Look it up", csrf, item=item)
