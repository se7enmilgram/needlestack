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
    links = ('<nav><a href="/requests">Requests</a><a href="/questions">Questions</a><a href="/candidates">Candidates</a><a href="/sessions">Sessions</a></nav>'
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


def requests_live(now, csrf, tz="UTC", sides=None, where=None):
    mode = now.get("requests_mode", "auto")
    head = (f'<div class="card"><b>Party</b> {"on" if now.get("party") else "off"} · requests <b>{e(mode)}</b>'
            + (f' · ends {datetime.fromtimestamp(now["party_ends"], ZoneInfo(tz)):%H:%M}' if now.get("party_ends") else "")
            + '<div class="row">' + "".join(_btn("/party", f"Requests {m}", csrf, "go" if m == mode else "", mode=m)
                                           for m in ("auto", "open", "closed")) + "</div></div>")
    deck = now.get("on_deck")
    if deck:
        rid = deck["id"]
        since = datetime.fromtimestamp(deck["at"], ZoneInfo(tz)).strftime("%H:%M")
        head += (f'<div class="card"><b>On deck:</b> {e(deck["artist"])} – {e(deck["title"])} '
                 f'<span class="muted">since {since}: the identifier will expect it</span>'
                 + sides_line((sides or {}).get(rid))
                 + (f'<div class="muted">📍 {(where or {})[rid]}</div>' if (where or {}).get(rid) else "")
                 + '<div class="row">' + _btn(_act("requests", rid, "drop"), "Not putting it on", csrf) + "</div></div>")
    reqs = now.get("requests") or []
    if not reqs:
        return head + '<p class="muted">No requests waiting.</p>'
    rows = []
    for r in reqs:
        age = max(0, int(time.time() - r.get("at", time.time())) // 60)
        rid = r["id"]
        rows.append(f'<div class="card"><b>{e(r["artist"])} – {e(r["title"])}</b> '
                    f'<span class="muted">{r["votes"]} vote(s) · {age} min ago</span>{sides_line((sides or {}).get(rid))}'
                    + (f'<div class="muted">📍 {(where or {})[rid]}</div>' if (where or {}).get(rid) else "")
                    + '<div class="row">'
                    + _btn(_act("requests", rid, "fill"), "I'll put it on", csrf, "go", how="turntable")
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


def sessions(page, csrf, tz="UTC"):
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
                   + _btn(_act("sessions", sid, "delete"), "Delete", csrf) + "</div></div>")
    return "".join(out)
