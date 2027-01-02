"""The console's HTTP server: the shell (decision 111). It owns the login, the allow list, CSRF, the layout and nav,
and the Components page; every other page is a part's (console.parts: each component with console UI keeps it in its
own package), loaded only for the components this install has (component.configured). A part's state-changing routes
are declared in its ACTIONS against exactly one API operation each, and run here. docs/console.md.
Run: python -m needlestack.console.server [--listen 0.0.0.0:8090]"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
import urllib.parse
from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer
from pathlib import Path

import needlestack.contracts as vc
from needlestack import httpio

from . import components, pages, parts as P
from .client import Api
from .guard import Backoff, Guard, Sessions, passphrase_ok

COOKIE = "ns_console"
CSRF_HEADER = "X-CSRF-Token"      # an upload's CSRF token (its body is the photo, so no form field): never the URL
BODY_MAX = 4096
# a component's action (runComponentAction at that component's URL; the console's own card answers in-process)
COMPONENT_ACTION = (r"/components/(?P<name>[a-z][a-z0-9-]{0,39})/(?P<action>[a-z][a-z0-9-]{0,39})", "runComponentAction")


class Console:
    """The shell's state: who may log in, the loaded parts (and what they keep here: attach), and the catalog reads
    several parts share (albums, tracks), cached."""

    def __init__(self, cfg, api, passphrase):
        c = cfg["console"]
        self.cfg, self.api, self.passphrase = cfg, api, passphrase
        self.title, self.tz = c["title"], cfg["site"]["timezone"]
        self.guard = Guard(c["allow"], c["trusted_proxies"])
        self.sessions = Sessions(c["session_hours"],               # kept beside the planner: logins survive restarts
                                 path=Path(c["plan_file"]).with_name("sessions.json") if c["plan_file"] else None)
        self.backoff = Backoff()
        self.board = components.Board(cfg)
        self.parts = P.load(self.board.targets)             # only the components this install has
        self._tracks = {}                                   # record id -> (fetched at, tracks or None, gone from the catalog)
        self._catalog = (None, None)                        # (fetched at, albums or None)
        for p in self.parts.values():
            if hasattr(p, "attach"):
                p.attach(self)
        self.routes = {k: [(re.compile(pat), fn) for p in self.parts.values() for pat, fn in getattr(p, k, {}).items()]
                       for k in ("GET", "POST", "UPLOAD", "DOWNLOADS")}
        self.actions = [(re.compile(pat), p, a) for p in self.parts.values() for pat, a in getattr(p, "ACTIONS", {}).items()]

    def bad_host(self, peer, headers):
        """The name a browser used, when the console doesn't answer to it (DNS rebinding: a page elsewhere points its
        own name at this address and then reads what answers, session cookie and CSRF token included), else None.
        The Host header always counts; behind a trusted proxy, X-Forwarded-Host (the name the browser asked the
        proxy for) too. Answered: httpio.host_ok's names ([http] allowed_hosts, the hosts [urls] and
        [console] components name, addresses, single-label and local names)."""
        names = [v for k, v in headers.items() if k.lower() == "host"]
        if self.guard.trusted(peer):
            names += [v.split(",")[0] for k, v in headers.items() if k.lower() == "x-forwarded-host"]
        for n in names:
            if not httpio.host_ok(n):
                return n.strip()
        return None

    def part(self, name):
        """A loaded part (its module), or None when that component isn't configured."""
        return self.parts.get(name)

    def has(self, name):
        return name in self.parts

    def nav(self):
        """[(label, href, badge)]: each loaded part's entries (its nav(con), else its NAV), in order, then Components."""
        out = []
        for p in self.parts.values():
            for label, href, badge in (p.nav(self) if hasattr(p, "nav") else getattr(p, "NAV", [])):
                out.append((label, href, badge(self) if badge else None))
        return out + [("Components", "/components", None)]

    def home(self):
        return next((href for _, href, _ in self.nav()), "/components")

    def acted(self, op_id, raw, payload, f, note):
        """An action went through: every loaded part hears of it (the catalog part drops its caches and hides the
        Review card it was about)."""
        for p in self.parts.values():
            if hasattr(p, "acted"):
                p.acted(self, op_id, raw, payload, f, note)

    # ---------- catalog reads shared by the parts ----------
    def tracks(self, rid, clock=None):
        """(tracks or None, gone) for a record, from the catalog (getRecord), cached: lengths rarely change and the
        requests view refreshes every few seconds. gone = the catalog says there's no such record (404)."""
        if not self.has("catalog"):
            return None, False
        t = (clock or time.time)()
        hit = self._tracks.get(rid)
        if hit is None or t - hit[0] > (600 if hit[1] is not None else 60):
            try:
                code, rec = self.api("getRecord", id=rid)
                hit = (t, rec["tracks"] if code == 200 else None, code == 404)
            except Exception:
                hit = (t, None, False)
            self._tracks[rid] = hit
        return hit[1], hit[2]

    def albums(self, clock=None):
        """The catalog's records (getCatalog), cached 10 min (1 min after a failure); None if it can't be read (or
        isn't configured)."""
        if not self.has("catalog"):
            return None
        t = (clock or time.time)()
        at, albums = self._catalog
        if at is None or t - at > (600 if albums is not None else 60):
            try:
                code, cat = self.api("getCatalog")
                albums = cat["albums"] if code == 200 else None
            except Exception:
                albums = None
            self._catalog = (t, albums)
        return albums

    def forget_catalog(self):
        """Shelves, covers and track lists changed: read them again next time."""
        self._catalog, self._tracks = (None, None), {}


