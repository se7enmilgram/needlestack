"""A transport for needlestack.catalog.http.Http that serves tests/fixtures/sources by URL pattern.

Any URL without a route raises, so the suite can never touch the network. `calls` records every request
(url, headers) so tests can assert politeness (User-Agent, no token in cache keys, rate limits)."""
from __future__ import annotations

import json
import re
from pathlib import Path

DIR = Path(__file__).resolve().parents[1] / "fixtures" / "sources"


class NoRoute(AssertionError):
    pass


class FixtureTransport:
    def __init__(self, routes=None, overrides=None):
        self.routes = [(re.compile(p), t) for p, t in (routes or json.loads((DIR / "routes.json").read_text()))]
        self.overrides = [(re.compile(p), t) for p, t in (overrides or [])]    # tried first: per-test failures
        self.calls = []

    def __call__(self, url, headers, timeout):
        self.calls.append((url, dict(headers)))
        for rx, target in [*self.overrides, *self.routes]:
            if rx.search(url):
                if callable(target):
                    target = target(url)
                if isinstance(target, tuple):              # (status, headers, body)
                    return target
                if isinstance(target, int):
                    return target, {}, b""
                return 200, {}, (DIR / target).read_bytes()
        raise NoRoute(url)
