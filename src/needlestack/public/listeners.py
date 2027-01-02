"""Listeners (docs/public.md): the /live.mp3 relay, the page player's presence heartbeats, and the count +
coarse places published as `listeners.changed`.

- getStream relays `urls.stream` (Icecast). A small byte-range request is a player probing the resource (Safari
  sends "Range: bytes=0-1" first): it gets the bytes (kept PROBE_CACHE_S for the next probe), not a second endless
  stream. At most `max_streams` upstream connections at once, probes included, and STREAMS_PER_NET from one
  network (an IPv6 /64).
- postPresence (when `presence` is on): {sid, ev: start|hb|stop, t: hls|mp3}. A listener is counted once however
  it listens: a relayed stream opened with ?sid= and that player's heartbeats are the same listener. A heartbeat
  older than PRESENCE_TTL_S no longer counts. At most MAX_BEATS heartbeat sids count, SIDS_PER_NET from one network;
  more are answered 204 and not counted. `listeners.changed` goes out at most every CHANGED_EVERY_S (the last
  count always follows).
- LAN players reading the stream directly are counted from the stream component's listStreamReaders (decision 106;
  `stream_readers = icecast`: Icecast's listener list or status page), less our own readers (`internal_agents`) and
  readers on the stream's own machine.
- Places are coarse (`presence_level`: city, region or country) from a GeoIP database when one is configured;
  LAN and tailnet listeners are "home". Addresses never leave this component.
- Sessions (decision 84): every listener, however it listens (the page's heartbeats, a relayed stream, both), is one
  session. An outside listener present `join_s` is published as `listener.joined` (batched over `batch_s`; one per
  network per `quiet_s`, the network a salted hash of its address), never with an address. `listen_log` (off by
  default) writes one PRIVATE JSON line per session start and end (address, GeoIP, network, how long) to the
  service log, or to a syslog server (`listen_syslog`), for the owner's own logs. Sessions, quiet timers and the
  salt survive a restart (<data>/listeners.json): a restart neither pushes current listeners again nor loses their
  start; a session that ended while we were down is closed at its last-seen time."""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
import secrets
import socket
import threading
import time
from datetime import datetime
from pathlib import Path
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from needlestack.httpio import net_key, streaming

PROBE_MAX = 65536
PROBE_CACHE_S = 30
MAX_BEATS = 1000
SIDS_PER_NET = 20            # a party on one Wi-Fi, not a script's thousand sids
STREAMS_PER_NET = 8
CHANGED_EVERY_S = 5.0        # each change is a web-api event: a burst of them is one
AGENT = "needlestack-public"  # not needlestack-relay: the stream component keeps slots for the relay component
PRESENCE_TTL_S = 60
POLL_S = 10
RESUME_S = 60                # after a restart, a session seen this recently goes on (no new push, no new start)
MAX_SESSIONS = 500
TEST_UA = re.compile(r"selftest|listenlog-deploytest|HeadlessChrome", re.I)      # never pushed for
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


def downloaded(w, db):
    """The database public downloaded itself ([public] geoip_download, decision 91), if it's there; else ""."""
    p = Path(w["data"]) / "geo" / f"dbip-{db}-lite.mmdb"
    return str(p) if w["geoip_download"] and p.exists() else ""


def open_mmdb(path):
    """A MaxMind-format reader (`maxminddb`, optional), or None."""
    if not path:
        return None
    try:
        import maxminddb
        return maxminddb.open_database(path)
    except Exception as e:                                   # no module, no file: places stay unknown
        print(f"public: no GeoIP ({path}: {e})", flush=True)
        return None


