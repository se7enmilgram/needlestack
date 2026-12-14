"""HTML for the console: server-rendered, a little plain JavaScript, no build step."""
from __future__ import annotations

import html
import time
from datetime import datetime
from zoneinfo import ZoneInfo

CSS = """body{font:15px/1.45 system-ui,sans-serif;margin:0;background:#111;color:#eee}
header{display:flex;gap:1em;align-items:center;padding:.6em 1em;background:#1c1c1c;border-bottom:1px solid #333}
header b{margin-right:auto}a{color:#9cf}nav a{margin-right:.8em}main{padding:1em;max-width:52em}
.card{background:#1c1c1c;border:1px solid #333;border-radius:8px;padding:.7em .9em;margin:.6em 0}
.muted{color:#999;font-size:.9em}.msg{background:#243;border:1px solid #475;padding:.5em .8em;border-radius:6px}
.err{background:#422;border-color:#744}button{font:inherit;padding:.35em .8em;border-radius:6px;border:1px solid #555;
background:#2a2a2a;color:#eee;cursor:pointer}button.go{background:#264;border-color:#386}form{display:inline}
input{font:inherit;padding:.3em .5em;background:#222;color:#eee;border:1px solid #555;border-radius:6px}
.row{display:flex;gap:.5em;flex-wrap:wrap;align-items:center;margin-top:.4em}"""


def e(s):
    return html.escape("" if s is None else str(s), quote=True)


def page(title, body, nav=True, msg=None, err=False, refresh=None):
    js = f"""<script>setInterval(async()=>{{try{{const r=await fetch('{refresh}',{{credentials:'same-origin'}});
if(r.ok){{document.getElementById('live').innerHTML=await r.text()}}}}catch(_){{}}}},4000)</script>""" if refresh else ""
    links = ('<nav><a href="/requests">Requests</a><a href="/questions">Questions</a><a href="/candidates">Candidates</a></nav>'
             '<form method="post" action="/logout"><button>Log out</button></form>') if nav else ""
    note = f'<p class="msg{" err" if err else ""}">{e(msg)}</p>' if msg else ""
    return (f'<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta name="robots" content="noindex"><title>{e(title)}</title><style>{CSS}</style></head><body>'
            f'<header><b>{e(title)}</b>{links}</header><main>{note}{body}</main>{js}</body></html>')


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


def requests_live(now, csrf, tz="UTC"):
    mode = now.get("requests_mode", "auto")
    head = (f'<div class="card"><b>Party</b> {"on" if now.get("party") else "off"} · requests <b>{e(mode)}</b>'
            + (f' · ends {datetime.fromtimestamp(now["party_ends"], ZoneInfo(tz)):%H:%M}' if now.get("party_ends") else "")
            + '<div class="row">' + "".join(_btn("/party", f"Requests {m}", csrf, "go" if m == mode else "", mode=m)
                                           for m in ("auto", "open", "closed")) + "</div></div>")
    reqs = now.get("requests") or []
    if not reqs:
        return head + '<p class="muted">No requests waiting.</p>'
    rows = []
    for r in reqs:
        age = max(0, int(time.time() - r.get("at", time.time())) // 60)
        rid = r["id"]
        rows.append(f'<div class="card"><b>{e(r["artist"])} – {e(r["title"])}</b> '
                    f'<span class="muted">{r["votes"]} vote(s) · {age} min ago</span><div class="row">'
                    + _btn(_act("requests", rid, "fill"), "I'll put it on", csrf, "go", how="turntable")
                    + _btn(_act("requests", rid, "fill"), "Play from archive", csrf, how="archive")
                    + _btn(_act("requests", rid, "drop"), "Decline", csrf) + "</div></div>")
    return head + "".join(rows)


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
        out.append(f'<div class="card"><b>{e(q["prompt"])}</b><form method="post" action="{e(_act('questions', qid, 'answer'))}" class="row">'
                   f'<input type="hidden" name="csrf" value="{e(csrf)}"><input type="hidden" name="answer" value="record">'
                   '<input name="artist" placeholder="Artist" required><input name="title" placeholder="Album" required>'
                   '<input name="side" placeholder="Side" size="3"><button class="go">That\'s it</button></form><div class="row">'
                   + _btn(_act("questions", qid, "answer"), "A guest's record", csrf, answer="guest")
                   + _btn(_act("questions", qid, "answer"), "Skip", csrf, answer="skip") + "</div></div>")
    return "".join(out)


def candidates(cs, csrf):
    if not cs:
        return '<p class="muted">No candidates.</p>'
    return "".join(
        f'<div class="card"><b>{e(c["artist"])} – {e(c["title"])}</b><div class="muted">'
        + (f'first heard {e(c["first_heard"][:10])} · ' if c.get("first_heard") else "")
        + f'{e("; ".join(c.get("evidence", [])))}</div>'
        f'<div class="row">' + _btn(_act("candidates", c["id"], "confirm"), "Mine – add it", csrf, "go")
        + _btn(_act("candidates", c["id"], "reject"), "Not mine", csrf) + "</div></div>" for c in cs)
