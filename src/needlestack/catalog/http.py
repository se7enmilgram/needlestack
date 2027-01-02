"""Polite HTTP for metadata sources: a User-Agent with a contact (MusicBrainz and Discogs require one), a minimum gap
between requests per host, retries on 429/5xx and timeouts (honouring a Retry-After of up to MAX_RETRY_AFTER_S; a
longer one is a SourceError: that source is skipped for now), and a response cache in the catalog store.

Only http(s) is fetched, a redirect only to http(s), and a response is read to at most MAX_BYTES (a cover art URL
comes from a source's answer: it must not point the catalog at a file, an FTP server or an endless body).

Offline fails fast: a host that can't be reached at all (no DNS, connection refused, no route) is not retried, and is
not asked again for DOWN_S; connecting gives up after CONNECT_S.

The transport is injectable: tests pass a fixture transport, so nothing in the test suite touches the network."""
from __future__ import annotations

import errno
import http.client
import json
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from needlestack import __version__

GAPS = {"musicbrainz.org": 1.1, "api.discogs.com": 2.5, "coverartarchive.org": 0.0, "itunes.apple.com": 3.0,
        "en.wikipedia.org": 1.0, "upload.wikimedia.org": 0.0}   # seconds between requests
RETRY = (429, 500, 502, 503, 504)
CACHE_S = 30 * 86400
CONNECT_S = 5                     # connecting (DNS + TCP + TLS); reading a response may take the longer `timeout`
DOWN_S = 60                       # a host found unreachable isn't asked again for this long
MAX_RETRY_AFTER_S = 60            # a longer Retry-After isn't waited out: the source is unavailable for now
MAX_BYTES = 20 << 20               # the most read of any response (the largest cover art is a few MB)
SCHEMES = ("http", "https")
UNREACHABLE = {errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN, errno.EHOSTDOWN, errno.EADDRNOTAVAIL,
               errno.ECONNREFUSED}


class SourceError(RuntimeError):
    """A source couldn't answer (offline, refused, malformed). The catalog carries on with the next source."""


def unreachable(e):
    """The host can't be reached at all (no DNS, refused, no route): retrying won't help. A timeout or a dropped
    connection might, so those aren't."""
    why = getattr(e, "reason", None) if isinstance(e, urllib.error.URLError) else e
    if isinstance(why, (socket.gaierror, ConnectionRefusedError)):
        return True
    return isinstance(why, OSError) and not isinstance(why, TimeoutError) and why.errno in UNREACHABLE


class _Connect:
    """A connection that connects within CONNECT_S, then reads with the request's own timeout."""

    def connect(self):
        read, self.timeout = self.timeout, min(CONNECT_S, self.timeout or CONNECT_S)
        try:
            super().connect()
        finally:
            self.timeout = read
        self.sock.settimeout(read)


class _HTTPConn(_Connect, http.client.HTTPConnection):
    pass


class _HTTPSConn(_Connect, http.client.HTTPSConnection):
    pass


class _HTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_HTTPConn, req)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_HTTPSConn, req, context=self._context)


class _Redirect(urllib.request.HTTPRedirectHandler):
    """A redirect is followed only to http(s) (urllib alone would follow one to ftp)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        if urllib.parse.urlsplit(target).scheme.lower() not in SCHEMES:
            raise SourceError(f"{urllib.parse.urlsplit(req.full_url).hostname}: redirected to a non-http(s) URL")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_HTTPHandler, _HTTPSHandler, _Redirect)


def capped(r, host, limit=MAX_BYTES):
    """A response's body, read to at most `limit` bytes; SourceError when it is longer."""
    n = (r.headers.get("Content-Length") or "").strip() if r.headers else ""
    if n.isdigit() and int(n) > limit:
        raise SourceError(f"{host}: response too large ({int(n)} bytes; at most {limit})")
    body = r.read(limit + 1)
    if len(body) > limit:
        raise SourceError(f"{host}: response too large (over {limit} bytes)")
    return body


def urllib_transport(url, headers, timeout):
    req = urllib.request.Request(url, headers=headers)
    host = urllib.parse.urlsplit(url).hostname
    try:
        with _opener.open(req, timeout=timeout) as r:
            return r.status, dict(r.headers), capped(r, host)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), capped(e, host, 1 << 16) if e.fp else b""


