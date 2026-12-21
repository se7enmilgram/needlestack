"""Event sources for the panel. A source has poll() -> [event] (contract-valid, in order). FeedSource reads
web-api's event feed (getEvents); overlays can supply their own (e.g. an adapter for another identifier)."""
from __future__ import annotations

from needlestack import cli

REPLAY = 300   # on start, fold this many recent events: the panel comes up showing what's playing now


class FeedSource:
    def __init__(self, web_api, call=cli.call):
        self.base, self._call, self.since = web_api, call, None

    def poll(self):
        if self.since is None:
            st, out = self._call(self.base, "GET", "/events?since=0&limit=1", None, None, timeout=10)
            if st != 200:
                return []
            self.since = max(out.get("oldest_seq", 1) - 1, out.get("last_seq", 0) - REPLAY, 0)
        st, out = self._call(self.base, "GET", f"/events?since={self.since}&limit=500", None, None, timeout=10)
        if st != 200 or not out:
            return []
        evs = out.get("events") or []
        if evs:
            self.since = evs[-1]["seq"]
        return evs
