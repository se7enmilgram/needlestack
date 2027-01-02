"""Picking a record yourself (searchSources -> answerReview / updateRecord) and choosing track lengths
(listLengthOptions -> setLengths). Decision 61. With lookups off ([catalog] lookups = []) the search is of your own
records only: no outside sources, no pasted links (nothing could read them)."""
from __future__ import annotations

import urllib.parse

from needlestack.console.pages import _act, _btn, _img, _mmss, e

CSS = """<style>.opt{display:flex;gap:.7em;align-items:flex-start;padding:.5em 0;border-top:1px solid #2a2a2a}.opt:first-child{border-top:0}
.opt .grow{flex:1}.opt img,.opt .thumb{width:64px;height:64px;object-fit:cover;border-radius:4px;background:#222;flex:none}
.src{font-size:.8em;padding:0 .4em;border-radius:3px;background:#333;color:#ccc}.src.catalog{background:#264}.lt td{padding:.1em .6em .1em 0}
.lt .new{color:#8d8}.lt .chg{color:#db3}.lt .same{color:#777}</style>"""


def _q(**kw):
    return urllib.parse.urlencode({k: v for k, v in kw.items() if v})


def find_page(res, csrf, item=None, intake=None, lookups=True, guest=False):
    """Search results. item = a review item (picking one answers it, adding the record first); intake = an intake
    record (picking one files it as that record, now: fileIntake); neither = Add a record (addRecord). guest = the
    item's record was a guest's: picking one labels the play with it, added as a guest's record (yours aren't offered)."""
    if intake:
        return _intake_find(res, csrf, intake, lookups)
    if not lookups:
        return _own_find(res, csrf, item)
    guest = bool(guest and item)
    answer = "guest" if guest else "record"
    head = ('<div class="row"><a href="/review">← Review</a></div><h3>Find the guest\'s record</h3>'
            '<p class="muted">Picking one labels the play with it now and adds it as a guest\'s record, kept out of your '
            'collection; its recording reaches Plex at the archive keeper\'s next run (within 5 minutes). Your own records '
            'aren\'t offered: answer with yours on Review.</p>' if guest else
            '<div class="row"><a href="/review">← Review</a></div><h3>Find the record</h3>'
            '<p class="muted">Picking one answers the review item; a record you don\'t have yet is added to the catalog.</p>' if item else
            '<div class="row"><a href="/library">← Library</a></div><h3>Add a record</h3>'
            '<p class="muted">Search by artist and album (a soundtrack or compilation: artist <b>Various Artists</b>), or paste a link.</p>')
    out = [CSS, head,
           '<form method="get" action="/find" class="card row">' + (f'<input type="hidden" name="item" value="{e(item)}">' if item else "")
           + ('<input type="hidden" name="guest" value="1">' if guest else "") +
           f'<input name="artist" value="{e(res.get("artist") if res else "")}" placeholder="Artist" required>'
           f'<input name="title" value="{e(res.get("title") if res else "")}" placeholder="Album (blank: named after the artist)">'
           '<button class="go">Search</button></form>',
           (f'<form method="post" action="{e(_act("review", item, "answer"))}" class="card row">'
            f'<input type="hidden" name="csrf" value="{e(csrf)}"><input type="hidden" name="answer" value="{answer}">'
            '<input name="ref" placeholder="or paste a MusicBrainz / Discogs link" size="44" required>'
            '<input name="side" placeholder="Side" size="3"><button>'
            + ("Use this link: the guest's record (now)" if guest else "Use this link") + '</button></form>' if item else
            f'<form method="post" action="/records" class="card row"><input type="hidden" name="csrf" value="{e(csrf)}">'
            '<input name="url" placeholder="or paste a MusicBrainz / Discogs link" size="44" required><button>Add it</button></form>')]
    if res is None:
        return "".join(out)
    for n in res.get("notes") or []:
        out.append(f'<p class="muted">{e(n)}</p>')
    opts = res.get("options") or []
    if not opts:
        out.append('<p class="muted">Nothing found: try the album title as printed, or paste a link above.</p>')
    rows = []
    for o in opts:
        meta = " · ".join(x for x in (o.get("year"), o.get("type")) if x)
        link = f' <a href="{e(o["url"])}" target="_blank" rel="noopener noreferrer">open ↗</a>' if o.get("url") else ""
        mine = o.get("record_id")
        if guest and mine:
            continue                                          # yours: a guest's answer refuses it
        if guest:
            btn = _btn(_act("review", item, "answer"), "The guest's record (adds it as theirs)", csrf, "go", answer="guest", ref=o["ref"])
        elif item:
            fields = {"answer": "record", **({"record_id": mine} if mine else {"ref": o["ref"]})}
            btn = _btn(_act("review", item, "answer"), "That's the one" if mine else "That's the one (adds it)", csrf, "go", **fields)
        elif mine:
            btn = f'<a href="/library/record?id={urllib.parse.quote(mine, safe="")}">yours: open it</a>'
        else:
            btn = _btn("/records", "Add it", csrf, "go", url=o["url"]) if o.get("url") else ""
        rows.append(f'<div class="opt">{_img(o.get("thumb"), zoom=True)}<div class="grow"><b>{e(o["artist"])} – {e(o["title"])}</b> '
                    f'<span class="src {e(o["source"])}">{e("yours" if o["source"] == "catalog" else o["source"])}</span>'
                    f'<div class="muted">{e(meta)}{link}</div></div>{btn}</div>')
    if rows:
        out.append('<div class="card">' + "".join(rows) + "</div>")
    return "".join(out)


