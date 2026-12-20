"""The console's HTTP server. Every state-changing route is declared in ACTIONS against exactly one API operation;
reads are declared in VIEWS. Run: python -m needlestack.console.server [--listen 0.0.0.0:8090]"""
from __future__ import annotations

import argparse
import os
import re
import sys
import urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import needlestack.contracts as vc

from . import pages
from .client import Api
from .guard import Backoff, Guard, Sessions, passphrase_ok

COOKIE = "ns_console"
BODY_MAX = 4096


def _record(f):
    if f.get("record_id"):                                   # a button naming a catalog record (and side)
        rec = {"record_id": f["record_id"].strip()}
        side = f.get("side", "").strip().upper()
        return {"answer": "record", "record": {**rec, **({"side": side} if side else {})}}
    rec = {"artist": f.get("artist", "").strip(), "title": f.get("title", "").strip()}
    side = f.get("side", "").strip().upper()
    if side:
        rec["side"] = side
    return {"answer": "record", "record": rec}


# route pattern -> (operationId, path params from the match, body from the form, page to return to)
ACTIONS = {
    r"/party": ("setParty", lambda m, f: {}, lambda f: {"mode": f.get("mode", "")}, "/requests"),
    r"/requests/(?P<id>[^/]+)/fill": ("fillRequest", lambda m, f: {"id": m["id"]}, lambda f: {"how": f.get("how", "")}, "/requests"),
    r"/requests/(?P<id>[^/]+)/drop": ("dropRequest", lambda m, f: {"id": m["id"]}, lambda f: None, "/requests"),
    r"/questions/(?P<id>[^/]+)/answer": ("answerQuestion", lambda m, f: {"id": m["id"]},
                                         lambda f: _record(f) if f.get("answer") == "record" else {"answer": f.get("answer", "")}, "/questions"),
    r"/candidates/(?P<id>[^/]+)/confirm": ("confirmCandidate", lambda m, f: {"id": m["id"]}, lambda f: None, "/candidates"),
    r"/candidates/(?P<id>[^/]+)/reject": ("rejectCandidate", lambda m, f: {"id": m["id"]}, lambda f: None, "/candidates"),
    r"/sessions": ("startSession", lambda m, f: {}, lambda f: {"title": f["title"].strip()} if f.get("title", "").strip() else {}, "/sessions"),
    r"/sessions/current/stop": ("stopSession", lambda m, f: {}, lambda f: None, "/sessions"),
    r"/sessions/(?P<id>[0-9]{8}-[0-9]{6})/delete": ("deleteSession", lambda m, f: {"id": m["id"]}, lambda f: None, "/sessions"),
}
VIEWS = {"/requests": "getNow", "/requests.live": "getNow", "/questions": "listQuestions", "/candidates": "listCandidates",
         "/sessions": "listSessions", "/sessions.live": "listSessions"}
DOWNLOADS = {r"/sessions/(?P<id>[0-9]{8}-[0-9]{6})/audio": "getSessionAudio", r"/sessions/(?P<id>[0-9]{8}-[0-9]{6})/cue": "getSessionCue"}
DONE = {"setParty": "Requests are now {mode}.", "fillRequest": "On deck: the identifier will expect it.", "fillRequest:archive": "Playing it from the archive.", "dropRequest": "Request declined.",
        "answerQuestion": "Answered.", "confirmCandidate": "Added to the catalog.", "rejectCandidate": "Marked not yours.",
        "startSession": "Recording. Stop it here (or: needlestack session stop) when you're done.",
        "stopSession": "Stopped. Chapters are being built; the download appears below in a moment.",
        "deleteSession": "Session deleted."}


