"""The fingerprint store's HTTP server: routes the `prints` operations from contracts/api/openapi.json.

    python -m needlestack.prints.server --config needlestack.toml [--listen 0.0.0.0:8087]

Admin operations (opening, printing, closing, labelling) need NEEDLESTACK_ADMIN_TOKEN; so do events to web-api."""
from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import needlestack.contracts as vc

from .service import PrintsService, err

MAX_JSON = 4 * 1024 * 1024                  # a batch of 20000 prints is ~0.7 MB
BACKLOG = 20


def routes():
    out = []
    for op in vc.operations():
        if op["component"] != "prints":
            continue
        rx = re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>[^/]+)", re.escape(op["path"]))
        out.append((op["method"], re.compile(f"^{rx}$"), op))
    # literal paths before templated ones (/plays/detach is not /plays/{id})
    return sorted(out, key=lambda r: "{" in r[2]["path"])


def make_handler(svc: PrintsService, token=None, comp=None):
    table = routes()
    comp = comp or component(svc)

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "needlestack-prints/0"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body):
            data = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _dispatch(self):
            if comp.answer(self, token):
                return
            u = urlsplit(self.path)
            if u.path == "/health":
                return self._send(200, {"ok": True})
            allowed = []
            for method, rx, op in table:
                m = rx.match(u.path)
                if not m:
                    continue
                allowed.append(method)
                if method == self.command or (method == "GET" and self.command == "HEAD"):
                    q = {k: v[-1] for k, v in parse_qs(u.query).items()}
                    return self._run(op, {k: unquote(v) for k, v in m.groupdict().items()}, q)
            if allowed:
                return self._send(405, {"error": f"use {', '.join(sorted(set(allowed)))}"})
            return self._send(404, {"error": "no such operation"})

        def _run(self, op, params, query):
            if op["access"] == "admin":
                auth = self.headers.get("Authorization") or ""
                if not token or not hmac.compare_digest(auth, f"Bearer {token}"):
                    return self._send(401, {"error": "admin token required"})
            kw = dict(params)
            if "id" in kw and not kw["id"].isdigit():
                return self._send(404, {"error": "no such play"})
            if op["id"] == "listPlays" and query.get("status"):
                kw["status"] = query["status"]
            if op["id"] == "listPlays" and query.get("record_id"):
                kw["record_id"] = query["record_id"]
            if op["id"] == "listSides":
                if not query.get("record_id"):
                    return self._send(422, {"error": "record_id is required"})
                kw["record_id"] = query["record_id"]
            n = int(self.headers.get("Content-Length") or 0)
            if op["request"]:
                if n > MAX_JSON:
                    return self._send(413, {"error": "body too large"})
                try:
                    body = json.loads(self.rfile.read(n) or b"null")
                except ValueError:
                    return self._send(400, {"error": "body is not JSON"})
                errs = vc.errors(op["request"], body)
                if errs:
                    return self._send(422, {"error": "request doesn't match the contract", "details": errs[:10]})
                kw["body"] = body
            elif n:
                self.rfile.read(n)
            try:
                code, out = getattr(svc, op["id"])(**kw)
            except Exception as e:
                print(f"{op['id']}: {type(e).__name__}: {e}", flush=True)
                code, out = err(500, "internal error")
            self._send(code, out)

        do_GET = do_HEAD = do_POST = _dispatch

    return H


def serve(svc, listen="0.0.0.0:8087", token=None, comp=None):
    host, _, port = listen.rpartition(":")
    srv = ThreadingHTTPServer((host or "0.0.0.0", int(port)), make_handler(svc, token, comp))
    srv.daemon_threads = True
    return srv


BACKUP_STALE_S = 2 * 86400