def _own_find(res, csrf, item=None):
    """Lookups off: search your own records (what searchSources finds among them), one click to answer the item."""
    back = ('<div class="row"><a href="/review">← Review</a></div>' if item else '<div class="row"><a href="/library">← Library</a></div>')
    out = [CSS, back + '<h3>Find the record</h3><p class="muted">Searches your records (outside lookups are off). '
           + ("Picking one answers the review item." if item else "A record you don't have yet comes in through Intake.") + "</p>",
           '<form method="get" action="/find" class="card row">' + (f'<input type="hidden" name="item" value="{e(item)}">' if item else "")
           + f'<input name="artist" value="{e(res.get("artist") if res else "")}" placeholder="Artist" required>'
           f'<input name="title" value="{e(res.get("title") if res else "")}" placeholder="Album (blank: named after the artist)">'
           '<button class="go">Search</button></form>']
    if res is None:
        return "".join(out)
    rows = []
    for o in res.get("options") or []:
        mine = o.get("record_id")
        if not mine:
            continue
        meta = " · ".join(x for x in (o.get("year"), o.get("type")) if x)
        btn = (_btn(_act("review", item, "answer"), "That's the one", csrf, "go", answer="record", record_id=mine) if item
               else f'<a href="/library/record?id={urllib.parse.quote(mine, safe="")}">open it</a>')
        rows.append(f'<div class="opt">{_img(o.get("thumb"), zoom=True)}<div class="grow"><b>{e(o["artist"])} – {e(o["title"])}</b>'
                    f'<div class="muted">{e(meta)}</div></div>{btn}</div>')
    out.append('<div class="card">' + "".join(rows) + "</div>" if rows else
               '<p class="muted">None of your records by that artist: try the name as it is on the sleeve.</p>')
    return "".join(out)


def find_link(item, artist="", title="", intake=None):
    return "/find?" + _q(item=item, intake=intake, artist=artist, title=title)


def _intake_find(res, csrf, intake, lookups=True):
    """Searching for an intake record's release yourself: picking one adds the record as it to your records now; a
    link pasted does the same (with lookups on: without them only your own records are found, and no link)."""
    act = _act("intake", intake, "file")
    out = [CSS, '<div class="row"><a href="/intake">← Intake</a></div><h3>Find the record</h3>'
                '<p class="muted">Picking one adds your photographed record as it to your records, now. A record '
                'you already have says so instead of adding another.</p>',
           '<form method="get" action="/find" class="card row">'
           f'<input type="hidden" name="intake" value="{e(intake)}">'
           f'<input name="artist" value="{e(res.get("artist") if res else "")}" placeholder="Artist" required>'
           f'<input name="title" value="{e(res.get("title") if res else "")}" placeholder="Album or song (blank: named after the artist)">'
           '<button class="go">Search</button></form>',
           (f'<form method="post" action="{e(act)}" class="card row"><input type="hidden" name="csrf" value="{e(csrf)}">'
            '<input name="ref" placeholder="or paste a MusicBrainz / Discogs link" size="44" required><button>Add it from this link (now)</button></form>'
            if lookups else "")]
    if res is None:
        return "".join(out)
    for n in res.get("notes") or [] if lookups else []:
        out.append(f'<p class="muted">{e(n)}</p>')
    rows = []
    for o in res.get("options") or []:
        meta = " · ".join(x for x in (o.get("year"), o.get("type")) if x)
        link = f' <a href="{e(o["url"])}" target="_blank" rel="noopener noreferrer">open ↗</a>' if o.get("url") else ""
        mine = o.get("record_id")
        btn = _btn(act, "That's the one" if mine else "That's the one (adds it)", csrf, "go", ref=mine or o["ref"])
        rows.append(f'<div class="opt">{_img(o.get("thumb"), zoom=True)}<div class="grow"><b>{e(o["artist"])} – {e(o["title"])}</b> '
                    f'<span class="src {e(o["source"])}">{e("yours" if o["source"] == "catalog" else o["source"])}</span>'
                    f'<div class="muted">{e(meta)}{link}</div></div>{btn}</div>')
    out.append('<div class="card">' + "".join(rows) + "</div>" if rows else
               '<p class="muted">Nothing found: try the title as printed, or paste a link above.</p>')
    return "".join(out)


