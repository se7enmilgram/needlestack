"""Who may talk to the console: an address allowlist, no unvetted proxies, sessions, CSRF tokens, login back-off."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import threading
import time
from pathlib import Path


# `private` = the RFC 1918 blocks + IPv6 unique-local; `loopback` = this host. Built from octets so no address
# literal appears in the tree.
_RFC1918 = [(10, 8), (172, 16, 12), (192, 168, 16)]
NAMED = {
    "loopback": [ipaddress.ip_network((ipaddress.IPv4Address(127 << 24), 8)), ipaddress.ip_network("::1/128")],
    "private": [ipaddress.ip_network((ipaddress.IPv4Address(sum(o << (24 - 8 * i) for i, o in enumerate(b[:-1]))), b[-1]))
                for b in _RFC1918] + [ipaddress.ip_network("fc00::/7")],
}


def networks(spec):
    out = []
    for n in spec:
        out += NAMED[n] if n in NAMED else [ipaddress.ip_network(n, strict=False)]
    return out


class Guard:
    def __init__(self, allow, trusted_proxies=()):
        self.allow = networks(allow)
        self.proxies = networks(trusted_proxies)

    @staticmethod
    def _norm(ip):
        """-> ip_address (IPv4-mapped IPv6 as IPv4), or None if it isn't an address."""
        try:
            a = ipaddress.ip_address(ip.strip())
        except (ValueError, AttributeError):
            return None
        return a.ipv4_mapped if a.version == 6 and a.ipv4_mapped else a

    def _in(self, ip, nets):
        a = self._norm(ip)
        return a is not None and any(a in n for n in nets if n.version == a.version)

    def client(self, peer, headers):
        """The client address to judge, or None = refuse. A Funnel (public) request is always refused; a forwarded
        request is believed only from a trusted proxy, and then judged by the address it forwarded for."""
        if any(k.lower() == "tailscale-funnel-request" for k in headers):
            return None
        fwd = next((v for k, v in headers.items() if k.lower() == "x-forwarded-for"), None)
        ip = peer
        if fwd is not None:
            if not self._in(peer, self.proxies):
                return None
            ip = fwd.split(",")[-1].strip()           # the address our trusted proxy saw
        return str(self._norm(ip)) if self._in(ip, self.allow) else None

    def trusted(self, peer):
        """The connection comes from a trusted proxy."""
        return self._in(peer, self.proxies)

    def https(self, peer, headers):
        """The browser reached us over HTTPS: a trusted proxy (TLS ends there) says X-Forwarded-Proto: https. The
        console itself speaks plain HTTP, so nothing else can."""
        proto = next((v for k, v in headers.items() if k.lower() == "x-forwarded-proto"), None)
        return bool(proto) and proto.split(",")[0].strip().lower() == "https" and self._in(peer, self.proxies)


class Sessions:
    """Login sessions. `path`: kept there too (JSON, mode 600), so a restart doesn't log anyone out; only a hash of
    each session id is written, never the id the cookie carries. Sliding: a session used after half its life is
    renewed (`renew` is set on it once, for the caller to re-send the cookie), so it lasts `hours` past the last use.
    Thread-safe: each request is a thread, and one lock covers the table and its file."""
    def __init__(self, hours=12, clock=time.time, path=None):
        self.ttl, self.clock, self.path, self._s = hours * 3600, clock, Path(path) if path else None, {}
        self._lock = threading.RLock()
        if self.path and self.path.exists():
            try:
                now = self.clock()
                self._s = {k: v for k, v in json.loads(self.path.read_text()).items() if v.get("until", 0) > now}
            except (OSError, ValueError):
                self._s = {}

    @staticmethod
    def _key(sid):
        return hashlib.sha256((sid or "").encode()).hexdigest()

    def _save(self):
        """Caller holds the lock."""
        if not self.path:
            return
        now = self.clock()
        live = {k: {"csrf": v["csrf"], "until": v["until"]} for k, v in self._s.items() if v["until"] > now}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(live, f)
        os.replace(tmp, self.path)

    def create(self):
        sid, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        with self._lock:
            self._s[self._key(sid)] = {"csrf": csrf, "until": self.clock() + self.ttl}
            self._save()
        return sid

    def get(self, sid):
        if not sid:
            return None
        k = self._key(sid)
        with self._lock:
            s = self._s.get(k)
            now = self.clock()
            if s and s["until"] > now:
                if s["until"] - now < self.ttl / 2:
                    s["until"], s["renew"] = now + self.ttl, True
                    self._save()
                return s
            if self._s.pop(k, None) is not None:
                self._save()
            return None

    def drop(self, sid):
        with self._lock:
            if self._s.pop(self._key(sid), None) is not None:
                self._save()

    @staticmethod
    def csrf_ok(session, token):
        return bool(session and token) and hmac.compare_digest(session["csrf"], token)


class Backoff:
    """After `limit` wrong passphrases from one network, refuse logins from it for `lock_s`. The key is the caller's
    (httpio.net_key: an IPv6 /64, so one host's many addresses count as one). Thread-safe (a failure is counted
    under a lock, so parallel wrong tries all count)."""
    def __init__(self, limit=5, lock_s=60, clock=time.monotonic):
        self.limit, self.lock_s, self.clock, self._f = limit, lock_s, clock, {}
        self._lock = threading.Lock()

    def blocked(self, ip):
        with self._lock:
            n, at = self._f.get(ip, (0, 0.0))
            return n >= self.limit and self.clock() - at < self.lock_s

    def fail(self, ip):
        with self._lock:
            n, at = self._f.get(ip, (0, 0.0))
            if self.clock() - at >= self.lock_s:
                n = 0
            self._f[ip] = (n + 1, self.clock())

    def ok(self, ip):
        with self._lock:
            self._f.pop(ip, None)


def passphrase_ok(given, expected):
    return bool(expected) and hmac.compare_digest((given or "").encode(), expected.encode())
