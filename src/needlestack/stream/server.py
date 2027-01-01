"""stream: the MP3 stream, from one upstream to every reader (decision 106).

    python -m needlestack.stream.server --config needlestack.toml [--listen 0.0.0.0:8092]

It reads `[stream] upstream` (any HTTP MP3 URL; empty = capture's encoded output, `[urls] capture` + /encoded.mp3;
or an Icecast mount) and serves it at
`GET /stream.mp3` (getLiveStream) to every reader: the last `burst_s` of audio first, then live; a reader more than
`max_lag_s` behind is dropped, never waited for. A reader sending `Icy-MetaData: 1` gets the title in the stream every
`metaint` bytes (the ICY convention players read). The bytes are passed through unchanged.

- `setStreamTitle` (admin) sets the title (outputs' stream_titles does, from track.identified).
- `listStreamReaders` (LAN) lists who is reading: user agent, whether from this machine, since when, bytes. Never an
  address: public counts LAN listeners from it.
- The upstream is read again after a gap, with a wait doubling up to 30 s; readers stay connected meanwhile.

Status: green while audio arrives; red while the upstream can't be read (with how long and why)."""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import threading
import time
import urllib.request

import needlestack.contracts as vc

from .fanout import Dropped, Full, Hub

AGENT = "needlestack-stream"
MAX_WAIT_S = 30
TITLE_MAX = 255 * 16 - len("StreamTitle='';")


