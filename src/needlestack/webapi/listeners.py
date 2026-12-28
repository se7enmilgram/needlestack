"""Listeners (docs/api.md "web-api"): the /live.mp3 relay, the page player's presence heartbeats, and the count +
coarse places published as `listeners.changed`.

- getStream relays `urls.stream` (Icecast). A small byte-range request is a player probing the resource (Safari
  sends "Range: bytes=0-1" first): it gets the bytes, not a second endless stream. At most `max_streams` at once.
- postPresence (when `presence` is on): {sid, ev: start|hb|stop, t: hls|mp3}. A listener is counted once however
  it listens: a relayed stream opened with ?sid= and that player's heartbeats are the same listener. A heartbeat
  older than PRESENCE_TTL_S no longer counts.
- Listeners on Icecast itself (LAN players) are counted from its status page, less the relay's own connections.
- Places are coarse (`presence_level`: city, region or country) from a GeoIP database when one is configured;
  LAN and tailnet listeners are "home". Addresses never leave this component; `listen_log` (off by default) writes
  one private JSON line per relayed stream (address, GeoIP, network) to the service log for the owner's own logs."""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

PROBE_MAX = 65536
PRESENCE_TTL_S = 60
POLL_S = 10
SID = re.compile(r"^[A-Za-z0-9-]{8,64}$")
ICY = ("content-type", "icy-metaint", "icy-name", "icy-description", "icy-genre", "icy-br", "icy-pub", "icy-url",
       "ice-audio-info")
TAILNET = [ipaddress.ip_network((0x64400000, 10)), ipaddress.ip_network("fd7a:115c:a1e0::/48")]   # CGNAT 100.64/10 (Tailscale)


def home(ip):
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_private or a.is_loopback or a.is_link_local or any(a in n for n in TAILNET)


def open_mmdb(path):
    """A MaxMind-format reader (`maxminddb`, optional), or None."""
    if not path:
        return None
    try:
        import maxminddb
        return maxminddb.open_database(path)
    except Exception as e:                                   # no module, no file: places stay unknown
        print(f"web-api: no GeoIP ({path}: {e})", flush=True)
        return None


