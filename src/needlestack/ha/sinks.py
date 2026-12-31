"""Home Assistant webhooks, as sinks on the event feed (docs/ha.md, decision 90).

Each is on when its webhook is configured; the bodies are what HA's automations expect, unchanged from the site
outputs they came from:

  HaNowPlaying    now playing: {"event": "track", artist, title, album, image, notify} and {"event": "clear",
                  "reason": "gap" | "side_over"}. HA's own automation sends any phone push (notify=False for a guess).
  ShelfLight      a light over the turntables: white once a side is over, blink stages getting more urgent while the
                  silence goes on (30 / 60 / 120 s), stuck (red) on a locked groove, restore when music is back or the
                  stream has been idle 300 s. HA decides whether anyone is listening; this only says what happened.
  RequestPush     a listener's new request: {"event": "request", artist, title, cover, where (shelf + neighbours),
                  open, tag}.
  HaListeners     listener.joined (the public component): {"event": "listeners", new, places, total, playing}.
  PresenceHealth  a heartbeat HA can watch, every `heartbeat_s` and at once when the listener count crosses zero:
                  {"ok", "mode", "sessions", "listeners", "hls", "relay", "pi_snapshot_age_s", "via"}; ok = the
                  public component's status answers and isn't red.

The feed has no gap event: the light goes white when the side ends (10 s of silence), and the "clear" for a gap
comes when the next track starts.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import urllib.request
from datetime import datetime

from needlestack.outputs.follow import Sink

STALE_S = 600


def ts(ev):
    return datetime.fromisoformat(ev["ts"].replace("Z", "+00:00")).timestamp()


def post_json(url, body, timeout=8, opener=urllib.request.urlopen):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with opener(req, timeout=timeout) as r:
        if r.status >= 300:
            raise RuntimeError(f"answered {r.status}")


def cover_url(site, image):
    if not image:
        return None
    return image if re.match(r"^https?://", image) else site.rstrip("/") + "/" + image.lstrip("/")


class HaNowPlaying(Sink):
    fresh_s = STALE_S                                 # never push yesterday's track to a phone
    name = "ha now playing"

    def __init__(self, url, site, post=post_json, clock=time.time, **kw):
        self.url, self.site, self.post, self.clock = url, site, post, clock
        super().__init__(types=("track.identified", "track.started", "play.ended"), **kw)

    def payload(self, ev):
        d = ev["data"]
        if ev["type"] == "track.identified":
            t = d["track"]
            guess = d.get("method") == "guess"
            return {"event": "track", "notify": not guess, "artist": t.get("artist") or "Unknown",
                    "title": t["title"] + (" (probably)" if guess else ""), "album": t.get("album"),
                    "source_album": None, "image": cover_url(self.site, t.get("image")), "url": None}
        if ev["type"] == "track.started" and d["index"] > 0:
            return {"event": "clear", "reason": "gap"}
        if ev["type"] == "play.ended":
            return {"event": "clear", "reason": "side_over"}
        return None

    def handle(self, ev):
        body = self.payload(ev)
        if body is None:
            return
        self.post(self.url, body)


SHELF_STAGES = [(30, 207, 234),    # 1 Hz, 90 % on
                (60, 232, 42),     # 2 Hz, 20 % on
                (120, 245, 129)]   # 4 Hz, 50 % on
IDLE_S = 300                       # the stream counts as idle (the page stops showing it live): back to normal


class ShelfLight(Sink):
    need = "latest"
    """Events in, light commands out (deduplicated, in order). tick() advances the silence countdown; run_ticks()
    calls it every second on a thread."""
    name = "shelf light"

    def __init__(self, url, post=post_json, clock=time.time, **kw):
        self.url, self.post, self.clock = url, post, clock
        self.state = None            # None | ("white", None) | ("blink", speed) | ("stuck", None)
        self.silent_since = None     # end of the last music (a side ended), while it's quiet
        self.track = self.record = None
        self.mu = threading.Lock()
        super().__init__(types=("play.*", "track.*", "groove.*"), **kw)

    def _send(self, event, **data):
        key = None if event == "restore" else (event, data.get("speed"))
        if event == "restore" and self.state is None:
            return
        if key is not None and self.state == key:
            return
        if event in ("white", "blink") and self.state and self.state[0] == "stuck":
            self.post(self.url, {"event": "restore"})       # a lock that ended in silence: put the light back first
        self.post(self.url, {"event": event, **data})
        self.state = key

    def handle(self, ev):
        with self.mu:
            d, typ = ev["data"], ev["type"]
            if typ == "track.identified":
                self.track, self.record = d["track"]["title"], d["track"].get("album")
            if typ in ("play.started", "track.started"):
                self.silent_since = None
                if self.state and self.state[0] in ("white", "blink"):
                    self._send("restore")
            elif typ == "play.ended":
                self.silent_since = ts(ev)
                self.track = self.record = None
                self._send("white")
                self._tick(self.clock())
            elif typ == "groove.locked":
                self._send("stuck", title=self.track or "unknown track", record=self.record)
            elif typ == "groove.cleared":
                if self.state and self.state[0] == "stuck":
                    self._send("restore")

    def _tick(self, now):
        if self.silent_since is None:
            return
        idle = now - self.silent_since
        if idle >= IDLE_S:
            self.silent_since = None
            self._send("restore")
            return
        stage = next((st for st in reversed(SHELF_STAGES) if idle >= st[0]), None)
        if stage:
            self._send("blink", speed=stage[1], intensity=stage[2])

    def tick(self, now=None):
        with self.mu:
            try:
                self._tick(self.clock() if now is None else now)
            except Exception as e:
                self.error = f"{type(e).__name__}: {e}"[:200]

    def run_ticks(self, every_s=1.0):
        def loop():
            while True:
                time.sleep(every_s)
                self.tick()
        threading.Thread(target=loop, daemon=True, name="shelf-tick").start()


def where(a, albums):
    """Where the record is: its shelf and its neighbours there (wording from the earlier system)."""
    if not a or not a.get("shelf"):
        return "not shelved yet"
    row = sorted((x for x in albums if x.get("shelf") == a["shelf"]), key=lambda x: x.get("shelf_pos") or 0)
    i = next((j for j, x in enumerate(row) if x["id"] == a["id"]), -1)
    lt = row[i - 1] if i > 0 else None
    rt = row[i + 1] if 0 <= i < len(row) - 1 else None
    near = (f"between {lt['title']} and {rt['title']}" if lt and rt else
            f"after {lt['title']}" if lt else f"before {rt['title']}" if rt else "")
    return a["shelf"] + (f" · {near}" if near else "")


def get_json(url, timeout=10):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


class RequestPush(Sink):
    """request.added -> the HA request webhook (phone push with where the record is shelved)."""
    name = "ha request push"
    fresh_s = STALE_S

    def __init__(self, url, site, web_api, fetch=get_json, post=post_json, clock=time.time, **kw):
        self.url, self.site, self.web_api = url, site, web_api.rstrip("/")
        self.fetch, self.post, self.clock = fetch, post, clock
        super().__init__(types=("request.added",), **kw)

    def handle(self, ev):
        r = ev["data"]
        try:
            albums = self.fetch(self.site.rstrip("/") + "/catalog.json")["albums"]
        except Exception as e:                       # the push still goes, without the shelf
            self.log(f"request push: catalog: {e}")
            albums = []
        try:
            n_open = len(self.fetch(self.web_api + "/now")["requests"])
        except Exception:
            n_open = None
        a = next((x for x in albums if x.get("id") == r["id"]), None)
        self.post(self.url, {"event": "request", "artist": r.get("artist") or "", "title": r.get("title") or "",
                             "cover": cover_url(self.site, r.get("cover") or (a or {}).get("cover")),
                             "where": where(a, albums) if albums else "", "open": n_open,
                             "tag": "vinyl-req-" + hashlib.sha1(r["id"].encode()).hexdigest()[:10]})


def places_text(places):
    counts = {}
    for p in places:
        counts[p or "somewhere"] = counts.get(p or "somewhere", 0) + 1
    return ", ".join(f"{k} ×{v}" if v > 1 else k for k, v in sorted(counts.items(), key=lambda kv: -kv[1]))


def playing_now(snap):
    p = snap.get("playing") or {}
    return (p.get("album") or p.get("title")) if snap.get("live") else None


class HaListeners(Sink):
    """listener.joined -> HA's new-listener webhook (phone push), with what's playing."""
    name = "ha listener push"
    fresh_s = 120                                    # a join replayed after a restart isn't news any more

    def __init__(self, url, web_api, fetch=get_json, post=post_json, clock=time.time, **kw):
        self.url, self.web_api, self.fetch, self.post, self.clock = url, web_api.rstrip("/"), fetch, post, clock
        super().__init__(types=("listener.joined",), **kw)

    def handle(self, ev):
        d = ev["data"]
        try:
            playing = playing_now(self.fetch(self.web_api + "/now"))
        except Exception:
            playing = None
        self.post(self.url, {"event": "listeners", "new": d["new"], "places": places_text(d["places"]),
                             "total": d["count"], "playing": playing})


class PresenceHealth(Sink):
    """The presence heartbeat HA watches. Same body as vinyl-presence's /health; hls/relay/pi_snapshot_age_s are
    gone with it (null)."""
    name = "ha presence heartbeat"
    need = "latest"                                  # it keeps the count from every event; only an old crossing
    STALE_S = 120                                    # isn't urgent (the minute heartbeat carries it)

    def __init__(self, url, status_url, web_api, fetch=get_json, post=post_json, clock=time.time, every_s=60.0, **kw):
        self.url, self.status_url, self.web_api = url, status_url, web_api.rstrip("/")
        self.fetch, self.post, self.clock, self.every_s = fetch, post, clock, every_s
        self.count = None
        self._now = threading.Event()
        super().__init__(types=("listeners.changed",), **kw)

    def handle(self, ev):
        n = ev["data"]["count"]
        crossed = self.count is not None and (self.count == 0) != (n == 0)
        self.count = n
        if crossed and self.clock() - ts(ev) <= self.STALE_S:
            self._now.set()                         # the shelf light's gate: tell HA at once

    def body(self):
        try:
            ok = self.fetch(self.status_url)["active"]["state"] != "red"
        except Exception:
            ok = False
        if self.count is None:
            try:
                self.count = int(self.fetch(self.web_api + "/now").get("listeners") or 0)
            except Exception:
                pass
        n = self.count or 0
        return {"ok": ok, "mode": "all", "sessions": n, "listeners": n, "hls": None, "relay": None,
                "pi_snapshot_age_s": None, "via": "needlestack"}

    def beat(self):
        try:
            self.post(self.url, self.body())
            self.sent += 1                          # each beat counts: status shows HA is being told
            self.error, self.last_ok = None, self.clock()
        except Exception as e:
            self.error = str(e)
            self.log(f"presence heartbeat: {e}")

    def run_beats(self):
        def loop():
            while True:
                self.beat()
                self._now.wait(self.every_s)
                self._now.clear()
        threading.Thread(target=loop, daemon=True, name="presence-heartbeat").start()
