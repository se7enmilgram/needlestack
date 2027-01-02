"""public: the one component meant to face the internet (decision 77).

    python -m needlestack.public.server --config needlestack.toml [--listen 0.0.0.0:8094] [--status-listen 0.0.0.0:8095]

Everything else (web-api, catalog, console...) stays on the LAN. This component holds no state of its own beyond
listeners: it follows web-api's private event feed and gives the internet a trimmed copy.

- ``GET /api/now`` (getPublicNow): web-api's /now, only the fields the ``public_now`` schema names (``PUBLIC``: an
  allowlist, so a field added to /now stays private until the schema says otherwise).
- ``GET /api/events`` (getPublicEvents): SSE of that document: ``event: now`` on every change (and on connect),
  ``event: ping`` every 15 s. Never the event log itself.
- ``POST /api/requests``, ``POST /api/requests/{id}/vote`` (postPublicRequest, postPublicVote): forwarded to
  web-api's LAN operations with the listener's address (X-Forwarded-For) and ``X-Listener``; the party rules are
  web-api's.
- ``POST /api/presence`` (postPresence), ``GET /live.mp3`` (getStream): listeners.py; the count and coarse places
  go to web-api as ``listeners.changed``.
- ``POST /api/visit`` (postVisit): a page visit, one private log line (visits.py, decision 84).
- ``GET /api/plays.json`` (getPublicPlays): the catalog's play statistics, kept here like recently played (re-read
  with If-None-Match after a play changes and every ``recent_s``), with an ETag; cached a minute.
- ``GET /hls/{name}`` (getHls): the hls component's playlist and segments from ``[public] hls_dir`` (read-only;
  decision 85), any origin, CDN cache headers, Range.
- ``GET /recent.rss`` (getRecent): recently identified tracks.
- ``GET /...`` (getSite): the site bundle from ``[public] site_dir`` with Surrogate-Key / Surrogate-Control
  (site.py). Empty ``site_dir`` = the page lives elsewhere (GitHub Pages): 404 here.

Component status (/component/...) is answered on ``--status-listen`` only, never on the public port. Of the above,
only ``exposure.public_operations`` answer (404 otherwise); the limits are in docs/public.md "What it enforces".
Tokens: NEEDLESTACK_PUBLIC_TOKEN (web-api trusts this component's X-Forwarded-For and its listeners.changed and
listener.joined with it; it is not an admin token; its status port's actions take it too: component.ACTION_TOKENS).
NEEDLESTACK_PURGE_TOKEN for [public.purge]. Never the admin token."""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import needlestack.contracts as vc
from needlestack import feeds, httpio

from .listeners import Listeners
from .site import Site, surrogate_control
from .visits import Visits

MAX_BODY = 16 * 1024
PING_S = 15
MAX_CONNECTIONS = 1000  # connections at once, a thread each (followers, streams and requests); past it a bare 503
MAX_LIVE = 500         # /api/events followers: a thread each
LIVE_PER_NET = 20      # of them from one network (an IPv6 /64): a party on one Wi-Fi, not a script taking them all
PUBLIC = tuple(vc.schema("api")["$defs"]["public_now"]["propertyNames"]["enum"])   # /now's fields the internet sees
PLAY_STATS = {"track.identified", "play.labelled", "play.rejected", "play.restored", "record.detached"}
RECENT_DELAY_S = 5.0   # after an identification, ask the catalog this much later (it follows the feed every few s)
VOTE = re.compile(r"^/api/requests/([^/]{1,300})/vote$")
# /hls/* (getHls, decision 85): the hls component's playlist and segments. Any origin may play it; a CDN keeps
# segments (epoch-numbered, never reused) for an hour and the playlist for 2 s.
HLS = re.compile(r"^/hls/([A-Za-z0-9][A-Za-z0-9_-]{0,63}\.(m3u8|ts))$")
HLS_CORS = (("Access-Control-Allow-Origin", "*"), ("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS"),
            ("Access-Control-Allow-Headers", "Range"),
            ("Access-Control-Expose-Headers", "Content-Length, Content-Range, Age, Date"),
            ("Access-Control-Max-Age", "86400"), ("Timing-Allow-Origin", "*"))
