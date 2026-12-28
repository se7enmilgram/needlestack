"""Polite HTTP for metadata sources: a User-Agent with a contact (MusicBrainz and Discogs require one), a minimum gap
between requests per host, retries on 429/5xx (honouring Retry-After), and a response cache in the catalog store.

The transport is injectable: tests pass a fixture transport, so nothing in the test suite touches the network."""
from __future__ import annotations

import json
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


class SourceError(RuntimeError):
    """A source couldn't answer (offline, refused, malformed). The catalog carries on with the next source."""


def urllib_transport(url, headers, timeout):
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read() if e.fp else b""


def user_agent(contact):
    return f"Needlestack/{__version__} ( {contact} )"


class Http:
    def __init__(self, contact, store=None, transport=urllib_transport, gaps=None, sleep=time.sleep,
                 monotonic=time.monotonic, attempts=4, cache_s=CACHE_S, timeout=30):
        self.ua, self.store, self.transport = user_agent(contact), store, transport
        self.gaps = {**GAPS, **(gaps or {})}
        self.sleep, self.monotonic, self.attempts, self.cache_s, self.timeout = sleep, monotonic, attempts, cache_s, timeout
        self._last = {}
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
        """-> bytes, or None for 404. Raises SourceError when the source can't answer."""
        host = urllib.parse.urlsplit(url).hostname
        hdrs = {"User-Agent": self.ua, **(headers or {})}
        for attempt in range(self.attempts):
            self._wait(host)
            self.requests += 1
            try:
                status, rh, body = self.transport(url, hdrs, self.timeout)
            except (OSError, TimeoutError) as e:
                status, rh, body, err = None, {}, b"", e
            if status == 200:
                return body
            if status == 404:
                return None
            if status is not None and status not in RETRY:
                raise SourceError(f"{host}: HTTP {status}")
            if attempt + 1 < self.attempts:
                ra = {k.lower(): v for k, v in rh.items()}.get("retry-after", "")
                self.sleep(float(ra) if ra.replace(".", "", 1).isdigit() else 2.0 * (attempt + 1))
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