class Console:
    def __init__(self, cfg, api, passphrase):
        c = cfg["console"]
        self.cfg, self.api, self.passphrase = cfg, api, passphrase
        self.title, self.tz = c["title"], cfg["site"]["timezone"]
        self.guard = Guard(c["allow"], c["trusted_proxies"])
        self.sessions = Sessions(c["session_hours"])
        self.backoff = Backoff()
        self._sides = {}                                    # record id -> (fetched at, side_times or None)
        self._catalog = (None, None)                        # (fetched at, albums or None): for where requests are shelved

    def sides_for(self, now, clock=None):
        """Side times of each requested record, from the catalog (getRecord), cached: lengths rarely change and the
        requests view refreshes every few seconds. A record the catalog can't give stays blank."""
        import time
        t = (clock or time.time)()
        out = {}
        for r in (now.get("requests") or []) + ([now["on_deck"]] if now.get("on_deck") else []):
            rid = r.get("record_id") or (r["id"] if re.match(r"^[a-z][a-z0-9]*:.+$", r["id"]) else None)
            if not rid:
                continue                                    # a request for something not in the catalog
            hit = self._sides.get(rid)
            if hit is None or t - hit[0] > (600 if hit[1] is not None else 60):
                try:
                    code, rec = self.api("getRecord", id=rid)
                    hit = (t, pages.side_times(rec["tracks"]) if code == 200 else None)
                except Exception:
                    hit = (t, None)
                self._sides[rid] = hit
            if hit[1]:
                out[r["id"]] = hit[1]
        return out


    def where_for(self, now, clock=None):
        """Where each requested record is shelved ("Shelf · between X and Y"), from the catalog (getCatalog: one call
        for every record and its neighbours), cached 10 min (1 min after a failure). Unshelved records stay blank."""
        import time
        t = (clock or time.time)()
        reqs = (now.get("requests") or []) + ([now["on_deck"]] if now.get("on_deck") else [])
        if not reqs:
            return {}
        at, albums = self._catalog
        if at is None or t - at > (600 if albums is not None else 60):
            try:
                code, cat = self.api("getCatalog")
                albums = cat["albums"] if code == 200 else None
            except Exception:
                albums = None
            self._catalog = (t, albums)
        if not albums:
            return {}
        by_id = {a["id"]: a for a in albums}
        out = {}
        for r in reqs:
            rid = r.get("record_id") or r["id"]
            w = pages.where(by_id.get(rid), albums)
            if w:
                out[r["id"]] = w
        return out