def lengths_page(doc, csrf, lookups=True):
    rid = doc["record_id"]
    have = {t["n"]: t for t in doc["tracks"]}
    out = [CSS, f'<div class="row"><a href="/library/record?id={urllib.parse.quote(rid, safe="")}">← Back to the record</a></div>',
           f'<h3>Track lengths: {e(doc["artist"])} – {e(doc["title"])}</h3>',
           '<p class="muted"><b>Fill missing</b> sets only tracks with no length; <b>Replace</b> sets every track the option has. '
           'Green = a track that has none now, amber = differs from now.</p>']
    cur = "".join(f'<tr><td>{e(t["n"])}</td><td>{e(t["title"])}</td><td>'
                  + (f'{_mmss(t["len"])}{"*" if t["measured"] else ""}' if t["len"] else '<span class="muted">—</span>') + "</td></tr>"
                  for t in doc["tracks"])
    out.append(f'<div class="card"><b>Now</b><table class="lt">{cur}</table><div class="muted">* measured from your plays</div></div>')
    if not doc["options"]:
        out.append('<p class="muted">No lengths to choose from: ' + ("no pressing on MusicBrainz / Discogs lists them, and " if lookups else "")
                   + 'no play was just one of these songs. Lengths are also learned from the archive after a side is played.</p>')
    for o in doc["options"]:
        ls = o["lengths"]
        new = [n for n in ls if not (have.get(n) or {}).get("len")]
        diff = [n for n in ls if (have.get(n) or {}).get("len") and abs(have[n]["len"] - ls[n]) >= 1]
        rows = "".join(
            f'<tr><td>{e(t["n"])}</td><td>{e(t["title"])}</td><td class="{"new" if t["n"] in new else "chg" if t["n"] in diff else "same"}">'
            + (_mmss(ls[t["n"]]) + (f' <span class="muted">({o["counts"][t["n"]]} play{"s" if o["counts"][t["n"]] > 1 else ""})</span>'
                                    if o.get("counts", {}).get(t["n"]) else "") if t["n"] in ls else '<span class="muted">—</span>')
            + "</td></tr>" for t in doc["tracks"])
        link = f' <a href="{e(o["url"])}" target="_blank" rel="noopener noreferrer">open ↗</a>' if o.get("url") else ""
        btns = []
        if new:
            btns.append(_btn(_act("records", rid, "lengths"), f"Fill missing ({len(new)})", csrf, "go", option=o["id"], mode="fill"))
        if new or diff:
            btns.append(_btn(_act("records", rid, "lengths"), f"Replace ({len(new) + len(diff)})", csrf, "", option=o["id"], mode="replace"))
        if not btns:
            btns.append('<span class="muted">same as now</span>')
        if o["kind"] == "public" and o["id"].split(":")[0] in ("mb", "discogs") and o["id"] != doc.get("release"):
            btns.append(_btn(_act("records", rid), "This is my pressing", csrf, "", release=o["id"], release_was=doc.get("release") or "",
                             back="/library/lengths?id=" + urllib.parse.quote(rid, safe="")))
        out.append(f'<div class="card"><b>{e(o["label"])}</b>{link}'
                   + (f'<div class="muted">{e(o.get("detail"))}</div>' if o.get("detail") else "")
                   + f'<table class="lt">{rows}</table><div class="row">{"".join(btns)}</div></div>')
    return "".join(out)
