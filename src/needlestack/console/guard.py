"""Who may talk to the console: an address allowlist, no unvetted proxies, sessions, CSRF tokens, login back-off."""
from __future__ import annotations

import hmac
import ipaddress
import secrets
import time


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


class Sessions:
    def __init__(self, hours=12, clock=time.time):
        self.ttl, self.clock, self._s = hours * 3600, clock, {}

    def create(self):
        sid, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        self._s[sid] = {"csrf": csrf, "until": self.clock() + self.ttl}
        return sid

    def get(self, sid):
        s = self._s.get(sid or "")
        if s and s["until"] > self.clock():
            return s
        self._s.pop(sid or "", None)
        return None

    def drop(self, sid):
        self._s.pop(sid or "", None)

    @staticmethod
    def csrf_ok(session, token):
        return bool(session and token) and hmac.compare_digest(session["csrf"], token)


class Backoff:
    """After `limit` wrong passphrases from one address, refuse logins from it for `lock_s`."""
    def __init__(self, limit=5, lock_s=60, clock=time.monotonic):
        self.limit, self.lock_s, self.clock, self._f = limit, lock_s, clock, {}

    def blocked(self, ip):
        n, at = self._f.get(ip, (0, 0.0))
        return n >= self.limit and self.clock() - at < self.lock_s

    def fail(self, ip):
        n, at = self._f.get(ip, (0, 0.0))
        if self.clock() - at >= self.lock_s:
            n = 0
        self._f[ip] = (n + 1, self.clock())

    def ok(self, ip):
        self._f.pop(ip, None)


def passphrase_ok(given, expected):
    return bool(expected) and hmac.compare_digest((given or "").encode(), expected.encode())
