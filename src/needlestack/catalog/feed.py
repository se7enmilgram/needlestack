"""The catalog follows web-api's event feed (GET /events?since=<seq>).

- Play events are kept in the catalog's own database, so play counts outlive web-api's retention (14 days by default).
- A side that ends unlabelled (play.ended, status pending) becomes a question: "What was playing at 19:06?
  (4 tracks, 3 min)". A later play.labelled for that play answers it.
- It follows with the shared follower (needlestack.follow): the position (feed_seq) is kept in the catalog's own
  database beside the plays, and it starts from the beginning of the log (it needs every event). If web-api has
  already purged events the catalog never saw, the gap is counted (feed_missed), logged the shared way, and the
  catalog shows yellow for a day: those plays are missing from the counts.
- An event is kept once, known by what it says (``store.feed_key``: ts, type, source, data), not by its seq: a new
  web-api log, or an older copy of it, hands out seqs the catalog already holds for other events, and those count.

Events are read tolerantly (needlestack.contracts.receive_event): unknown types are skipped."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from needlestack.follow import Follower, KvPosition

KEEP = {"play.started", "track.started", "track.identified", "play.ended", "play.labelled", "play.rejected",
        "play.restored", "record.detached"}
PLAY_STATS = {"track.identified", "play.labelled", "play.rejected", "play.restored", "record.detached"}


def http_fetch(web_api, limit=500):
    from needlestack.follow import http_fetch as fetch
    return fetch(web_api, timeout=15)


def prompt_for(started_ts, tracks, duration_s, tz):
    when = datetime.fromisoformat(started_ts.replace("Z", "+00:00")).astimezone(ZoneInfo(tz)).strftime("%H:%M")
    mins = max(1, round(duration_s / 60))
    return f"What was playing at {when}? ({tracks} track{'s' if tracks != 1 else ''}, {mins} min)"


def local_tracks(play_events, side="A"):
    """Tracks for a local: record from a play's gaps: one per track.started, lengths from the offsets."""
    starts = sorted((e["data"]["offset_s"], e["data"]["index"]) for e in play_events if e["type"] == "track.started")
    end = next((e["data"]["duration_s"] for e in play_events if e["type"] == "play.ended"), None)
    out = []
    for i, (off, _) in enumerate(starts):
        nxt = starts[i + 1][0] if i + 1 < len(starts) else end
        out.append({"n": f"{side}{i + 1}", "title": f"Track {i + 1}", "len": round(nxt - off, 1) if nxt else None})
    return out or [{"n": f"{side}1", "title": "Track 1", "len": end}]


class _Catalog:
    """The catalog as a consumer: every event to on_event; play stats rebuilt once per step if they moved."""

    def __init__(self, svc):
        self.svc, self.changed = svc, False

    def offer(self, ev):
        self.changed |= bool(self.svc.on_event(ev))

    def done(self):
        if self.changed:
            self.changed = False
            self.svc.plays_changed()


class FeedFollower(Follower):
    """needs every event: from the start of the log, position in the catalog's kv table. step() raises on fetch
    errors (the caller retries later)."""

    def __init__(self, service, fetch, log=None):
        st = service.store
        super().__init__(fetch, [_Catalog(service)], KvPosition(st.kv_get, st.kv_set), first="start", name="catalog",
                         log=log or (lambda m: print(m, flush=True)), raise_errors=True)
        self.svc = service
