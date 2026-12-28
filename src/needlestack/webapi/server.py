"""web-api HTTP server: the event log over HTTP, the folded live state, and derived feeds.

    python -m needlestack.webapi.server --config needlestack.toml [--listen 0.0.0.0:8080]

Implements (contracts/api/openapi.json): getNow, getEvents (JSON page + SSE), postEvent (admin), getRecent,
getHealth; requests and the party (party.py): addRequest, voteRequest, dropRequest, hostRequest, setParty,
fillRequest; listeners (listeners.py): getStream, postPresence. getSite answers 501 (the site is hosted elsewhere).
Admin token: NEEDLESTACK_ADMIN_TOKEN (no token = every admin call is refused)."""
from __future__ import annotations

import argparse
import hmac
import json
import os
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import needlestack.contracts as vc

import ipaddress
import re

from . import feeds
from .eventlog import EventLog
from .listeners import Listeners
from .party import LISTENER, Party

MAX_BODY = 64 * 1024
PING_S = 15
NOT_BUILT = {("GET", "/")}
REQ = re.compile(r"^/requests/([^/]{1,300})(/vote|/fill)?$")


class WebApi:
    def __init__(self, cfg, token=None, clock=time.time, catalog=None, announce=None, opener=None, log=print):
        w = cfg["web_api"]
        self.cfg, self.token, self.clock = cfg, token, clock
        self.hooks = []
        self.log = EventLog(w["db"], w["retention_days"], clock=clock)
        self.log._db.execute("CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        row = self.log._db.execute("SELECT v FROM state WHERE k='now'").fetchone()
        self.now = json.loads(row[0]) if row else vc.empty_now()
        self._lock = threading.Lock()
        self._clients = set()
        backlog = self.all_events(self.now["seq"])
        if backlog:
            self.now = vc.fold_now(backlog, start=self.now)
            self._save()
        self.party = Party(self, catalog=catalog, announce=announce, clock=clock, log=log)
        self.hooks.append(self.party.on_event)
        self.listeners = Listeners(self, log=log, **({"opener": opener} if opener else {}))

    def _save(self):
        self.log._db.execute("INSERT OR REPLACE INTO state(k, v) VALUES ('now', ?)", (json.dumps(self.now),))

    def all_events(self, since=0):
        out = []
        while True:
            page = self.log.since(since, limit=1000)["events"]
            out += page
            if len(page) < 1000:
                return out
            since = page[-1]["seq"]

    def publish(self, event_in):
        with self._lock:                          # one writer: seq order == fold order
            ev = self.log.publish(event_in)
            self.now = vc.fold_now([ev], start=self.now)
            self._save()
            clients = list(self._clients)
        for q in clients:
            try:
                q.put_nowait(ev)
            except queue.Full:                   # slow client: drop it, it resumes with Last-Event-ID
                q.dead = True
        for fn in self.hooks:                    # reactions (a recognised record fills its request) publish in turn
            try:
                fn(ev)
            except Exception as e:
                print(f"web-api: reacting to {ev['type']}: {type(e).__name__}: {e}", flush=True)
        return ev

    def snapshot(self):
        with self._lock:
            return json.loads(json.dumps(self.now))

    def subscribe(self):
        q = queue.Queue(maxsize=1000)
        q.dead = False
        with self._lock:
            self._clients.add(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._clients.discard(q)

    def health(self):
        page = self.log.since(10**18)
        return {"ok": True, "seq": self.now["seq"], "last_seq": page["last_seq"],
                "oldest_seq": page["oldest_seq"], "clients": len(self._clients)}

    def recent_rss(self):
        site = self.cfg["site"]
        return feeds.render_rss(feeds.recent_tracks(self.all_events()), site["title"], self.cfg["urls"]["web_api"] + "/")


def component(api):
    """Status: green with the feed position and how many live (SSE) clients follow it."""
    from needlestack.component import Component

    def active():
        seq, n = api.now["seq"], len(api._clients)
        return "green", f"event {seq}; {n} following live", [("events", seq), ("following live", n)]
    return Component("web-api", active)


def make_handler(api: WebApi, comp=None):
    cors = set(api.cfg["exposure"]["cors_origins"])
    comp = comp or component(api)
    proxies = [ipaddress.ip_network(n, strict=False) for n in api.cfg["web_api"]["trusted_proxies"]]
    ops = {(o["method"], o["path"]): o for o in vc.operations() if o["component"] == "web-api"}

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "needlestack-webapi/0"

        def log_message(self, fmt, *args):       # quiet; errors still go to stderr via send_error paths
            pass

        def _cors(self):
            o = self.headers.get("Origin")
            if o and o in cors:
                self.send_header("Access-Control-Allow-Origin", o)
                self.send_header("Vary", "Origin")

        def _send(self, code, body=b"", ctype="application/json", extra=()):
            if isinstance(body, (dict, list)):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._cors()
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _err(self, code, msg, details=None):
            self._send(code, {"error": msg, **({"details": details} if details else {})})

        def do_OPTIONS(self):
            self.send_response(204)
            self._cors()
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, Last-Event-ID, X-Listener")
            self.send_header("Access-Control-Max-Age", "86400")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            if comp.answer(self, api.token):
                return
            u = urlsplit(self.path)
            q = {k: v[-1] for k, v in parse_qs(u.query).items()}
            if u.path == "/now":
                return self._send(200, api.snapshot())
            if u.path == "/events":
                try:
                    since = int(q.get("since", self.headers.get("Last-Event-ID") or 0))
                    limit = int(q.get("limit", 500))
                    if since < 0 or not 1 <= limit <= 1000:
                        raise ValueError
                except ValueError:
                    return self._err(422, "since must be >= 0 and 1 <= limit <= 1000")
                if "text/event-stream" in (self.headers.get("Accept") or ""):
                    return self._sse(since)
                return self._send(200, api.log.since(since, limit))
            if u.path == "/recent.rss":
                return self._send(200, api.recent_rss(), "application/rss+xml; charset=utf-8")
            if u.path == "/health":
                return self._send(200, api.health())
            if u.path == "/live.mp3":
                return api.listeners.relay(self, self._ip(), self._cors)
            if ("GET", u.path) in NOT_BUILT:
                return self._err(501, "not implemented in this build")
            return self._err(404, "no such operation")

        def _ip(self):
            """The listener's address: X-Forwarded-For only when the connection is from a trusted proxy."""
            peer = self.client_address[0]
            try:
                trusted = any(ipaddress.ip_address(peer) in n for n in proxies)
            except ValueError:
                trusted = False
            fwd = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            return fwd if trusted and fwd else peer

        def _admin(self):
            auth = self.headers.get("Authorization") or ""
            if not api.token or not hmac.compare_digest(auth, f"Bearer {api.token}"):
                self._err(401, "admin token required")
                return False
            return True

        def _body(self, kind):
            """The JSON body checked against the operation's request schema; None after answering an error."""
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                self._err(413, "body too large")
                return None
            try:
                body = json.loads(self.rfile.read(n) or b"null")
            except ValueError:
                self._err(400, "body is not JSON")
                return None
            if kind:
                errs = vc.errors(kind, body)
                if errs:
                    self._err(422, "request doesn't match the contract", errs[:10])
                    return None
            return body

        def _listener(self):
            x = self.headers.get("X-Listener") or ""
            return x if LISTENER.match(x) else None

        def _op(self, method, path):
            """Requests, party, presence. -> True when answered."""
            p = api.party
            m = REQ.match(path)
            if method == "POST" and path == "/requests":
                b = self._body(ops[("POST", "/requests")]["request"])
                return b is None or self._send(*p.add(self._ip(), self._listener(), b)) or True
            if method == "POST" and m and m.group(2) == "/vote":
                self._body(None)
                return self._send(*p.vote(self._ip(), self._listener(), m.group(1))) or True
            if method == "POST" and path == "/presence":
                b = self._body(ops[("POST", "/presence")]["request"])
                if b is not None:
                    code = api.listeners.beat(self._ip(), b)
                    self._send(code, b"" if code == 204 else {"error": "presence is off"})
                return True
            admin = (method == "DELETE" and m and not m.group(2)) or (method == "POST" and (
                path in ("/party", "/party/requests") or (m and m.group(2) == "/fill")))
            if not admin:
                return False
            if not self._admin():
                return True
            if method == "DELETE":
                return self._send(*p.drop(m.group(1))) or True
            if path == "/party":
                b = self._body(ops[("POST", "/party")]["request"])
                return b is None or self._send(*p.set(b)) or True
            if path == "/party/requests":
                b = self._body(ops[("POST", "/party/requests")]["request"])
                return b is None or self._send(*p.host(b)) or True
            b = self._body(ops[("POST", "/requests/{id}/fill")]["request"])
            return b is None or self._send(*p.fill(m.group(1), b["how"])) or True

        def do_DELETE(self):
            if not self._op("DELETE", urlsplit(self.path).path):
                self._err(404, "no such operation")

        def do_POST(self):
            if comp.answer(self, api.token):
                return
            u = urlsplit(self.path)
            if u.path != "/events":
                if self._op("POST", u.path):
                    return
                if ("POST", u.path) in NOT_BUILT:
                    return self._err(501, "not implemented in this build")
                return self._err(404, "no such operation")
            if not self._admin():
                return
            body = self._body(None)
            if body is None:
                return
            try:
                ev = api.publish(body)
            except vc.ContractError as e:
                return self._err(422, "not a valid event", e.errors)
            self._send(202, ev)

        def _sse(self, since):
            q = api.subscribe()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Accel-Buffering", "no")
                self._cors()
                self.end_headers()
                self.close_connection = True
                self.wfile.write(b"retry: 2000\n\n")
                last = since
                for ev in api.all_events(since):            # backlog, then live
                    self._event(ev)
                    last = ev["seq"]
                self.wfile.flush()
                while not q.dead:
                    try:
                        ev = q.get(timeout=PING_S)
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        continue
                    if ev["seq"] > last:
                        self._event(ev)
                        self.wfile.flush()
                        last = ev["seq"]
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass
            finally:
                api.unsubscribe(q)

        def _event(self, ev):
            self.wfile.write(f"id: {ev['seq']}\nevent: {ev['type']}\ndata: {json.dumps(ev)}\n\n".encode())

    return H


def catalog_from(base, every_s=60.0):
    """catalog() -> the catalog's records (cached a minute; the last good copy while the catalog is down; None
    before the first answer)."""
    import urllib.request
    seen = {"at": 0.0, "albums": None}

    def get():
        if time.monotonic() - seen["at"] > every_s:
            try:
                with urllib.request.urlopen(base.rstrip("/") + "/catalog.json", timeout=10) as r:
                    seen["albums"] = json.load(r)["albums"]
                seen["at"] = time.monotonic()
            except Exception as e:
                print(f"web-api: catalog: {e}", flush=True)
        return seen["albums"]
    return get


def announcer(base, token):
    """announce(record_id): the identifier's announce ("I'm putting this on")."""
    import urllib.request

    def announce(rid):
        req = urllib.request.Request(base.rstrip("/") + "/announce", data=json.dumps({"record_id": rid}).encode(),
                                     method="POST", headers={"Content-Type": "application/json",
                                                             **({"Authorization": f"Bearer {token}"} if token else {})})
        with urllib.request.urlopen(req, timeout=10) as r:
            r.read()
    return announce


def serve(api, listen="0.0.0.0:8080"):
    host, _, port = listen.rpartition(":")
    srv = ThreadingHTTPServer((host or "0.0.0.0", int(port)), make_handler(api))
    srv.daemon_threads = True
    return srv


def main():
    ap = argparse.ArgumentParser(description="Needlestack web-api")
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8080"))
    a = ap.parse_args()
    cfg = vc.load_config(a.config)
    token = os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None
    api = WebApi(cfg, token=token, catalog=catalog_from(cfg["urls"]["catalog"]),
                 announce=announcer(cfg["urls"]["identifier"], token), log=lambda m: print(m, flush=True))

    def tick():
        while True:
            time.sleep(5)
            try:
                api.party.tick()
            except Exception as e:
                print(f"web-api: party tick: {type(e).__name__}: {e}", flush=True)
    threading.Thread(target=tick, daemon=True).start()
    threading.Thread(target=api.listeners.run, daemon=True).start()

    def purge():
        while True:
            n = api.log.purge()
            if n:
                print(f"purged {n} events older than {api.log.retention_days} days", flush=True)
            time.sleep(3600)
    threading.Thread(target=purge, daemon=True).start()
    srv = serve(api, a.listen)
    print(f"web-api on {a.listen}, db {cfg['web_api']['db']}, seq {api.now['seq']}, "
          f"admin {'on' if api.token else 'OFF (no NEEDLESTACK_ADMIN_TOKEN)'}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
