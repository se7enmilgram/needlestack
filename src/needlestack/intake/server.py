"""intake HTTP server: routes the intake operations from contracts/api/openapi.json to IntakeService.

    python -m needlestack.intake.server --config needlestack.toml [--listen 0.0.0.0:8085]

Admin operations need NEEDLESTACK_ADMIN_TOKEN. A photo is uploaded as the raw request body (image/jpeg, png, webp).
Filing calls the catalog's proposeRecord with the same token."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import needlestack.contracts as vc
from needlestack import httpio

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


def make_handler(svc: IntakeService, token=None, comp=None):
    table = routes()
    comp = comp or component(svc)
    max_raw = int(svc.cfg["intake"]["max_photo_mb"] * 1024 * 1024)

    class H(httpio.Handler):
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
            if comp.answer(self, token):
                return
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
                    return self._run(op, {k: unquote(v) for k, v in m.groupdict().items()}, u)
            if allowed:
                return self._send(405, {"error": f"use {', '.join(sorted(set(allowed)))}"})
            return self._send(404, {"error": "no such operation"})

        def _run(self, op, params, u=None):
            if op["access"] == "admin":
                auth = self.headers.get("Authorization") or ""
                if not httpio.bearer_ok(auth, token):
                    return self._send(401, {"error": "admin token required"})
            kw = dict(params)
            n = self.headers.get("Content-Length") not in (None, "", "0") or bool(self.headers.get("Transfer-Encoding"))
            if op["id"] in RAW:
                data, bad = httpio.read_body(self, max_raw)
                if bad:
                    return self._send(bad[0], {"error": f"photos up to {svc.cfg['intake']['max_photo_mb']} MB"
                                               if bad[0] == 413 else bad[1]})
                kw["data"], kw["ctype"] = data, self.headers.get("Content-Type")
                review = (parse_qs(u.query).get("review") or [None])[-1] if u else None
                if review:
                    kw["review"] = review[:200]
            elif op["request"] or (op["method"] == "POST" and n):
                raw, bad = httpio.read_body(self, MAX_JSON)
                if bad:
                    return self._send(bad[0], {"error": bad[1]})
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


def serve(svc, listen="0.0.0.0:8085", token=None, comp=None):
    host, _, port = listen.rpartition(":")
    srv = ThreadingHTTPServer((host or "0.0.0.0", int(port)), make_handler(svc, token, comp))
    srv.daemon_threads = True
    return srv


def reader_ok(reader, opener=None, timeout=3.0):
    """-> (ok, why): can the reader be reached? An OpenAI-compatible server lists its models without loading one."""
    import urllib.request
    url = getattr(reader, "url", None)
    if not url:
        return True, reader.name
    try:
        with (opener or urllib.request.urlopen)(url + "/models", timeout=timeout) as r:
            r.read(1 << 16)
        return True, reader.name
    except Exception as e:
        return False, f"{type(e).__name__}: {getattr(e, 'reason', e)}"


def component(svc, worker=None, check=reader_ok, every_s=60.0, clock=None):
    """Status: red when the reading worker has stopped; yellow when the reader can't be reached (photos wait);
    green otherwise (reading N photos, or waiting for one)."""
    import time
    from needlestack.component import Component
    clock = clock or time.monotonic
    seen = {"at": None, "ok": True, "why": ""}

    def active():
        if seen["at"] is None or clock() - seen["at"] >= every_s:
            seen["ok"], seen["why"] = check(svc.reader)
            seen["at"] = clock()
        busy = svc.store.one("SELECT count(*) AS n FROM photos WHERE status IN ('queued','reading')")["n"]
        busy += svc.store.one("SELECT count(*) AS n FROM items WHERE status='reading'")["n"]
        check_n = svc.store.one("SELECT count(*) AS n FROM records WHERE status='open'")["n"]
        det = [("reader", svc.reader.name if seen["ok"] else f"{svc.reader.name}: {seen['why']}", "green" if seen["ok"] else "yellow"),
               ("being read", busy), ("waiting for you to check", check_n)]
        if worker is not None and not worker.is_alive():
            return "red", "the reading worker stopped: photos aren't read (restart it)", det
        if not seen["ok"]:
            return "yellow", "the reader isn't answering: photos wait until it does", det
        if busy:
            return "green", f"reading ({busy} waiting)", det
        return "green", "ready for photos", det
    bk = getattr(svc, "backups", None)
    return Component("intake", bk.wrap(active) if bk else active, actions=[bk.action()] if bk else [])


def backups_for(cfg, log=print):
    """intake's daily backup: its database, the photos and their crops (decision 86)."""
    from needlestack.backup import for_component
    d = cfg["intake"]["data"]
    return for_component("intake", cfg["intake"], d, dbs=[("intake", os.path.join(d, "intake.sqlite3"))],
                         dirs=[("photos", os.path.join(d, "photos")), ("crops", os.path.join(d, "crops"))], log=log)


def http_proposer(catalog, token):
    """File with the catalog: proposeRecord over HTTP."""
    from needlestack import cli

    def propose(body):
        try:
            return cli.call(catalog, "POST", "/proposals", body, token, timeout=120)
        except cli.Unreachable as e:
            return 502, {"error": f"the catalog is unreachable: {e}"}
    return propose


def http_lookup(catalog, token):
    """Ask the catalog to look a record up: lookupRecord over HTTP (it answers at once; the lookup runs there)."""
    from needlestack import cli

    def lookup(body):
        try:
            return cli.call(catalog, "POST", "/lookups", body, token, timeout=20)
        except cli.Unreachable as e:
            return 502, {"error": f"the catalog is unreachable: {e}"}
    return lookup


def main(argv=None):
    ap = argparse.ArgumentParser(description="Needlestack intake: photos of records -> read -> filed with the catalog")
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8085"))
    a = ap.parse_args(argv)
    cfg = vc.load_config(a.config)
    token = os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None
    if not token:
        print("intake: no NEEDLESTACK_ADMIN_TOKEN: uploads and filing are refused", file=sys.stderr)
    looks = token and cfg["catalog"]["lookups"] != []   # [catalog] lookups = []: nothing is looked up, so don't ask
    svc = IntakeService(cfg, readers.make(cfg), http_proposer(cfg["urls"]["catalog"], token),
                        lookup=http_lookup(cfg["urls"]["catalog"], token) if looks else None)
    for step in ("unsleeve", "regroup"):             # decisions 94 and 93: tidy what is still open once more
        try:
            getattr(svc, step)()
        except Exception as e:                       # never keeps intake from starting
            print(f"intake: {step}: {type(e).__name__}: {e}", flush=True)
    worker = svc.start()
    svc.backups = backups_for(cfg, log=lambda m: print(m, flush=True)).start()
    srv = serve(svc, a.listen, token, component(svc, worker))
    print(f"intake on {a.listen}, reader {svc.reader.name}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