class Listeners:
    def __init__(self, api, clock=time.monotonic, opener=urllib.request.urlopen, geo=None, asn=None, log=print,
                 icecast_password=None, wall=time.time, state=None, send_syslog=None, changed_every_s=CHANGED_EVERY_S):
        w = api.cfg["public"]
        self.api, self.clock, self.opener, self.log, self.wall = api, clock, opener, log, wall
        self.presence_on, self.level, self.max_streams = w["presence"], w["presence_level"], w["max_streams"]
        self.listen_log = w["listen_log"]
        self.upstream = api.cfg["urls"]["stream"]
        self.internal = tuple(w["internal_agents"])
        self.readers_from = w["stream_readers"]
        self.ice_user = api.cfg["outputs"]["stream_titles"]["user"]
        self.ice_pw = (icecast_password if icecast_password is not None
                       else os.environ.get("NEEDLESTACK_ICECAST_ADMIN_PASSWORD", ""))
        self.geo = geo if geo is not None else open_mmdb(w["geoip_db"] or downloaded(w, "city"))
        self.asn = asn if asn is not None else open_mmdb(w["asn_db"] or downloaded(w, "asn"))
        self.lock = threading.Lock()
        self.streams = {}            # connection -> (listener key, place)
        self.slots = {}              # connection -> network: every upstream connection open, probes included
        self.probe = (None, b"")     # (when, the stream's first bytes) for the next probe
        self.beats = {}              # sid -> (last beat, place, network)
        self.direct = 0
        self.last = (api.snapshot()["listeners"], api.snapshot()["where"])     # as last published
        self.changed_every_s, self._published, self._later = changed_every_s, None, None
        self.join_s, self.quiet_s, self.batch_s = w["join_s"], w["quiet_s"], w["batch_s"]
        self.syslog, self.tag = w["listen_syslog"], w["listen_tag"]
        self.send_syslog = send_syslog or _send_syslog
        self.sessions = {}           # listener key -> session (decision 84)
        self.quiet = {}              # network hash -> wall time an outside listener there was last heard
        self.pending = {"since": None, "places": []}
        self.state = Path(state) if state else Path(w["data"]) / "listeners.json"
        self.salt, self._save_failed = None, False
        self._load()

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
            for sid, (_, where, _) in self.beats.items():
                sessions.setdefault(sid, where)
            places = [w for w in sessions.values() if w] + ["home"] * self.direct
            n = len(sessions) + self.direct
            counts = {}
            for p in places:
                counts[p] = counts.get(p, 0) + 1
            where = [{"place": k, "n": v} for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
            if (n, where) == self.last:
                return n
            wait = 0 if self._published is None else self._published + self.changed_every_s - now
            if wait > 0:                                 # too soon: publish what it is then
                if self._later is None:
                    self._later = threading.Timer(min(wait, self.changed_every_s), self._flush)
                    self._later.daemon = True
                    self._later.start()
                return n
            before, self.last, self._published = self.last, (n, where), now
        try:
            ok = self.api.publish({"v": 1, "type": "listeners.changed", "source": "public",
                                   "data": {"count": n, "where": where}})
        except Exception as e:                           # never let web-api break a stream or a heartbeat
            self.log(f"public: listeners.changed: {e!r}")
            ok = False
        if ok is False:                                  # not sent: run's next poll sends it again
            with self.lock:
                if self.last == (n, where):
                    self.last = before
        return n

    def _flush(self):
        with self.lock:
            self._later = None
        try:
            self.recount()
        except Exception as e:                           # web-api away: the next change (or run's poll) retries
            self.log(f"public: listeners.changed: {e!r}")

    def poll_readers(self):
        """LAN players reading the stream directly: the stream component's readers, or Icecast's (poll_icecast)."""
        if self.readers_from == "icecast":
            return self.poll_icecast()
        u = urllib.parse.urlsplit(self.upstream)
        try:
            with self.opener(f"{u.scheme}://{u.netloc}/readers", timeout=5) as r:
                readers = json.load(r)["readers"]
        except Exception:
            return None
        n = sum(1 for x in readers if not x["local"] and not (x["agent"] or "").startswith(self.internal))
        with self.lock:
            self.direct = n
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
            for step in (self.poll_readers, self.recount, self.tick):
                try:
                    step()
                except Exception as e:                   # never stop counting over one failure
                    self.log(f"public: listeners ({step.__name__}): {e!r}")
            time.sleep(POLL_S)

    # ---------- presence ----------
    def beat(self, ip, body, ua=None):
        """postPresence -> status."""
        if not self.presence_on:
            return 404
        net, now, sid = net_key(ip), self.clock(), body["sid"]
        with self.lock:
            if body["ev"] == "stop":
                self.beats.pop(sid, None)
            else:
                if sid not in self.beats:
                    live = [v[2] for v in self.beats.values() if now - v[0] < PRESENCE_TTL_S]
                    if len(live) >= MAX_BEATS or live.count(net) >= SIDS_PER_NET:
                        return 204                       # not counted; a beacon never hears back
                self.beats[sid] = (now, self.place(ip), net)
                self._touch(sid, ip, ua, body["t"])
        self.recount()
        return 204

    # ---------- sessions: joins and the private listen log (decision 84) ----------
    def _touch(self, key, ip, ua, transport):
        """Caller holds the lock."""
        s = self.sessions.get(key)
        if s is None:
            if len(self.sessions) >= MAX_SESSIONS:
                return None
            s = self.sessions[key] = {"ip": ip, "ua": "", "transport": transport, "first": self.clock(),
                                      "start": None, "joined": False, "bytes": 0}
        s.pop("resume_until", None)
        s["seen"] = self.wall()
        if ip:
            s["ip"] = ip
        if ua:
            s["ua"] = ua[:300]
        s["transport"] = s["transport"] or transport
        return s

    def _net(self, ip):
        return hashlib.sha256((self.salt + ip).encode()).hexdigest()[:16]

    def _info(self, key, s):
        ip = s["ip"] or ""
        d = {"ip": ip, "session": hashlib.sha256(key.encode()).hexdigest()[:12], "home": home(ip), "ua": s["ua"],
             "transport": s["transport"], "via": "public"}
        if d["home"]:
            return d
        g = self._geo(ip)
        en = lambda x: (x or {}).get("names", {}).get("en")          # noqa: E731
        loc = g.get("location") or {}
        d.update(city=en(g.get("city")), region=en((g.get("subdivisions") or [None])[0]), country=en(g.get("country")),
                 cc=(g.get("country") or {}).get("iso_code"), lat=loc.get("latitude"), lon=loc.get("longitude"))
        try:
            a = (self.asn.get(ip) if self.asn else None) or {}
        except Exception:
            a = {}
        d.update(asn=a.get("autonomous_system_number"), org=a.get("autonomous_system_organization"))
        return d

    def _private(self, event, info):
        line = json.dumps({"event": event, **info}, ensure_ascii=False)
        if not self.syslog:
            return self.log(line)
        try:
            self.send_syslog(self.syslog, self.tag, line)
        except OSError as e:
            self.log(f"public: listen log to {self.syslog} failed: {e}")

    def tick(self):
        """Start and end sessions, publish joins: every POLL_S (run)."""
        now, wall = self.clock(), self.wall()
        logs, joined, changed = [], None, False
        with self.lock:
            live = {k for k, _ in self.streams.values()} | {k for k, v in self.beats.items() if now - v[0] < PRESENCE_TTL_S}
            for k in list(self.sessions):
                s = self.sessions[k]
                if k not in live and wall >= s.get("resume_until", 0):
                    if s["start"] is not None:
                        logs.append(("listen_end", dict(self._info(k, s), duration_s=round(s["seen"] - s["start"], 1),
                                                        bytes=s["bytes"], start=_iso(s["start"]))))
                    del self.sessions[k]
                    changed = True
                    continue
                if k in live:
                    s["seen"] = wall
                if self.listen_log and s["start"] is None and s["ip"]:
                    s["start"], changed = wall, True
                    logs.append(("listen_start", self._info(k, s)))
                if not s["ip"] or home(s["ip"]):
                    continue
                h = self._net(s["ip"])
                if s["joined"]:
                    self.quiet[h] = wall                     # still listening: the quiet window stays open
                elif now - s["first"] >= self.join_s:
                    s["joined"], changed = True, True
                    last, self.quiet[h] = self.quiet.get(h), wall
                    if (last is None or wall - last > self.quiet_s) and not TEST_UA.search(s["ua"]):
                        self.pending["since"] = self.pending["since"] or now
                        self.pending["places"].append(self.place(s["ip"]) or "somewhere")
            for h in [h for h, t in self.quiet.items() if wall - t > self.quiet_s]:
                del self.quiet[h]
                changed = True
            if self.pending["since"] is not None and now - self.pending["since"] >= self.batch_s:
                joined = {"new": len(self.pending["places"]), "places": self.pending["places"], "count": self.last[0]}
                self.pending = {"since": None, "places": []}
            if changed or self.sessions:
                self._save()
        for ev, info in logs:
            self._private(ev, info)
        if joined:
            try:
                self.api.publish({"v": 1, "type": "listener.joined", "source": "public", "data": joined})
            except Exception as e:
                self.log(f"public: listener.joined: {e!r}")
        return joined

    def _save(self):
        """Caller holds the lock."""
        wall, now = self.wall(), self.clock()
        doc = {"salt": self.salt, "quiet": self.quiet,
               "sessions": {k: {**{x: s[x] for x in ("ip", "ua", "transport", "start", "joined", "bytes")},
                                "first_wall": wall - (now - s["first"]), "seen": s.get("seen", wall)}
                            for k, s in self.sessions.items()}}
        try:
            self.state.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state.with_name(self.state.name + ".tmp")
            tmp.write_text(json.dumps(doc))
            os.replace(tmp, self.state)
            self._save_failed = False
        except OSError as e:
            if not self._save_failed:
                self.log(f"public: can't keep listener sessions in {self.state}: {e}")
            self._save_failed = True

    def _load(self):
        try:
            doc = json.loads(self.state.read_text())
        except (OSError, ValueError):
            doc = {}
        self.salt = doc.get("salt") or secrets.token_hex(16)
        wall, now = self.wall(), self.clock()
        self.quiet = {h: t for h, t in (doc.get("quiet") or {}).items() if wall - t <= self.quiet_s}
        ended = []
        for k, d in (doc.get("sessions") or {}).items():
            s = {x: d.get(x) for x in ("ip", "ua", "transport", "start")}
            s.update(joined=bool(d.get("joined")), bytes=d.get("bytes") or 0, seen=d.get("seen") or wall,
                     first=now - (wall - (d.get("first_wall") or wall)), ua=d.get("ua") or "")
            if wall - s["seen"] <= RESUME_S:
                s["resume_until"] = s["seen"] + RESUME_S         # it goes on if it beats or streams again by then
                self.sessions[k] = s
            elif s["start"] is not None:                         # ended while we were down: close its log entry
                ended.append(("listen_end", dict(self._info(k, s), duration_s=round(s["seen"] - s["start"], 1),
                                                 bytes=s["bytes"], start=_iso(s["start"]), recovered=True)))
        for ev, info in ended:
            self._private(ev, info)

    # ---------- the relay ----------

    def relay(self, h, ip, cors=lambda: None):
        """Answer GET /live.mp3 on BaseHTTPRequestHandler h."""
        rng = (h.headers.get("Range") or "").replace(" ", "").lower()
        cid = id(h)
        if rng.startswith("bytes=0-") and rng[8:].isdigit() and int(rng[8:]) < PROBE_MAX:
            want = int(rng[8:]) + 1
            with self.lock:
                at, data = self.probe
            if at is None or self.clock() - at > PROBE_CACHE_S or len(data) < want:
                if not self._reserve(cid, ip):
                    return h.send_error(503, "Too many listeners right now")
                try:
                    with self.opener(urllib.request.Request(self.upstream, headers={"User-Agent": AGENT}),
                                     timeout=8) as up:
                        data = up.read(want)
                except Exception:
                    return h.send_error(503, "Stream unavailable")
                finally:
                    self._release(cid)
                with self.lock:
                    self.probe = (self.clock(), data)
            data = data[:want]
            if not data:                                 # nothing came: there are no bytes 0-N to answer with
                return h.send_error(503, "Stream unavailable")
            h.send_response(206)
            h.send_header("Content-Type", "audio/mpeg")
            h.send_header("Content-Range", f"bytes 0-{len(data) - 1}/*")
            h.send_header("Content-Length", str(len(data)))
            cors()
            h.end_headers()
            h.wfile.write(data)
            return
        if not self._reserve(cid, ip):
            return h.send_error(503, "Too many listeners right now")
        hdrs = {"User-Agent": AGENT}
        if h.headers.get("Icy-MetaData"):
            hdrs["Icy-MetaData"] = h.headers["Icy-MetaData"]
        try:
            up = self.opener(urllib.request.Request(self.upstream, headers=hdrs), timeout=10)
        except Exception:
            self._release(cid)
            return h.send_error(503, "Stream unavailable")
        sid = (urllib.parse.parse_qs(urllib.parse.urlsplit(h.path).query).get("sid") or [""])[0]
        key = sid if SID.match(sid) else h.headers.get("X-Playback-Session-Id") or f"conn-{cid}"
        sent = 0
        try:
            h.send_response(200)
            for k, v in up.headers.items():
                if k.lower() in ICY:
                    h.send_header(k, v)
            h.send_header("Cache-Control", "no-store")
            cors()
            h.end_headers()
            streaming(h)
            with self.lock:
                self.streams[cid] = (key, self.place(ip))
                self._touch(key, ip, h.headers.get("User-Agent"), "mp3")
            self.recount()
            while chunk := up.read1(16384):
                h.wfile.write(chunk)
                sent += len(chunk)
        except OSError:                                   # the listener went away, or Icecast restarted
            pass
        finally:
            up.close()
            self._release(cid)
            with self.lock:
                self.streams.pop(cid, None)
                s = self.sessions.get(key)
                if s is not None:
                    s["bytes"] += sent
                    s["seen"] = self.wall()
            self.recount()


    def _reserve(self, cid, ip):
        """Take an upstream connection slot for `ip` (check and take under one lock) -> False when none is left."""
        net = net_key(ip)
        with self.lock:
            if len(self.slots) >= self.max_streams or list(self.slots.values()).count(net) >= STREAMS_PER_NET:
                return False
            self.slots[cid] = net
            return True

    def _release(self, cid):
        with self.lock:
            self.slots.pop(cid, None)


def _iso(wall):
    return datetime.fromtimestamp(wall).astimezone().isoformat(timespec="seconds")


def _send_syslog(target, tag, line):
    """One RFC 3164 line over TCP (host:port): what an rsyslog in front of Loki takes."""
    host, port = target.rsplit(":", 1)
    msg = "<134>%s %s %s: %s\n" % (datetime.now().astimezone().isoformat(timespec="microseconds"),
                                   socket.gethostname(), tag, line)
    with socket.create_connection((host, int(port)), timeout=5) as s:
        s.sendall(msg.encode())
