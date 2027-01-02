"""catalog HTTP server: routes the catalog's operations from contracts/api/openapi.json to CatalogService.

    python -m needlestack.catalog.server --config needlestack.toml [--listen 0.0.0.0:8081]

Admin operations need NEEDLESTACK_ADMIN_TOKEN (no token = every admin call is refused). Request bodies are
validated against the contract before an operation runs. Events are delivered to web-api from the outbox."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import needlestack.contracts as vc
from needlestack import httpio

from .feed import FeedFollower, http_fetch
from .service import NOT_BUILT, CatalogService, Retry, err
from .store import Exists

MAX_BODY = 64 * 1024
QUERY = {"searchSources": ("artist", "title")}          # operations that take query parameters
TAGGED = {"getCatalog": "etag", "getRecentTracks": "version"}   # versioned documents: ETag, If-None-Match -> 304
HASHED = {"getPlays": "records"}                        # versioned by a hash of this field (the doc has no version)


def routes():
    """[(method, compiled path regex, operation)] for every catalog operation in the contract."""
    out = []
    for op in vc.operations():
        if op["component"] != "catalog":
            continue
        rx = re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>[^/]+)", re.escape(op["path"]))
        out.append((op["method"], re.compile(f"^{rx}$"), op))
    return out


def make_handler(svc: CatalogService, token=None, comp=None):
    table = routes()
    comp = comp or component(svc)
    cors = set(svc.cfg["exposure"]["cors_origins"])

    class H(httpio.Handler):
        server_version = "needlestack-catalog/0"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body=b"", ctype="application/json", extra=()):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            o = self.headers.get("Origin")
            if o and o in cors:
                self.send_header("Access-Control-Allow-Origin", o)
                self.send_header("Vary", "Origin")
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD" and body:
                self.wfile.write(body)

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, If-None-Match")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _dispatch(self):
            if comp.answer(self, token):
                return
            u = urlsplit(self.path)
            allowed = []
            for method, rx, op in table:
                m = rx.match(u.path)
                if not m:
                    continue
                allowed.append(method)
                if method == self.command or (method == "GET" and self.command == "HEAD"):
                    return self._run(op, {k: unquote(v) for k, v in m.groupdict().items()}, u)
            if allowed:
                return self._send(405, {"error": f"use {', '.join(sorted(set(allowed)))}"}, extra=[("Allow", ", ".join(sorted(set(allowed))))])
            return self._send(404, {"error": "no such operation"})

        def _run(self, op, params, u):
            if op["access"] == "admin":
                auth = self.headers.get("Authorization") or ""
                if not httpio.bearer_ok(auth, token):
                    return self._send(401, {"error": "admin token required"})
            if op["id"] in NOT_BUILT:
                return self._send(501, {"error": f"{op['id']} is not built yet"})
            kw = dict(params)
            if op["id"] in QUERY:
                q = parse_qs(u.query)
                kw.update({k: q[k][-1][:200] for k in QUERY[op["id"]] if k in q})
            if op["request"]:
                body, bad = httpio.json_body(self, MAX_BODY)
                if bad:
                    return self._send(bad[0], {"error": bad[1]})
                errs = vc.errors(op["request"], body)
                if errs:
                    return self._send(422, {"error": "request doesn't match the contract", "details": errs[:10]})
                kw["body"] = body
            try:
                code, out = getattr(svc, op["id"])(**kw)
            except Exists as e:                          # two requests added the same record at once: one wins
                code, out = err(409, f"already in the catalog as {e.args[0]}")
            except Exception as e:                       # never leak a traceback; log it
                print(f"{op['id']}: {type(e).__name__}: {e}", flush=True)
                code, out = err(500, "internal error")
            if (op["id"] in TAGGED or op["id"] in HASHED) and code == 200:
                v = out[TAGGED[op["id"]]] if op["id"] in TAGGED else \
                    hashlib.sha1(json.dumps(out.get(HASHED[op["id"]]), sort_keys=True).encode()).hexdigest()[:16]
                tag = f'"{v}"'
                if self.headers.get("If-None-Match") == tag:
                    return self._send(304, extra=[("ETag", tag)])
                return self._send(200, out, extra=[("ETag", tag), ("Cache-Control", "no-cache")])
            if isinstance(out, tuple):                   # (bytes, content type): covers
                return self._send(code, out[0], out[1], extra=[("Cache-Control", "public, max-age=86400")])
            self._send(code, out, extra=[("Cache-Control", "no-store")])

        do_GET = do_HEAD = do_POST = do_PATCH = do_DELETE = _dispatch

    return H


def serve(svc, listen="0.0.0.0:8081", token=None, comp=None):
    host, _, port = listen.rpartition(":")
    srv = ThreadingHTTPServer((host or "0.0.0.0", int(port)), make_handler(svc, token, comp))
    srv.daemon_threads = True
    return srv


BACKLOG = 20                                            # events waiting for web-api before it's worth a yellow


def component(svc, feed=None, follower=None):
    """Status: green with the record count (and which outside sources it looks records up in, or off by choice);
    yellow when web-api's feed can't be read or events pile up for it."""
    from needlestack.component import Component
    feed = feed if feed is not None else {}

    def active():
        n = svc.catalog()["count"]
        with svc._lock:
            waiting = len(svc.store.outbox_peek(limit=BACKLOG * 5))
        down = feed.get("error")
        res = svc.resolver
        det = [("records", n),
               ("lookups", "off: nothing is looked up, records are added by hand" if res.offline
                else ", ".join(res.lookups) + ("" if res.artwork else "; no covers fetched"), "green"),
               ("web-api feed", f"can't read it: {down}" if down else "following", "yellow" if down else "green"),
               ("events waiting for web-api", f"{waiting}+" if waiting >= BACKLOG * 5 else waiting,
                "yellow" if waiting >= BACKLOG else "green")]
        gap = follower.gap_state(every=True) if follower is not None else None
        if gap:
            det.append(gap[0])
        if down:
            return "yellow", f"{n} records; can't read web-api's feed (plays aren't counted until it's back)", det
        if gap and gap[2]:
            return "yellow", f"{n} records; {gap[2]}: their plays are missing from the counts", det
        if waiting >= BACKLOG:
            return "yellow", f"{n} records; {waiting} events waiting for web-api", det
        return "green", f"{n} records", det
    bk = getattr(svc, "backups", None)
    return Component("catalog", bk.wrap(active) if bk else active, actions=[bk.action()] if bk else [])


def backups_for(cfg, log=print):
    """The catalog's daily backup: its database and covers (decision 86)."""
    from needlestack.backup import for_component
    c = cfg["catalog"]
    return for_component("catalog", c, os.path.dirname(os.path.abspath(c["db"])), dbs=[("catalog", c["db"])],
                         dirs=[("covers", c["covers"])], log=log)