HLS_TYPES = {
    "m3u8": ("application/vnd.apple.mpegurl",
             (("Cache-Control", "no-cache"), ("Surrogate-Control", "max-age=2"), ("Surrogate-Key", "hls hls-playlist"))),
    "ts": ("video/mp2t", (("Cache-Control", "public, max-age=3599, immutable"), ("Surrogate-Control", "max-age=3599"),
                          ("Surrogate-Key", "hls hls-segment")))}
RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")
# operationIds by path, for exposure.public_operations (the rest: getHls, postPublicVote, getSite)
GETS = {"/api/now": "getPublicNow", "/api/events": "getPublicEvents", "/live.mp3": "getStream",
        "/recent.rss": "getRecent", "/api/plays.json": "getPublicPlays"}
POSTS = {"/api/requests": "postPublicRequest", "/api/presence": "postPresence", "/api/visit": "postVisit"}


XFF_WARN_S = 3600      # status warns this long after a private peer's X-Forwarded-For was ignored


def _private(ip):
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    a = a.ipv4_mapped or a if a.version == 6 else a
    return a.is_private or a.is_loopback


def byte_range(header, size):
    """A single Range header -> (start, end) inclusive, None for no/ignored range, or False when unsatisfiable."""
    m = RANGE.match((header or "").strip())
    if not m or not (m.group(1) or m.group(2)):
        return None
    a, b = m.group(1), m.group(2)
    if not a:
        n = int(b)
        return (max(0, size - n), size - 1) if n and size else False
    start, end = int(a), min(int(b), size - 1) if b else size - 1
    return (start, end) if start < size and start <= end else False


def project(now):
    """web-api's /now -> what the internet sees: the public_now schema's fields, nothing else."""
    return {k: now[k] for k in PUBLIC if k in now}


