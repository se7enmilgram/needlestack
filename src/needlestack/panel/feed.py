"""Event sources for the panel. A source has poll() -> [event] (contract-valid, in order), and may have start() ->
a `now` document to begin from (None = not reachable yet; the host asks again). FeedSource reads web-api: GET /now,
then the event feed (getEvents) from that document's seq, so nothing is replayed. Overlays can supply their own
source (e.g. an adapter for another identifier); one without start() is followed from its first event."""
from __future__ import annotations

from needlestack import cli


class FeedSource:
    def __init__(self, web_api, call=cli.call):
        self.base, self._call, self.since, self.log = web_api, call, None, None

    def start(self):
        st, out = self._call(self.base, "GET", "/now", None, None, timeout=10)
        if st != 200 or not isinstance(out, dict) or "seq" not in out:
            return None
        self.since = out["seq"]
        return out

    def poll(self):
        if self.since is None:
            return []
        st, out = self._call(self.base, "GET", f"/events?since={self.since}&limit=500", None, None, timeout=10)
        if st != 200 or not out:
            return []
        log, last = out.get("log"), out.get("last_seq")
        if (self.log and log and log != self.log) or (last is not None and self.since > last):
            self.since, self.log = last, log            # another log, or an older copy of it: carry on from its end
            return []
        self.log = log or self.log
        evs = out.get("events") or []
        if evs:
            self.since = evs[-1]["seq"]
        return evs