def icy_block(title):
    """The ICY metadata block for `title` ("" = a zero-length block, the usual between-title byte)."""
    if title is None:
        return b"\x00"
    body = f"StreamTitle='{title}';".encode()[:255 * 16]
    n = -(-len(body) // 16)
    return bytes([n]) + body.ljust(n * 16, b"\x00")


class Icy:
    """Interleaves the title into audio every `metaint` bytes; a changed title is sent once, then empty blocks."""

    def __init__(self, metaint, title):
        self.metaint, self.left, self.sent_title = metaint, metaint, None
        self.title = title

    def frame(self, chunk, title):
        out, i = [], 0
        while i < len(chunk):
            take = min(self.left, len(chunk) - i)
            out.append(chunk[i:i + take])
            i += take
            self.left -= take
            if self.left == 0:
                out.append(icy_block(title if title != self.sent_title else None))
                self.sent_title = title
                self.left = self.metaint
        return b"".join(out)


class Stream:
    def __init__(self, cfg, opener=None, clock=time.time, log=None):
        s = cfg["stream"]
        self.upstream = s["upstream"] or (cfg["urls"]["capture"].rstrip("/") + "/encoded.mp3")
        self.metaint = s["metaint"]
        self.info = {"icy-name": s["name"], "icy-description": s["description"], "icy-genre": s["genre"]}
        self.hub = Hub(burst_s=s["burst_s"], max_lag_s=s["max_lag_s"], max_readers=s["max_readers"])
        self.opener = opener or urllib.request.urlopen
        self.clock, self.log = clock, log or (lambda m: print(m, flush=True))
        self.title, self.title_at = "", None
        self.connected_at = None
        self.down_since, self.down_why = clock(), "not read yet"
        self.stop = threading.Event()

    # ---------- upstream ----------
    def read_upstream(self, once=False):
        wait = 1
        while not self.stop.is_set():
            if not self.upstream:
                self.down_why = "[stream] upstream is empty"
                if once:
                    return
                self.stop.wait(5)
                continue
            try:
                req = urllib.request.Request(self.upstream, headers={"User-Agent": AGENT})
                with self.opener(req, timeout=10) as r:
                    self.log(f"stream: reading {self.upstream}")
                    self.connected_at, wait = self.clock(), 1
                    got = False
                    while not self.stop.is_set():
                        b = r.read1(16384) if hasattr(r, "read1") else r.read(16384)
                        if not b:
                            raise OSError("the upstream ended the stream")
                        if not got:
                            got, self.down_since, self.down_why = True, None, None
                        self.hub.publish(b)
            except Exception as e:                              # down, refused, ended: wait, read again
                if self.down_since is None:
                    self.down_since = self.clock()
                    self.log(f"stream: lost {self.upstream}: {e}")
                self.down_why = f"{type(e).__name__}: {e}"[:200]
                self.connected_at = None
            if once:
                return
            self.stop.wait(wait)
            wait = min(wait * 2, MAX_WAIT_S)

    # ---------- operations ----------
    def set_title(self, body):
        errs = vc.errors("api#/$defs/stream_title", body)
        if errs:
            return 422, {"error": errs[0]}
        t = body["title"].replace("'", "\u2019")[:TITLE_MAX]            # a quote would end StreamTitle early
        self.title, self.title_at = t, self.clock()
        return 200, {"title": t}

    def readers(self):
        return 200, {"readers": self.hub.list()}

    def serve_reader(self, h):
        if h.command == "HEAD":                                  # headers only: not a reader
            h.send_response(200)
            h.send_header("Content-Type", "audio/mpeg")
            h.send_header("Cache-Control", "no-store")
            for k, v in self.info.items():
                if v:
                    h.send_header(k, v)
            h.end_headers()
            return
        try:
            local = ipaddress.ip_address(h.client_address[0]).is_loopback
        except ValueError:
            local = False
        try:
            r = self.hub.add(h.headers.get("User-Agent") or "", local)
        except Full as e:
            return h.send_error(503, str(e))
        icy = Icy(self.metaint, self.title) if h.headers.get("Icy-MetaData", "").strip() == "1" else None
        try:
            h.send_response(200)
            h.send_header("Content-Type", "audio/mpeg")
            h.send_header("Cache-Control", "no-store")
            for k, v in self.info.items():
                if v:
                    h.send_header(k, v)
            if icy:
                h.send_header("icy-metaint", str(self.metaint))
            h.end_headers()
            h.close_connection = True
            while True:
                b = r.get(timeout=30)
                if b is None:                                    # the upstream is quiet: keep waiting
                    continue
                h.wfile.write(icy.frame(b, self.title) if icy else b)
        except (OSError, Dropped):
            pass
        finally:
            self.hub.remove(r)


def component(svc):
    from needlestack.component import Component

    def active():
        hub = svc.hub
        rs = hub.list()
        det = [("upstream", svc.upstream or "(not set)"),
               ("readers", f"{len(rs)} ({sum(1 for r in rs if r['local'])} on this machine)"),
               ("rate", f"{hub.rate_bps() * 8 / 1000:.0f} kbit/s" if svc.down_since is None else "-"),
               ("dropped for falling behind", hub.drops),
               ("title", svc.title or "(none)")]
        for r in sorted(rs, key=lambda r: r["since"])[:8]:
            det.append((f"reader {r['id']}", f"{r['agent'] or '?'}{' (this machine)' if r['local'] else ''}, "
                                             f"{r['bytes'] / 1e6:.1f} MB"))
        if svc.down_since is not None:
            gone = svc.clock() - svc.down_since
            return "red", f"can't read the upstream ({int(gone)} s): {svc.down_why}", det
        return "green", f"streaming to {len(rs)} reader(s)", det
    return Component("stream", active)


def make_handler(svc, token=None, comp=None):
    from needlestack import httpio
    comp = comp or component(svc)

    class H(httpio.Handler):
        protocol_version = "HTTP/1.0"                            # a stream has no length: it ends when it closes
        server_version = "needlestack-stream/0"

        def log_message(self, fmt, *args):
            pass

        def _json(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _dispatch(self):
            if comp.answer(self, token):
                return
            path = self.path.split("?")[0]
            if self.command in ("GET", "HEAD") and path == "/stream.mp3":
                httpio.streaming(self)
                return svc.serve_reader(self)
            if self.command == "GET" and path == "/readers":
                return self._json(*svc.readers())
            if self.command == "POST" and path == "/title":
                auth = self.headers.get("Authorization") or ""
                if not httpio.bearer_ok(auth, token):
                    return self._json(401, {"error": "admin token needed"})
                body, bad = httpio.json_body(self, 4096)
                if bad:
                    return self._json(422 if bad[0] == 400 else bad[0], {"error": bad[1]})
                return self._json(*svc.set_title(body))
            return self._json(404, {"error": "no such operation"})

        do_GET = do_HEAD = do_POST = _dispatch
    return H


def serve(svc, listen="0.0.0.0:8092", token=None, comp=None):
    from http.server import ThreadingHTTPServer
    host, _, port = listen.rpartition(":")
    srv = ThreadingHTTPServer((host or "0.0.0.0", int(port)), make_handler(svc, token, comp))
    srv.daemon_threads = True
    return srv


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m needlestack.stream.server", description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8092"))
    a = ap.parse_args(argv)
    svc = Stream(vc.load_config(a.config))
    threading.Thread(target=svc.read_upstream, daemon=True, name="upstream").start()
    srv = serve(svc, a.listen, os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None)
    print(f"stream on {a.listen}, from {svc.upstream or '(no upstream)'}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
