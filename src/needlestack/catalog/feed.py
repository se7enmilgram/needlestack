"""The catalog follows web-api's event feed (GET /events?since=<seq>).

- Play events are kept in the catalog's own database, so play counts outlive web-api's retention (14 days by default).
- A side that ends unlabelled (play.ended, status pending) becomes a question: "What was playing at 19:06?
  (4 tracks, 3 min)". A later play.labelled for that play answers it.
- The cursor (last seq handled) is kept with the data, so a restart resumes where it stopped. If web-api has already
  purged events the catalog never saw, the gap is counted and logged: those plays are missing from the counts.

Events are read tolerantly (needlestack.contracts.receive_event): unknown types are skipped."""
from __future__ import annotations

import json
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

import needlestack.contracts as vc

KEEP = {"play.started", "track.started", "track.identified", "play.ended", "play.labelled", "play.rejected",
        "play.restored", "record.detached"}
PLAY_STATS = {"track.identified", "play.labelled", "play.rejected", "play.restored", "record.detached"}


def http_fetch(web_api, limit=500):
    def fetch(since):
        with urllib.request.urlopen(f"{web_api.rstrip('/')}/events?since={since}&limit={limit}", timeout=15) as r:
            return json.loads(r.read())
    return fetch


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


class FeedFollower:
    def __init__(self, service, fetch):
        self.svc, self.fetch = service, fetch

    def step(self, max_pages=20):
        """Read what's new; -> events handled. Raises on fetch errors (the caller retries later)."""
        store = self.svc.store
        handled, changed = 0, False
        for _ in range(max_pages):
            cursor = int(store.kv_get("feed_seq", "0"))
            page = self.fetch(cursor)
            vc.validate("api#/$defs/events_page", page, mode="tolerant")
            if page["oldest_seq"] > cursor + 1 and page["events"]:
                missed = page["oldest_seq"] - cursor - 1
                store.kv_set("feed_missed", str(int(store.kv_get("feed_missed", "0")) + missed))
                print(f"catalog: {missed} event(s) before seq {page['oldest_seq']} were purged by web-api before the "
                      f"catalog read them; their plays are missing from the counts", flush=True)
            for raw in page["events"]:
                ev = vc.receive_event(raw)
                if ev is not None:
                    changed |= self.svc.on_event(ev)
                store.kv_set("feed_seq", str(raw["seq"]))
                handled += 1
            if len(page["events"]) == 0 or page["events"][-1]["seq"] >= page["last_seq"]:
                break
        if changed:
            self.svc.plays_changed()
        return handled