def component(svc, clock=time.time):
    """green: storing plays / N labelled plays. yellow: the catalog can't be read (plays close as pending), events
    pile up for web-api, or the last backup is over two days old or failed. An empty library is not a fault: it's a
    first play waiting (green). Action: backup."""
    from needlestack.component import Action, Component

    def active():
        st = svc.store.stats()
        waiting = len(svc.store.outbox_peek(limit=BACKLOG * 5))
        engine = svc.store._meta("engine_version")
        det = [("labelled plays", st.get("labelled", 0)), ("pending", st.get("pending", 0)),
               ("building", st.get("building", 0)),
               ("engine", f"{svc.store.engine} {engine}" if engine else svc.store.engine),
               ("events waiting for web-api", waiting, "yellow" if waiting >= BACKLOG else "green")]
        pri, n = svc.store.prior_speeds(), len(svc.store._speeds)
        det.append(("speeds tried first", ", ".join(f"{100 * s:+.2f} %" for s in pri) + f" (from {n} matches)" if pri
                    else f"whole grid (learning: {n} of {svc.store.speed_prior_min} matches)"
                    if svc.store.speed_prior else "whole grid"))
        h = svc.store.hit_stats()
        det.append(("hit statistics", f"{h['segments']} segments: {h['chances']} chances, {h['wins']} wins"))
        last, berr = svc.store.last_backup()
        det.append(("last backup", time.strftime("%Y-%m-%d %H:%M", time.localtime(last)) if last else "never",
                    "green" if last and clock() - last < BACKUP_STALE_S and not berr else "yellow"))
        if berr:
            return "yellow", f"the last backup failed ({berr})", det
        if st.get("labelled") and (not last or clock() - last >= BACKUP_STALE_S):
            return "yellow", "no backup in two days: the library can't be rebuilt", det
        if svc._cat["error"]:
            return "yellow", f"the catalog can't be read ({svc._cat['error']}): plays wait as pending", det
        if waiting >= BACKLOG:
            return "yellow", f"{waiting} events waiting for web-api", det
        building = st.get("building", 0)
        return "green", (f"storing {building} play(s)" if building else f"{st.get('labelled', 0)} labelled plays"), det
    return Component("prints", active, actions=[Action("backup", "Back up the library now",
                                                       run=lambda: f"backed up to {svc.backup()}")])


def http_sender(web_api, token):
    import urllib.request

    def send(ev):
        req = urllib.request.Request(web_api.rstrip("/") + "/events", data=json.dumps(ev).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=10) as r:
            if r.status != 202:
                raise RuntimeError(f"web-api answered {r.status}")
    return send


def http_add_record(catalog, token):
    from needlestack import cli

    def add(body):
        try:
            return cli.call(catalog, "POST", "/records", body, token, timeout=120)
        except cli.Unreachable as e:
            return 502, {"error": f"the catalog is unreachable: {e}"}
    return add


def main(argv=None):
    ap = argparse.ArgumentParser(description="Needlestack fingerprint store")
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN"))
    a = ap.parse_args(argv)
    cfg = vc.load_config(a.config)
    token = os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None
    if not token:
        print("prints: no NEEDLESTACK_ADMIN_TOKEN: plays can't be stored or labelled", file=sys.stderr)
    svc = PrintsService(cfg, add_record=http_add_record(cfg["urls"]["catalog"], token) if token else None,
                        outbox_send=http_sender(cfg["urls"]["web_api"], token) if token else None)

    def background():
        last_sweep = 0.0
        while True:
            try:
                svc.flush()
                if time.time() - last_sweep >= 300:
                    last_sweep = time.time()
                    svc.store.abandon_stale()
                    svc.sweep()
                    for pid, rest, rid, st in svc.join_runs():
                        print(f"prints: plays {', '.join(map(str, rest))} joined into play {pid}, filed under {rid}: {st}",
                              flush=True)
                    for pid, rid, st in svc.attribute():
                        print(f"prints: play {pid} attributed to {rid}: {st}", flush=True)
                    svc.store.purge()
                    last, _ = svc.store.last_backup()
                    if not last or time.time() - last >= 86400:
                        print(f"prints: backed up to {svc.backup()}", flush=True)
            except Exception as e:
                print(f"prints: background: {type(e).__name__}: {e}", flush=True)
            time.sleep(3)
    threading.Thread(target=background, daemon=True).start()
    listen = a.listen or cfg["prints"]["listen"]
    srv = serve(svc, listen, token, component(svc))
    print(f"prints on {listen}, {svc.store.labelled_count()} labelled plays, engine {svc.store.engine}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