def make_handler(con):
    class H(httpio.Handler):
        """The request, as a part sees it: con, s (the session), path, arg(k), msg(), read(op), send, page, go."""
        protocol_version = "HTTP/1.0"
        server_version = "needlestack-console"
        cross_site_check = False           # its own: a session, CSRF and _same_origin on every POST
        host_check = False                 # its own (_host_ok, after the allow list): an HTML 403 that says what to do

        def log_message(self, fmt, *a):
            pass

        # ---------- plumbing (parts use send / page / go / read / arg / msg) ----------
        def send(self, code, body="", ctype="text/html; charset=utf-8", headers=()):
            data = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "same-origin")   # no-referrer makes browsers send Origin: null on form POSTs
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                             "img-src 'self' https: data:; media-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'")
            for k, v in headers:
                self.send_header(k, v)
            renew = getattr(self, "renew_cookie", None)
            if renew and not any(k == "Set-Cookie" for k, _ in headers):
                self.send_header("Set-Cookie", renew)             # a renewed session: its cookie lasts as long again
            self.end_headers()
            self.wfile.write(data)

        def page(self, body, **k):
            return pages.page(con.title, body, nav=con.nav(), **k)

        def go(self, where, cookie=None):
            hs = [("Location", where)] + ([("Set-Cookie", cookie)] if cookie else [])
            self.send(303, "", headers=hs)

        def arg(self, k):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path_qs).query)
            return (q.get(k) or [""])[0]

        def read(self, op_id):
            """A page's read: its body, or None when it failed (the page saying so is sent already: a component
            down keeps the console up)."""
            try:
                code, out = con.api(op_id)
            except Exception as ex:
                self.send(200, self.page(f'<p class="msg err">{pages.e(ex)}</p>'))
                return None
            if code != 200:
                self.send(200, self.page(f'<p class="msg err">{pages.e(op_id)}: {code} {pages.e((out or {}).get("error"))}</p>'))
                return None
            return out

        def _allowed(self):
            self.ip = con.guard.client(self.client_address[0], dict(self.headers.items()))
            if self.ip is None:
                self.send(404, "Not found")              # say nothing about being a console
                return False
            bad = con.bad_host(self.client_address[0], dict(self.headers.items()))
            if bad:
                self.send(403, pages.wrong_host(con.title, bad))
                return False
            return True

        def cookie(self, value, max_age):
            """The session cookie; Secure when the browser came over HTTPS (through a trusted proxy)."""
            https = con.guard.https(self.client_address[0], dict(self.headers.items()))
            return f"{COOKIE}={value}; HttpOnly; SameSite=Strict; Path=/; Max-Age={max_age}" + ("; Secure" if https else "")

        def session(self):
            c = SimpleCookie(self.headers.get("Cookie") or "")
            self.sid = c[COOKIE].value if COOKIE in c else None
            s = con.sessions.get(self.sid)
            self.renew_cookie = None
            if s and s.pop("renew", False):
                self.renew_cookie = self.cookie(self.sid, con.sessions.ttl)
            return s

        def _form(self):
            raw, bad = httpio.read_body(self, BODY_MAX)
            if bad:
                return None
            return {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode(errors="replace"), keep_blank_values=True).items()}

        def _same_origin(self):
            """The browser says the request came from this site. Sec-Fetch-Site (set by the browser, not by page
            script) wins when present; else Origin must match Host. Origin "null" (privacy modes, some referrer
            policies) is not same-origin unless Sec-Fetch-Site says so. No header at all = a non-browser client."""
            site = self.headers.get("Sec-Fetch-Site")
            if site is not None:
                return site in ("same-origin", "none")
            o = self.headers.get("Origin")
            return o is None or urllib.parse.urlsplit(o).netloc == (self.headers.get("Host") or "")

        def msg(self):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path_qs).query)
            return (q.get("msg") or [None])[0], (q.get("err") or ["0"])[0] == "1"

        def _route(self, kind, path):
            for rx, fn in con.routes[kind]:
                m = rx.fullmatch(path)
                if m:
                    return fn, m
            return None, None

        # ---------- GET ----------
        def do_GET(self):
            if not self._allowed():
                return
            self.path_qs, self.path = self.path, urllib.parse.urlsplit(self.path).path
            path = self.path
            if path == "/health":
                return self.send(200, '{"ok": true}', "application/json")
            if path == "/login":
                return self.send(200, pages.login(con.title))
            self.s = s = self.session()
            if not s:
                return self.go("/login")
            if path == "/":
                return self.go(con.home())
            op_id, m = self._route("DOWNLOADS", path)
            if op_id:
                return self._download(op_id, **m.groupdict())
            if path in ("/components", "/components.live"):
                probes = con.board.read()
                if path == "/components.live":
                    return self.send(200, components.live(con.board.targets, probes, s["csrf"]))
                msg, err = self.msg()
                return self.send(200, self.page(components.page(con.board.targets, probes, s["csrf"]), msg=msg, err=err,
                                                refresh="/components.live", wide=True))
            fn, m = self._route("GET", path)
            if fn:
                return fn(self, m)
            return self.send(404, self.page("<p>Not here.</p>"))

        def _download(self, op_id, **params):
            """Stream a file through from its component (never buffered: a session MP3 can be ~1 GB). A player's
            Range is passed on, so it can seek in a recording."""
            import shutil
            rng = self.headers.get("Range")
            try:
                r = con.api.open(op_id, headers={"Range": rng} if rng and re.fullmatch(r"bytes=\d*-\d*", rng) else None, **params)
            except Exception as ex:
                return self.send(502, self.page(f'<p class="msg err">{pages.e(ex)}</p>'))
            with r:
                if r.status not in (200, 206):
                    return self.send(r.status, self.page(f'<p class="msg err">{r.status}: {pages.e(r.read(500))}</p>'))
                self.send_response(r.status)
                for k in ("Content-Type", "Content-Length", "Content-Disposition", "ETag", "Accept-Ranges", "Content-Range"):
                    if r.headers.get(k):
                        self.send_header(k, r.headers[k])
                self.send_header("Cache-Control", "private, max-age=3600" if op_id == "getCover" else "no-store")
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
            self.path_qs, self.path = self.path, urllib.parse.urlsplit(self.path).path
            path = self.path
            if not self._same_origin():
                return self.send(403, "Cross-origin request refused")
            fn, m = self._route("UPLOAD", path)   # a raw body (a photo): the part checks the session and CSRF_HEADER
            if fn:
                return fn(self, m)
            f = self._form()
            if f is None:
                return self.send(413, "Too large")
            if path == "/login":
                who = httpio.net_key(self.ip)                  # an IPv6 /64 counts as one: one host, many addresses
                if con.backoff.blocked(who):
                    return self.send(429, pages.login(con.title, "Too many tries; wait a minute."))
                if not passphrase_ok(f.get("passphrase"), con.passphrase):
                    con.backoff.fail(who)
                    return self.send(401, pages.login(con.title, "That's not it."))
                con.backoff.ok(who)
                sid = con.sessions.create()
                return self.go(con.home(), self.cookie(sid, con.sessions.ttl))
            self.s = s = self.session()
            if path == "/logout":
                con.sessions.drop(self.sid)
                return self.go("/login", self.cookie("", 0))
            if not s:
                return self.go("/login")
            if not con.sessions.csrf_ok(s, f.get("csrf")):
                return self.send(403, "Stale form: reload the page.")
            fn, m = self._route("POST", path)
            if fn:
                return fn(self, m, f)
            m = re.fullmatch(COMPONENT_ACTION[0], path)
            if m:
                return self._component_action(m["name"], m["action"])
            for rx, part, action in con.actions:
                m = rx.fullmatch(path)
                if m:
                    return self._action(part, action, m, f)
            return self.send(404, "Not found")

        def _action(self, part, action, m, f):
            """One API operation from a form: the part's ACTIONS entry says which, with what, and where to return;
            its DONE / after() say what happened."""
            op_id, params, body, back = action
            raw = {k: urllib.parse.unquote(v) for k, v in m.groupdict().items()}   # the client re-encodes
            back = back(raw, f) if callable(back) else back
            retry = part.retry(op_id, raw, f, back) if hasattr(part, "retry") else back   # where a failure goes
            rj = "&" if "?" in retry else "?"
            try:
                payload = body(f)
                if not payload and op_id in getattr(part, "NOTHING", {}):
                    return self.go(back + ("&" if "?" in back else "?") + "msg=" + urllib.parse.quote(part.NOTHING[op_id]))
                code, out = con.api(op_id, payload, **params(raw, f))
            except vc.ContractError as ex:
                return self.go(retry + rj + "err=1&msg=" + urllib.parse.quote(f"Not valid: {ex.errors[0]}"))
            except Exception as ex:
                return self.go(retry + rj + "err=1&msg=" + urllib.parse.quote(str(ex)))
            note = None
            if hasattr(part, "after"):
                note, back = part.after(self, op_id, code, payload, out, raw, f, back)
            if note is None:
                note = (part.DONE[op_id].format(**(payload or {})) if 200 <= code < 300
                        else f"{code}: {(out or {}).get('error', 'failed')}")
            if 200 <= code < 300:
                con.acted(op_id, raw, payload, f, note)
            j = "&" if "?" in back else "?"
            flag = j if 200 <= code < 300 else j + "err=1&"
            return self.go(back + flag + "msg=" + urllib.parse.quote(note))

        def _component_action(self, name, action):
            try:
                code, out = con.board.run(name, action, con.api.token)
            except Exception as ex:
                code, out = 0, {"error": str(ex)}
            out = out or {}
            if code == 202:
                note, ok = f"{name} is restarting: it should answer again in a few seconds.", True
            elif 200 <= code < 300:
                note, ok = f"{name}: {out.get('message', 'done')}.", True
            else:
                note, ok = f"{name}: {code or 'unreachable'} {out.get('error', 'failed')}", False
            return self.go("/components" + ("?" if ok else "?err=1&") + "msg=" + urllib.parse.quote(note))

    H.con = con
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