def http_call(base, method, path, body=None, headers=None, timeout=10, with_headers=False):
    """-> (status, parsed JSON or None); with_headers: (status, (parsed JSON or None, headers))."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={**({"Content-Type": "application/json"} if data else {}), **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            doc = json.loads(raw) if raw else None
            return (r.status, (doc, dict(r.headers))) if with_headers else (r.status, doc)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            doc = json.loads(raw) if raw else None
        except ValueError:
            doc = None
        return (e.code, (doc, dict(e.headers))) if with_headers else (e.code, doc)


class Public:
    def __init__(self, cfg, public_token=None, call=http_call, clock=time.time, opener=None, purger=None, log=print):
        self.cfg, self.call, self.clock, self.log = cfg, call, clock, log
        self.web = cfg["urls"]["web_api"].rstrip("/")
        self.token = public_token
        self.now, self.seq = None, None
        self.feed_error, self.feed_at = None, None
        self.cat = cfg["urls"]["catalog"].rstrip("/")
        self.recent, self.recent_tag, self.recent_error = [], None, None
        self.plays, self.plays_tag, self.plays_error = None, None, None
        self.recent_delay, self._recent_due = RECENT_DELAY_S, threading.Event()
        self._lock = threading.Lock()
        self._clients = set()
        self._dirty = threading.Event()
        self._publish_down = False
        self.gateway = None                 # --trust-gateway: the Docker bridge's address, trusted like a proxy
        self.trust_gateway = False
        self.xff_ignored = None             # (peer, when): a private peer's X-Forwarded-For that wasn't believed
        self.listeners = Listeners(self, log=log, **({"opener": opener} if opener else {}))
        self.geo_dl = None
        if cfg["public"]["geoip_download"]:                  # decision 91: places data kept current here
            from .geoip import GeoDownloads
            self.geo_dl = GeoDownloads(cfg["public"]["data"], on_new=self._geo_new, log=log)
        self.visits = Visits(cfg, log=log)
        p = cfg["public"]
        self.site = Site(p["site_dir"], p["data"], p["browser_ttl_s"], p["surrogate_ttl_s"], purger=purger,
                         scan_s=p["purge"]["scan_s"], log=log, swr_s=p["stale_while_revalidate_s"],
                         sie_s=p["stale_if_error_s"]) if p["site_dir"] else None

    # ---------- what Listeners needs of its host ----------
    def _geo_new(self, db, path):
        """A new month's database is in place: use it now (explicit geoip_db / asn_db paths win)."""
        from .listeners import open_mmdb
        p = self.cfg["public"]
        if db == "city" and not p["geoip_db"]:
            self.listeners.geo = open_mmdb(path)
        elif db == "asn" and not p["asn_db"]:
            self.listeners.asn = open_mmdb(path)

    def snapshot(self):
        with self._lock:
            n = self.now or vc.empty_now()
            return {"listeners": n.get("listeners", 0), "where": n.get("where", [])}

    def publish(self, event):
        """listeners.changed / listener.joined -> web-api (the public token; it accepts nothing else from us). -> False
        when it didn't get there (the count is sent again later), None when there is nowhere to send it. Never
        raises: web-api being away must not break a stream or a heartbeat."""
        if not self.token:
            self.log("public: no NEEDLESTACK_PUBLIC_TOKEN: listener counts stay here")
            return None
        try:
            st, out = self.call(self.web, "POST", "/events", event, {"Authorization": f"Bearer {self.token}"})
        except Exception as e:                       # web-api away (URLError, timeout)
            if not self._publish_down:               # once per outage, not once per retry
                self.log(f"public: {event['type']} not sent: {type(e).__name__}: {e}")
            self._publish_down = True
            return False
        self._publish_down = False
        if st >= 300:
            self.log(f"public: {event['type']} refused: {st} {out}")
            return False if st >= 500 else None      # a refusal isn't retried: sending it again won't help
        return True

    # ---------- following web-api ----------
    def refresh(self):
        st, out = self.call(self.web, "GET", "/now")
        if st != 200 or not isinstance(out, dict):
            raise RuntimeError(f"web-api /now answered {st}")
        doc = project(out)
        with self._lock:
            changed = doc != self.now
            self.now, self.feed_at, self.feed_error = doc, self.clock(), None
            self.seq = out.get("seq") or 0      # /now's, not the highest seen: a new web-api log starts at 1 again
            clients = list(self._clients) if changed else []
        for q in clients:
            try:
                q.put_nowait(doc)
            except queue.Full:
                q.dead = True
        return changed

    def take(self, events):
        """Remember the position; an identification -> ask the catalog for recently played soon."""
        for ev in events:
            self.seq = max(self.seq or 0, ev["seq"])
            if ev["type"] in PLAY_STATS:
                self._recent_due.set()

    def fetch_recent(self):
        """Recently played from the catalog (getRecentTracks): a 304 when nothing changed. -> True if it changed."""
        st, out = self.call(self.cat, "GET", "/recent-tracks", None,
                            {"If-None-Match": self.recent_tag} if self.recent_tag else None)
        if st == 304:
            self.recent_error = None
            return False
        if st != 200 or not isinstance(out, dict) or vc.errors("api#/$defs/recent_tracks", out):
            raise RuntimeError(f"the catalog's /recent-tracks answered {st}")
        with self._lock:
            self.recent, self.recent_tag, self.recent_error = out["tracks"], f'"{out["version"]}"', None
        return True

    def fetch_plays(self):
        """Play statistics from the catalog (getPlays, ETag): a 304 when nothing changed. -> True if they changed."""
        st, out = self.call(self.cat, "GET", "/plays.json", None,
                            {"If-None-Match": self.plays_tag} if self.plays_tag else None, with_headers=True)
        code, body, hdrs = st, out[0], out[1]
        if code == 304:
            self.plays_error = None
            return False
        if code != 200 or not isinstance(body, dict) or vc.errors("plays", body):
            raise RuntimeError(f"the catalog's /plays.json answered {code}")
        with self._lock:
            self.plays, self.plays_tag, self.plays_error = body, hdrs.get("ETag"), None
        return True

    def _recent_loop(self):
        due = True                                 # once at start
        while True:
            if due:
                time.sleep(self.recent_delay)      # the catalog reads the feed every few seconds
            try:
                self.fetch_recent()
            except Exception as e:
                self.recent_error = f"{type(e).__name__}: {e}"
            try:
                self.fetch_plays()
            except Exception as e:
                self.plays_error = f"{type(e).__name__}: {e}"
            due = self._recent_due.wait(self.cfg["public"]["recent_s"])
            self._recent_due.clear()

    def follow(self, sse_open=None):
        """Forever: /now (state and its seq), then web-api's SSE from that seq; any event -> refresh /now (coalesced).
        Latest only: nothing is replayed (recently played comes from the catalog)."""
        sse_open = sse_open or (lambda url: urllib.request.urlopen(
            urllib.request.Request(url, headers={"Accept": "text/event-stream"}), timeout=60))
        threading.Thread(target=self._refresher, daemon=True).start()
        threading.Thread(target=self._recent_loop, daemon=True, name="public-recent").start()
        while True:
            try:
                self.refresh()
                with sse_open(f"{self.web}/events?since={self.seq or 0}") as r:
                    data = []
                    for raw in r:
                        line = raw.decode("utf-8", "replace").rstrip("\r\n")
                        if line.startswith("data:"):
                            data.append(line[5:].lstrip())
                        elif not line and data:
                            self.take([json.loads("\n".join(data))])
                            data = []
                            self._dirty.set()
            except Exception as e:
                with self._lock:
                    self.feed_error = f"{type(e).__name__}: {e}"
                time.sleep(3)

    def _refresher(self):
        while True:
            self._dirty.wait()
            time.sleep(0.2)                       # a burst of events -> one /now
            self._dirty.clear()
            try:
                self.refresh()
            except Exception as e:
                with self._lock:
                    self.feed_error = f"{type(e).__name__}: {e}"

    def public_now(self):
        with self._lock:
            return json.loads(json.dumps(self.now)) if self.now is not None else None

    def subscribe(self, ip=None):
        """A live follower's queue, or None when MAX_LIVE already follow, or LIVE_PER_NET from ip's network."""
        q = queue.Queue(maxsize=100)
        q.dead, q.net = False, httpio.net_key(ip)
        with self._lock:
            if len(self._clients) >= MAX_LIVE or sum(c.net == q.net for c in self._clients) >= LIVE_PER_NET:
                return None
            self._clients.add(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._clients.discard(q)

    def recent_rss(self):
        base = self.cfg["public"]["base_url"] or "/"
        with self._lock:
            items = list(self.recent)
        return feeds.render_rss(items, self.cfg["site"]["title"], base)

    # ---------- forwarded requests ----------
    def forward(self, path, body, ip, listener):
        hdrs = {"X-Forwarded-For": ip}
        if listener:
            hdrs["X-Listener"] = listener
        if self.token:
            hdrs["Authorization"] = f"Bearer {self.token}"
        try:
            st, out = self.call(self.web, "POST", path, body, hdrs)
            return st, out if out is not None else {}
        except Exception:
            return 503, {"error": "The turntable can't take requests right now."}


def component(pub):
    from needlestack.component import Component

    def active():
        det = [("following", pub.web), ("event", pub.seq), ("recently played from", pub.cat),
               ("live clients", len(pub._clients)),
               ("site", pub.site.root if pub.site else "elsewhere (pages)"),
               ("hls", pub.cfg["public"]["hls_dir"] or "not served here")]
        if pub.trust_gateway:
            det.append(("trusted gateway", pub.gateway or "none found"))
        if pub.feed_error:
            return "red", f"web-api's feed can't be read ({pub.feed_error})", det
        if pub.trust_gateway and not pub.gateway:
            return "yellow", ("--trust-gateway, but this container has no default gateway: every listener "
                              "behind the Docker proxy counts as one network"), det
        ign = pub.xff_ignored
        if ign and pub.clock() - ign[1] < XFF_WARN_S:
            return "yellow", (f"X-Forwarded-For from {ign[0]} ignored (not in [public] trusted_proxies): every "
                              f"listener it forwards counts as one network, at home (docs/public.md)"), det
        if pub.now is None:
            return "yellow", "starting: no state from web-api yet", det
        geo = pub.geo_dl.check() if pub.geo_dl else None
        if geo:
            det.append(("places data", geo[1], geo[0]))
        if pub.recent_error:
            return "yellow", f"recently played can't be read from the catalog ({pub.recent_error})", det
        if pub.plays_error:
            return "yellow", f"play statistics can't be read from the catalog ({pub.plays_error})", det
        if pub.site and pub.site.purge_error:
            return "yellow", f"cache purge failing: {pub.site.purge_error}", det
        if geo and geo[0] != "green":
            return "yellow", f"listener places: {geo[1]}", det
        return "green", f"serving; {len(pub._clients)} following live", det
    from needlestack.component import Action
    acts = [Action("purge", "Purge what changed", pub.site.purge_now)] if pub.site and pub.site.purger else []
    if pub.geo_dl:
        acts.append(pub.geo_dl.action())
    return Component("public", active, actions=acts)


def make_handler(pub: Public):
    cors = set(pub.cfg["exposure"]["cors_origins"])
    proxies = [ipaddress.ip_network(n, strict=False) for n in pub.cfg["public"]["trusted_proxies"]]
    if pub.gateway:
        proxies.append(ipaddress.ip_network(pub.gateway))
    ops = {(o["method"], o["path"]): o for o in vc.operations() if o["component"] == "public"}
    exposed = set(pub.cfg["exposure"]["public_operations"])      # the rest of public's operations answer 404

    class H(httpio.Handler):
        server_version = "needlestack-public/0"
        cross_site_check = False           # the internet's component: CORS ([exposure] cors_origins) decides
        host_check = False                 # it answers the internet by name (Funnel, a CDN)

        def log_message(self, fmt, *args):
            pass

        def _cors(self):
            o = self.headers.get("Origin")
            if o and o in cors:
                self.send_header("Access-Control-Allow-Origin", o)
            if cors:
                self.send_header("Vary", "Origin")

        def _send(self, code, body=b"", ctype="application/json", extra=()):
            if isinstance(body, (dict, list)):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            if not any(k == "Cache-Control" for k, _ in extra):
                self.send_header("Cache-Control", "no-store")
            self._cors()
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _err(self, code, msg):
            self._send(code, {"error": msg})

        def _ip(self):
            peer, fwd = self.client_address[0], self.headers.get("X-Forwarded-For")
            if fwd and not httpio.in_networks(peer, proxies) and _private(peer):
                pub.xff_ignored = (peer, pub.clock())    # a proxy we don't trust: status says so
            return httpio.client_ip(peer, fwd, proxies)

        def _listener(self):
            from needlestack.webapi.party import LISTENER
            x = self.headers.get("X-Listener") or ""
            return x if LISTENER.match(x) else None

        def _body(self, kind):
            body, bad = httpio.json_body(self, MAX_BODY)
            if bad:
                self._err(*bad)
                return None
            if kind and vc.errors(kind, body):
                self._err(422, "request doesn't match the contract")
                return None
            return body

        def do_OPTIONS(self):
            if urlsplit(self.path).path.startswith("/hls/"):
                return self._hls_send(204, b"", None, (("Cache-Control", "public, max-age=86400"),
                                                        ("Surrogate-Control", "max-age=86400")))
            self.send_response(204)
            self._cors()
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Listener")
            self.send_header("Access-Control-Max-Age", "86400")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            path = urlsplit(self.path).path
            op = GETS.get(path) or ("getHls" if path == "/hls" or path.startswith("/hls/") else
                                    None if path.startswith(("/api/", "/component/")) else "getSite")
            if op not in exposed:
                return self._err(404, "no such operation")
            if path == "/api/now":
                n = pub.public_now()
                return self._send(200, n) if n is not None else self._err(503, "starting")
            if path == "/api/events":
                return self._sse()
            if path == "/live.mp3":
                if self.command == "HEAD":                       # never a listener: no upstream, no slot
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/mpeg")
                    self.send_header("Cache-Control", "no-store")
                    self._cors()
                    self.end_headers()
                    return
                return pub.listeners.relay(self, self._ip(), self._cors)
            if path == "/recent.rss":
                p = pub.cfg["public"]
                return self._send(200, pub.recent_rss(), "application/rss+xml; charset=utf-8", (
                    ("Cache-Control", "public, max-age=60"), ("Surrogate-Key", "site feed"),
                    ("Surrogate-Control", surrogate_control(60, p["stale_while_revalidate_s"], p["stale_if_error_s"]))))
            if path == "/api/plays.json":
                return self._plays()
            if path == "/hls" or path.startswith("/hls/"):
                return self._hls(path)
            if path.startswith("/api/") or path.startswith("/component/"):
                return self._err(404, "no such operation")
            if not pub.site:
                return self._err(404, "the page is published elsewhere")
            return pub.site.answer(self, path)

        def do_POST(self):
            path = urlsplit(self.path).path
            m = VOTE.match(path)
            if (POSTS.get(path) or ("postPublicVote" if m else None)) not in exposed:
                return self._err(404, "no such operation")
            if path == "/api/requests":
                b = self._body(ops[("POST", "/api/requests")]["request"])
                return b is None or self._send(*pub.forward("/requests", b, self._ip(), self._listener()))
            if m:
                _, bad = httpio.json_body(self, MAX_BODY)        # a vote has no body: any one is read, not forwarded
                if bad:
                    return self._err(*bad)
                return self._send(*pub.forward(f"/requests/{m.group(1)}/vote", None, self._ip(), self._listener()))
            if path == "/api/presence":
                b = self._body(ops[("POST", "/api/presence")]["request"])
                if b is not None:
                    code = pub.listeners.beat(self._ip(), b, self.headers.get("User-Agent"))
                    self._send(code, b"" if code == 204 else {"error": "presence is off"})
                return
            if path == "/api/visit":
                b = self._body(ops[("POST", "/api/visit")]["request"])
                if b is not None:
                    code = pub.visits.visit(self._ip(), self.headers.get("User-Agent"), b)
                    self._send(code, b"" if code == 204 else {"error": "visits are off"})
                return
            self._err(404, "no such operation")

        def _plays(self):
            with pub._lock:
                doc, tag = pub.plays, pub.plays_tag
            if doc is None:
                return self._err(503, "play statistics haven't been read from the catalog yet")
            extra = [("Cache-Control", "public, max-age=60")] + ([("ETag", tag)] if tag else [])
            if tag and self.headers.get("If-None-Match") == tag:
                return self._send(304, b"", extra=extra)
            self._send(200, doc, extra=extra)

        # ---------- /hls/* ----------
        def _hls_send(self, code, body, ctype, extra=()):
            self.send_response(code)
            if ctype:
                self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in HLS_CORS + tuple(extra):
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD" and body:
                self.wfile.write(body)

        def _hls_err(self, code, text):
            self._hls_send(code, f"{code} {text}".encode(), "text/plain; charset=utf-8",
                           (("Cache-Control", "no-store"), ("Surrogate-Control", "max-age=1")))

        def _hls(self, path):
            import email.utils
            d = pub.cfg["public"]["hls_dir"]
            m = HLS.match(path)
            if not d or not m:
                return self._hls_err(404, "Not Found")
            ctype, extra = HLS_TYPES[m.group(2)]
            try:
                with open(os.path.join(d, m.group(1)), "rb") as fh:
                    st = os.fstat(fh.fileno())
                    body = fh.read()
            except OSError:
                return self._hls_err(404, "Not Found")
            etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
            extra = extra + (("Last-Modified", email.utils.formatdate(st.st_mtime, usegmt=True)), ("ETag", etag),
                             ("Accept-Ranges", "bytes"))
            if self.headers.get("If-None-Match") == etag:
                return self._hls_send(304, b"", None, extra)
            r = byte_range(self.headers.get("Range"), len(body))
            if r is False:
                return self._hls_send(416, b"", None, (("Content-Range", f"bytes */{len(body)}"),
                                                        ("Cache-Control", "no-store")))
            if r:
                return self._hls_send(206, body[r[0]:r[1] + 1], ctype,
                                      extra + (("Content-Range", f"bytes {r[0]}-{r[1]}/{len(body)}"),))
            self._hls_send(200, body, ctype, extra)

        def _sse(self):
            if self.command == "HEAD":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self._cors()
                self.end_headers()
                return
            q = pub.subscribe(self._ip())
            if q is None:
                return self._err(503, "too many following live: try again in a minute")
            httpio.streaming(self)
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Accel-Buffering", "no")
                self._cors()
                self.end_headers()
                self.close_connection = True
                self.wfile.write(b"retry: 3000\n\n")
                n = pub.public_now()
                if n is not None:
                    self._now(n)
                self.wfile.flush()
                while not q.dead:
                    try:
                        self._now(q.get(timeout=PING_S))
                    except queue.Empty:
                        self.wfile.write(b"event: ping\ndata: {}\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass
            finally:
                pub.unsubscribe(q)

        def _now(self, doc):
            self.wfile.write(f"id: {doc.get('seq', 0)}\nevent: now\ndata: {json.dumps(doc)}\n\n".encode())

    return H


def serve(pub, listen="0.0.0.0:8094"):
    host, _, port = listen.rpartition(":")
    return httpio.Server((host or "0.0.0.0", int(port)), make_handler(pub), max_connections=MAX_CONNECTIONS)


def status_server(pub, listen):
    """The status port: its actions take the public token this component holds anyway, never the admin token (the
    internet-facing process doesn't get one: component.ACTION_TOKENS)."""
    from needlestack.component import serve as serve_status
    return serve_status(component(pub), listen, pub.token, "public token")


def main():
    ap = argparse.ArgumentParser(description="Needlestack public: the only internet-facing component")
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8094"))
    ap.add_argument("--status-listen", default=os.environ.get("NEEDLESTACK_STATUS_LISTEN", "0.0.0.0:8095"))
    ap.add_argument("--trust-gateway", action="store_true", default=os.environ.get("NEEDLESTACK_TRUST_GATEWAY") == "1",
                    help="believe X-Forwarded-For from this container's default gateway (Compose: docker-proxy, "
                         "in front of a proxy on the host; docs/public.md). Env NEEDLESTACK_TRUST_GATEWAY=1")
    a = ap.parse_args()
    cfg = vc.load_config(a.config)
    from .site import purger_from
    pub = Public(cfg, public_token=os.environ.get("NEEDLESTACK_PUBLIC_TOKEN") or None,
                 purger=purger_from(cfg["public"]["purge"], os.environ), log=lambda m: print(m, flush=True))
    if a.trust_gateway:
        pub.trust_gateway, pub.gateway = True, httpio.default_gateway()
        print(f"public: trusting X-Forwarded-For from the gateway {pub.gateway or '(none found)'}", flush=True)
    threading.Thread(target=pub.follow, daemon=True).start()
    threading.Thread(target=pub.listeners.run, daemon=True).start()
    if pub.geo_dl:
        threading.Thread(target=pub.geo_dl.run, daemon=True, name="geoip").start()
    if pub.site:
        threading.Thread(target=pub.site.watch, daemon=True).start()
    if a.status_listen:
        st = status_server(pub, a.status_listen)
        threading.Thread(target=st.serve_forever, daemon=True).start()
    srv = serve(pub, a.listen)
    print(f"public on {a.listen} (status {a.status_listen}), following {pub.web}, "
          f"site {cfg['public']['site_dir'] or 'elsewhere'}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