def user_agent(contact):
    return f"Needlestack/{__version__} ( {contact} )"


class Http:
    def __init__(self, contact, store=None, transport=urllib_transport, gaps=None, sleep=time.sleep,
                 monotonic=time.monotonic, attempts=4, cache_s=CACHE_S, timeout=30):
        self.ua, self.store, self.transport = user_agent(contact), store, transport
        self.gaps = {**GAPS, **(gaps or {})}
        self.sleep, self.monotonic, self.attempts, self.cache_s, self.timeout = sleep, monotonic, attempts, cache_s, timeout
        self._last, self._down = {}, {}    # host -> when it was last found unreachable
        self.offline = None               # a reason: nothing is ever sent ([catalog] lookups = [])
        self.requests = 0                 # network requests made (cache hits don't count)
        self._gate = threading.Lock()

    def _wait(self, host):
        with self._gate:                  # the feed follower and a lookup can ask at once: the gap holds across threads
            gap = self.gaps.get(host, 1.0)
            if host in self._last:
                left = gap - (self.monotonic() - self._last[host])
                if left > 0:
                    self.sleep(left)
            self._last[host] = self.monotonic()

    def get(self, url, headers=None, cache=True):
        """-> bytes, or None for 404. Raises SourceError when the source can't answer (or isn't http(s), or answers
        more than MAX_BYTES)."""
        u = urllib.parse.urlsplit(url or "")
        host = u.hostname
        if u.scheme.lower() not in SCHEMES or not host:
            raise SourceError(f"not an http(s) URL: {(url or '')[:80]!r}")
        if self.offline:
            raise SourceError(f"{host}: not asked ({self.offline})")
        down = self._down.get(host)
        if down is not None and self.monotonic() - down[0] < DOWN_S:
            raise SourceError(f"{host}: unreachable ({down[1]}; not asked again for {DOWN_S} s)")
        hdrs = {"User-Agent": self.ua, **(headers or {})}
        for attempt in range(self.attempts):
            self._wait(host)
            self.requests += 1
            try:
                status, rh, body = self.transport(url, hdrs, self.timeout)
            except (OSError, TimeoutError) as e:
                if unreachable(e):                       # offline: say so at once, don't wait through the retries
                    why = str(getattr(e, "reason", None) or e) or type(e).__name__
                    self._down[host] = (self.monotonic(), why)
                    raise SourceError(f"{host}: unreachable ({why})") from None
                status, rh, body, err = None, {}, b"", e
            if status is not None:
                self._down.pop(host, None)
            if status == 200:
                if len(body) > MAX_BYTES:                # a transport that doesn't cap its read
                    raise SourceError(f"{host}: response too large (over {MAX_BYTES} bytes)")
                return body
            if status == 404:
                return None
            if status is not None and status not in RETRY:
                raise SourceError(f"{host}: HTTP {status}")
            if attempt + 1 < self.attempts:
                ra = {k.lower(): v for k, v in rh.items()}.get("retry-after", "").strip()
                wait = float(ra) if ra.replace(".", "", 1).isdigit() else 2.0 * (attempt + 1)
                if wait > MAX_RETRY_AFTER_S:
                    raise SourceError(f"{host}: HTTP {status}, asks to wait {ra} s (more than {MAX_RETRY_AFTER_S})")
                self.sleep(wait)
        raise SourceError(f"{host}: unavailable ({'HTTP ' + str(status) if status else type(err).__name__})")

    def json(self, url, headers=None, cache_key=None):
        """GET JSON through the store's cache (keyed by cache_key, so credentials never end up in a key).
        None for 404 (also cached)."""
        key = cache_key or url
        if self.store is not None:
            hit = self.store.cache_get(key, max_age_s=self.cache_s)
            if hit is not None:
                return json.loads(hit)
        body = self.get(url, headers)
        try:
            text = "null" if body is None else body.decode("utf-8")
            doc = json.loads(text)
        except ValueError:                                  # incl. UnicodeDecodeError
            raise SourceError(f"{urllib.parse.urlsplit(url).hostname}: not JSON") from None
        if self.store is not None:
            self.store.cache_put(key, text)
        return doc