class Listeners:
    def __init__(self, api, clock=time.monotonic, opener=urllib.request.urlopen, geo=None, asn=None, log=print,
                 icecast_password=None):
        w = api.cfg["web_api"]
        self.api, self.clock, self.opener, self.log = api, clock, opener, log
        self.presence_on, self.level, self.max_streams = w["presence"], w["presence_level"], w["max_streams"]
        self.listen_log = w["listen_log"]
        self.upstream = api.cfg["urls"]["stream"]
        self.internal = tuple(w["internal_agents"])
        self.ice_user = api.cfg["outputs"]["stream_titles"]["user"]
        self.ice_pw = (icecast_password if icecast_password is not None
                       else os.environ.get("NEEDLESTACK_ICECAST_ADMIN_PASSWORD", ""))
        self.geo = geo if geo is not None else open_mmdb(w["geoip_db"])
        self.asn = asn if asn is not None else open_mmdb(w["asn_db"])
        self.lock = threading.Lock()
        self.streams = {}            # connection -> (listener key, place)
        self.beats = {}              # sid -> (last beat, place)
        self.direct = 0
        self.last = (api.snapshot()["listeners"], api.snapshot()["where"])

    # ---------- places ----------
    def _geo(self, ip):
        try:
            return (self.geo.get(ip) if self.geo else None) or {}
        except Exception:
            return {}

    def place(self, ip):
        if home(ip):
            return "home"
        d = self._geo(ip)
        en = lambda x: (x or {}).get("names", {}).get("en")          # noqa: E731
        cc = (d.get("country") or {}).get("iso_code")
        country, region, city = en(d.get("country")), en((d.get("subdivisions") or [None])[0]), en(d.get("city"))
        tail = "" if cc == "US" else f", {cc}" if cc else ""
        if self.level == "country":
            return country
        if self.level == "city" and city:
            return f"{city}, {region}" if cc == "US" and region else f"{city}{tail}"
        return f"{region}{tail}" if region else country

    # ---------- counting ----------
    def recount(self):
        now = self.clock()
        with self.lock:
            self.beats = {k: v for k, v in self.beats.items() if now - v[0] < PRESENCE_TTL_S}
            sessions = {}
            for key, where in self.streams.values():
                sessions.setdefault(key, where)
            for sid, (_, where) in self.beats.items():
                sessions.setdefault(sid, where)
            places = [w for w in sessions.values() if w] + ["home"] * self.direct
            n = len(sessions) + self.direct
        counts = {}
        for p in places:
            counts[p] = counts.get(p, 0) + 1
        where = [{"place": k, "n": v} for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
        if (n, where) != self.last:
            self.last = (n, where)
            self.api.publish({"v": 1, "type": "listeners.changed", "source": "web-api", "data": {"count": n, "where": where}})
        return n

    def poll_icecast(self):
        """LAN players on Icecast itself. With the admin password: its listener list, less loopback clients (a local
        identifier reading the stream) and internal user agents (``internal_agents``: our own relay, an HLS
        segmenter). Without: its listener total less our own relayed connections (internal pulls then count)."""
        u = urllib.parse.urlsplit(self.upstream)
        if self.ice_pw:
            n = self._listclients(u)
            if n is not None:
                with self.lock:
                    self.direct = n
                return n
        try:
            with self.opener(f"{u.scheme}://{u.netloc}/status-json.xsl", timeout=5) as r:
                src = json.load(r)["icestats"].get("source") or []
        except Exception:
            return None
        src = src if isinstance(src, list) else [src]
        total = sum(int(s.get("listeners") or 0) for s in src if (s.get("listenurl") or "").endswith(u.path))
        with self.lock:
            self.direct = max(0, total - len(self.streams))
        return self.direct

    def _listclients(self, u):
        q = urllib.parse.urlencode({"mount": u.path})
        auth = base64.b64encode(f"{self.ice_user}:{self.ice_pw}".encode()).decode()
        req = urllib.request.Request(f"{u.scheme}://{u.netloc}/admin/listclients?{q}",
                                     headers={"Authorization": "Basic " + auth})
        try:
            with self.opener(req, timeout=5) as r:
                root = ET.fromstring(r.read())
        except Exception:
            return None
        n = 0
        for li in root.iter("listener"):
            if (li.findtext("UserAgent") or "").startswith(self.internal):
                continue
            try:
                if ipaddress.ip_address((li.findtext("IP") or "").strip()).is_loopback:
                    continue
            except ValueError:
                pass
            n += 1
        return n

    def run(self):
        while True:
            self.poll_icecast()
            self.recount()
            time.sleep(POLL_S)

    # ---------- presence ----------
    def beat(self, ip, body):
        """postPresence -> status."""
        if not self.presence_on:
            return 404
        with self.lock:
            if body["ev"] == "stop":
                self.beats.pop(body["sid"], None)
            else:
                self.beats[body["sid"]] = (self.clock(), self.place(ip))
        self.recount()
        return 204

    # ---------- the relay ----------
    def _private(self, event, ip, key, ua, **more):
        if not self.listen_log:
            return
        d = {"event": event, "ip": ip, "session": hashlib.sha256(key.encode()).hexdigest()[:12], "home": home(ip),
             "ua": (ua or "")[:300], **more}
        if not d["home"]:
            g = self._geo(ip)
            en = lambda x: (x or {}).get("names", {}).get("en")      # noqa: E731
            d.update(city=en(g.get("city")), region=en((g.get("subdivisions") or [None])[0]), country=en(g.get("country")))
            try:
                a = (self.asn.get(ip) if self.asn else None) or {}
            except Exception:
                a = {}
            d.update(asn=a.get("autonomous_system_number"), org=a.get("autonomous_system_organization"))
        print("listen " + json.dumps(d, ensure_ascii=False), flush=True)

    def relay(self, h, ip, cors=lambda: None):
        """Answer GET /live.mp3 on BaseHTTPRequestHandler h."""
        rng = (h.headers.get("Range") or "").replace(" ", "").lower()
        if rng.startswith("bytes=0-") and rng[8:].isdigit() and int(rng[8:]) < PROBE_MAX:
            try:
                with self.opener(self.upstream, timeout=8) as up:
                    data = up.read(int(rng[8:]) + 1)
            except Exception:
                return h.send_error(503, "Stream unavailable")
            h.send_response(206)
            h.send_header("Content-Type", "audio/mpeg")
            h.send_header("Content-Range", f"bytes 0-{len(data) - 1}/*")
            h.send_header("Content-Length", str(len(data)))
            cors()
            h.end_headers()
            h.wfile.write(data)
            return
        with self.lock:
            if len(self.streams) >= self.max_streams:
                return h.send_error(503, "Too many listeners right now")
        hdrs = {"User-Agent": "needlestack-relay"}
        if h.headers.get("Icy-MetaData"):
            hdrs["Icy-MetaData"] = h.headers["Icy-MetaData"]
        try:
            up = self.opener(urllib.request.Request(self.upstream, headers=hdrs), timeout=10)
        except Exception:
            return h.send_error(503, "Stream unavailable")
        cid = id(h)
        sid = (urllib.parse.parse_qs(urllib.parse.urlsplit(h.path).query).get("sid") or [""])[0]
        key = sid if SID.match(sid) else h.headers.get("X-Playback-Session-Id") or f"conn-{cid}"
        t0, sent = time.time(), 0
        self._private("listen_start", ip, key, h.headers.get("User-Agent"))
        try:
            h.send_response(200)
            for k, v in up.headers.items():
                if k.lower() in ICY:
                    h.send_header(k, v)
            h.send_header("Cache-Control", "no-store")
            cors()
            h.end_headers()
            h.close_connection = True
            with self.lock:
                self.streams[cid] = (key, self.place(ip))
            self.recount()
            while chunk := up.read1(16384):
                h.wfile.write(chunk)
                sent += len(chunk)
        except OSError:                                   # the listener went away, or Icecast restarted
            pass
        finally:
            up.close()
            with self.lock:
                self.streams.pop(cid, None)
            self.recount()
            self._private("listen_end", ip, key, h.headers.get("User-Agent"), duration_s=round(time.time() - t0, 1), bytes=sent)
