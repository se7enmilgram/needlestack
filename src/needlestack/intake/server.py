"""intake HTTP server: routes the intake operations from contracts/api/openapi.json to IntakeService.

    python -m needlestack.intake.server --config needlestack.toml [--listen 0.0.0.0:8085]

Admin operations need NEEDLESTACK_ADMIN_TOKEN. A photo is uploaded as the raw request body (image/jpeg, png, webp).
Filing calls the catalog's proposeRecord with the same token."""
from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

import needlestack.contracts as vc

from . import reader as readers
from .service import IntakeService, err

MAX_JSON = 64 * 1024
RAW = {"uploadIntakePhoto"}                             # operations whose body is a file, not JSON


def routes():
    out = []
    for op in vc.operations():
        if op["component"] != "intake":
            continue
        rx = re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>[^/]+)", re.escape(op["path"]))
        out.append((op["method"], re.compile(f"^{rx}$"), op))
    return out


def make_handler(svc: IntakeService, token=None):
    table = routes()
    max_raw = int(svc.cfg["intake"]["max_photo_mb"] * 1024 * 1024)

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "needlestack-intake/0"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body=b"", ctype="application/json", extra=()):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD" and body:
                self.wfile.write(body)

        def _dispatch(self):
            u = urlsplit(self.path)
            if u.path == "/health":
                return self._send(200, {"ok": True, "reader": svc.reader.name})
            allowed = []
            for method, rx, op in table:
                m = rx.match(u.path)
                if not m:
                    continue
                allowed.append(method)
                if method == self.command or (method == "GET" and self.command == "HEAD"):
                    return self._run(op, {k: unquote(v) for k, v in m.groupdict().items()})
            if allowed:
                return self._send(405, {"error": f"use {', '.join(sorted(set(allowed)))}"})
            return self._send(404, {"error": "no such operation"})

        def _run(self, op, params):
            if op["access"] == "admin":
                auth = self.headers.get("Authorization") or ""
                if not token or not hmac.compare_digest(auth, f"Bearer {token}"):
                    return self._send(401, {"error": "admin token required"})
            kw = dict(params)
            n = int(self.headers.get("Content-Length") or 0)
            if op["id"] in RAW:
                if n > max_raw:
                    return self._send(413, {"error": f"photos up to {svc.cfg['intake']['max_photo_mb']} MB"})
                kw["data"], kw["ctype"] = self.rfile.read(n), self.headers.get("Content-Type")
            elif op["request"] or (op["method"] == "POST" and n):
                if n > MAX_JSON:
                    return self._send(413, {"error": "body too large"})
                raw = self.rfile.read(n)
                if op["request"]:
                    try:
                        body = json.loads(raw or b"null")
                    except ValueError:
                        return self._send(400, {"error": "body is not JSON"})
                    if body is not None or op["id"] != "fileIntake":
                        errs = vc.errors(op["request"], body)
                        if errs:
                            return self._send(422, {"error": "request doesn't match the contract", "details": errs[:10]})
                    kw["body"] = body
            try:
                code, out = getattr(svc, op["id"])(**kw)
            except Exception as e:
                print(f"{op['id']}: {type(e).__name__}: {e}", flush=True)
                code, out = err(500, "internal error")
            if isinstance(out, tuple):                   # (bytes, content type): a crop
                return self._send(code, out[0], out[1], extra=[("Cache-Control", "private, max-age=86400")])
            self._send(code, out, extra=[("Cache-Control", "no-store")])

        do_GET = do_HEAD = do_POST = do_PATCH = do_DELETE = _dispatch

    return H


def serve(svc, listen="0.0.0.0:8085", token=None):
    host, _, port = listen.rpartition(":")
    srv = ThreadingHTTPServer((host or "0.0.0.0", int(port)), make_handler(svc, token))
    srv.daemon_threads = True
    return srv


def http_proposer(catalog, token):
    """File with the catalog: proposeRecord over HTTP."""
    from needlestack import cli

    def propose(body):
        try:
            return cli.call(catalog, "POST", "/proposals", body, token, timeout=120)
        except cli.Unreachable as e:
            return 502, {"error": f"the catalog is unreachable: {e}"}
    return propose


def main(argv=None):
    ap = argparse.ArgumentParser(description="Needlestack intake: photos of records -> read -> filed with the catalog")
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8085"))
    a = ap.parse_args(argv)
    cfg = vc.load_config(a.config)
    token = os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None
    if not token:
        print("intake: no NEEDLESTACK_ADMIN_TOKEN: uploads and filing are refused", file=sys.stderr)
    svc = IntakeService(cfg, readers.make(cfg), http_proposer(cfg["urls"]["catalog"], token))
    svc.start()
    srv = serve(svc, a.listen, token)
    print(f"intake on {a.listen}, reader {svc.reader.name}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
