"""The sessions component's console part (decision 111): the Sessions page (start and stop a private listening
session, download it, share it). Reads listSessions; every change is one sessions operation."""
from __future__ import annotations

from needlestack.console.pages import _act, _btn, _hms, _when, e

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


# ---------- the part ----------

NAV = [("Sessions", "/sessions", None)]


def sessions_view(h, m):
    page_ = h.read("listSessions")
    if page_ is None:
        return
    csrf, tz = h.s["csrf"], h.con.tz
    if h.path == "/sessions.live":
        return h.send(200, sessions_live(page_, csrf, tz))
    msg, err = h.msg()
    return h.send(200, h.page(sessions(page_, csrf, tz, h.con.cfg["console"]["share_base"]), msg=msg, err=err,
                              refresh="/sessions.live" if page_.get("recording") else None))


GET = {r"/sessions(\.live)?": sessions_view}
VIEWS = {"/sessions": "listSessions"}
ACTIONS = {
    r"/sessions": ("startSession", lambda m, f: {}, lambda f: {"title": f["title"].strip()} if f.get("title", "").strip() else {}, "/sessions"),
    r"/sessions/current/stop": ("stopSession", lambda m, f: {}, lambda f: None, "/sessions"),
    r"/sessions/(?P<id>[0-9]{8}-[0-9]{6})/share": ("shareSession", lambda m, f: {"id": m["id"]}, lambda f: None, "/sessions"),
    r"/sessions/(?P<id>[0-9]{8}-[0-9]{6})/share/delete": ("unshareSession", lambda m, f: {"id": m["id"]}, lambda f: None, "/sessions"),
    r"/sessions/(?P<id>[0-9]{8}-[0-9]{6})/delete": ("deleteSession", lambda m, f: {"id": m["id"]}, lambda f: None, "/sessions"),
}
DOWNLOADS = {r"/sessions/(?P<id>[0-9]{8}-[0-9]{6})/audio": "getSessionAudio", r"/sessions/(?P<id>[0-9]{8}-[0-9]{6})/cue": "getSessionCue"}
DONE = {"startSession": "Recording. Stop it here (or: needlestack session stop) when you're done.",
        "stopSession": "Stopped. Chapters are being built; the download appears below in a moment.",
        "deleteSession": "Session deleted.",
        "shareSession": "Share link ready: anyone with it can listen and download until you stop sharing.",
        "unshareSession": "Stopped sharing: that link no longer works."}