def make_handler(con):
    class H(BaseHTTPRequestHandler):
        server_version = "needlestack-console"

        def log_message(self, fmt, *a):
            pass

        # ---------- plumbing ----------
        def _send(self, code, body="", ctype="text/html; charset=utf-8", headers=()):
            data = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "same-origin")   # no-referrer makes browsers send Origin: null on form POSTs
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                             "connect-src 'self'; form-action 'self'; frame-ancestors 'none'")
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _go(self, where, cookie=None):
            hs = [("Location", where)] + ([("Set-Cookie", cookie)] if cookie else [])
            self._send(303, "", headers=hs)

        def _allowed(self):
            self.ip = con.guard.client(self.client_address[0], dict(self.headers.items()))
            if self.ip is None:
                self._send(404, "Not found")              # say nothing about being a console
                return False
            return True

        def _session(self):
            c = SimpleCookie(self.headers.get("Cookie") or "")
            self.sid = c[COOKIE].value if COOKIE in c else None
            return con.sessions.get(self.sid)

        def _form(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > BODY_MAX:
                return None
            return {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(n).decode(errors="replace")).items()}

        def _same_origin(self):
            """The browser says the request came from this site. Sec-Fetch-Site (set by the browser, not by page
            script) wins when present; else Origin must match Host. Origin "null" (privacy modes, some referrer
            policies) is not same-origin unless Sec-Fetch-Site says so. No header at all = a non-browser client."""
            site = self.headers.get("Sec-Fetch-Site")
            if site is not None:
                return site in ("same-origin", "none")
            o = self.headers.get("Origin")
            return o is None or urllib.parse.urlsplit(o).netloc == (self.headers.get("Host") or "")

        def _msg(self):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            return (q.get("msg") or [None])[0], (q.get("err") or ["0"])[0] == "1"

        # ---------- GET ----------
        def do_GET(self):
            if not self._allowed():
                return
            path = urllib.parse.urlsplit(self.path).path
            if path == "/health":
                return self._send(200, '{"ok": true}', "application/json")
            if path == "/login":
                return self._send(200, pages.login(con.title))
            s = self._session()
            if not s:
                return self._go("/login")
            if path == "/":
                return self._go("/requests")
            for pat, op_id in DOWNLOADS.items():
                m = re.fullmatch(pat, path)
                if m:
                    return self._download(op_id, m["id"])
            if path not in VIEWS:
                return self._send(404, pages.page(con.title, "<p>Not here.</p>"))
            msg, err = self._msg()
            try:
                code, out = con.api(VIEWS[path])
            except Exception as ex:                    # a component down: say so, keep the console up
                return self._send(200, pages.page(con.title, f'<p class="msg err">{pages.e(ex)}</p>'))
            if code != 200:
                body = f'<p class="msg err">{pages.e(VIEWS[path])}: {code} {pages.e((out or {}).get("error"))}</p>'
                return self._send(200, pages.page(con.title, body))
            if path == "/requests.live":
                return self._send(200, pages.requests_live(out, s["csrf"], con.tz, con.sides_for(out), con.where_for(out)))
            if path == "/requests":
                inner = f'<div id="live">{pages.requests_live(out, s["csrf"], con.tz, con.sides_for(out), con.where_for(out))}</div>'
                return self._send(200, pages.page(con.title, inner, msg=msg, err=err, refresh="/requests.live"))
            if path == "/questions":
                return self._send(200, pages.page(con.title, pages.questions(out["questions"], s["csrf"]), msg=msg, err=err))
            if path == "/sessions.live":
                return self._send(200, pages.sessions_live(out, s["csrf"], con.tz))
            if path == "/sessions":
                return self._send(200, pages.page(con.title, pages.sessions(out, s["csrf"], con.tz), msg=msg, err=err,
                                                  refresh="/sessions.live" if out.get("recording") else None))
            return self._send(200, pages.page(con.title, pages.candidates(out["candidates"], s["csrf"]), msg=msg, err=err))

        def _download(self, op_id, sid):
            """Stream a session file through from the sessions component (never buffered: an MP3 can be ~1 GB)."""
            import shutil
            try:
                r = con.api.open(op_id, id=sid)
            except Exception as ex:
                return self._send(502, pages.page(con.title, f'<p class="msg err">{pages.e(ex)}</p>'))
            with r:
                if r.status != 200:
                    return self._send(r.status, pages.page(con.title, f'<p class="msg err">{r.status}: {pages.e(r.read(500))}</p>'))
                self.send_response(200)
                for k in ("Content-Type", "Content-Length", "Content-Disposition"):
                    if r.headers.get(k):
                        self.send_header(k, r.headers[k])
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                try:
                    shutil.copyfileobj(r, self.wfile, 1 << 20)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        # ---------- POST ----------
        def do_POST(self):
            if not self._allowed():
                return
            path = urllib.parse.urlsplit(self.path).path
            if not self._same_origin():
                return self._send(403, "Cross-origin request refused")
            f = self._form()
            if f is None:
                return self._send(413, "Too large")
            if path == "/login":
                if con.backoff.blocked(self.ip):
                    return self._send(429, pages.login(con.title, "Too many tries; wait a minute."))
                if not passphrase_ok(f.get("passphrase"), con.passphrase):
                    con.backoff.fail(self.ip)
                    return self._send(401, pages.login(con.title, "That's not it."))
                con.backoff.ok(self.ip)
                sid = con.sessions.create()
                cookie = f"{COOKIE}={sid}; HttpOnly; SameSite=Strict; Path=/; Max-Age={con.sessions.ttl}"
                return self._go("/requests", cookie)
            s = self._session()
            if path == "/logout":
                con.sessions.drop(self.sid)
                return self._go("/login", f"{COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0")
            if not s:
                return self._go("/login")
            if not con.sessions.csrf_ok(s, f.get("csrf")):
                return self._send(403, "Stale form: reload the page.")
            for pat, (op_id, params, body, back) in ACTIONS.items():
                m = re.fullmatch(pat, path)
                if not m:
                    continue
                try:
                    payload = body(f)
                    raw = {k: urllib.parse.unquote(v) for k, v in m.groupdict().items()}   # the client re-encodes
                    code, out = con.api(op_id, payload, **params(raw, f))
                except vc.ContractError as ex:
                    return self._go(back + "?err=1&msg=" + urllib.parse.quote(f"Not valid: {ex.errors[0]}"))
                except Exception as ex:
                    return self._go(back + "?err=1&msg=" + urllib.parse.quote(str(ex)))
                if 200 <= code < 300 and op_id == "answerQuestion":
                    r = (out or {}).get("record")
                    note = (f"Confirmed: {r['artist']} - {r['title']}." if r and payload.get("record", {}).get("record_id")
                            else f"Filed as {r['artist']} - {r['title']}." if r
                            else {"undo": "Undone: removed from the catalog.", "guest": "Marked as a guest's record.",
                                  "skip": "Skipped."}.get((out or {}).get("answer"), "Answered."))
                elif 200 <= code < 300:
                    key = f"{op_id}:archive" if op_id == "fillRequest" and (payload or {}).get("how") == "archive" else op_id
                    note = DONE[key].format(**(payload or {}))
                elif code == 409 and op_id == "fillRequest":
                    note = "No archived recording of that one yet: put the record on, or decline."
                else:
                    note = f"{code}: {(out or {}).get('error', 'failed')}"
                flag = "?" if 200 <= code < 300 else "?err=1&"
                return self._go(back + flag + "msg=" + urllib.parse.quote(note))
            return self._send(404, "Not found")
    return H


def serve(con, listen):
    host, port = listen.rsplit(":", 1)
    return ThreadingHTTPServer((host or "0.0.0.0", int(port)), make_handler(con))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Needlestack console (private admin UI)")
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8090"))
    a = ap.parse_args(argv)
    cfg = vc.load_config(a.config)
    token = os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or ""
    phrase = os.environ.get("NEEDLESTACK_CONSOLE_PASSPHRASE") or token
    if not phrase:
        print("console: needs NEEDLESTACK_CONSOLE_PASSPHRASE or NEEDLESTACK_ADMIN_TOKEN", file=sys.stderr)
        return 2
    con = Console(cfg, Api(cfg["urls"], token), phrase)
    srv = serve(con, a.listen)
    print(f"console on {a.listen}, answering {', '.join(cfg['console']['allow'])}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