def http_sender(web_api, token):
    """Outbox delivery: POST /events on web-api with the admin token."""
    def send(ev):
        req = urllib.request.Request(web_api.rstrip("/") + "/events", data=json.dumps(ev).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=10) as r:
            if r.status != 202:
                raise RuntimeError(f"web-api answered {r.status}")
    return send


def http_labeller(prints_url, token):
    """Label calls: POST /plays/{id}/label on the fingerprint store (prints, decision 65). 5xx / unreachable = try again later."""
    def send(play_id, body):
        req = urllib.request.Request(f"{prints_url.rstrip('/')}/plays/{play_id}/label", data=json.dumps(body).encode(),
                                     method="POST", headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req, timeout=10):
                return
        except urllib.error.HTTPError as e:
            if e.code >= 500:
                raise Retry(f"the fingerprint store answered {e.code}") from None
            raise RuntimeError(f"the fingerprint store answered {e.code}") from None
        except OSError as e:
            raise Retry(str(e)) from None
    return send


def main():
    ap = argparse.ArgumentParser(description="Needlestack catalog")
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8081"))
    a = ap.parse_args()
    cfg = vc.load_config(a.config)
    token = os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None
    svc = CatalogService(cfg, outbox_send=http_sender(cfg["urls"]["web_api"], token) if token else None,
                         label_send=http_labeller(cfg["urls"]["prints"], token) if token else None)
    svc.backups = backups_for(cfg, log=lambda m: print(m, flush=True)).start()
    gone = svc.sweep_candidates()
    if gone:
        print(f"catalog: {len(gone)} candidate(s) are plays of records you own; removed: {', '.join(gone)}", flush=True)
    stale = svc.sweep_questions()
    if stale:
        print(f"catalog: closed {len(stale)} question(s) about records no longer in the catalog: {', '.join(stale)}", flush=True)
    svc.catch_up()                                      # changed while we were down: tell web-api (delivered below)
    follower = FeedFollower(svc, http_fetch(cfg["urls"]["web_api"]))
    feed = {"error": None}

    def deliver():
        down = False
        while True:
            try:
                follower.step()
                if down:
                    print("catalog: following web-api again", flush=True)
                down, feed["error"] = False, None
            except Exception as e:                      # web-api down: keep serving, try again
                feed["error"] = str(e)[:200]
                if not down:
                    print(f"catalog: can't read web-api's feed ({e}); retrying", flush=True)
                down = True
            svc.flush()
            time.sleep(3)
    threading.Thread(target=deliver, daemon=True).start()
    srv = serve(svc, a.listen, token, component(svc, feed, follower))
    print(f"catalog on {a.listen}, db {cfg['catalog']['db']}, {svc.catalog()['count']} records, "
          f"admin {'on' if token else 'OFF (no NEEDLESTACK_ADMIN_TOKEN)'}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
