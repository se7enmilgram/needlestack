"""The stream's title (``[outputs] stream_titles``): ``target = stream`` calls the stream component's
``setStreamTitle`` (decision 106, the admin token); ``icecast`` uses Icecast's admin ``updinfo`` on the mount of
``urls.stream``.

``track.identified`` -> "Artist - Title" (a ``guess`` -> "Title (probably)", unless ``guesses`` is off);
``play.ended`` -> ``idle_text`` ("Between records"; empty = leave the last title). Only the newest title waiting is
sent (``latest_only``), and one older than ``stale_s`` is never sent: a feed that was down for an hour must not
replay an evening's titles. Icecast's admin password comes from ``NEEDLESTACK_ICECAST_ADMIN_PASSWORD``.
"""
from __future__ import annotations

import base64
import urllib.parse
import urllib.request

from .follow import Sink

STALE_S = 600


def title_for(ev, idle_text="Between records", guesses=True):
    """The text an event puts on the stream, or None (leave it)."""
    d = ev["data"]
    if ev["type"] == "track.identified":
        t = d["track"]
        if d.get("method") == "guess":
            return f"{t.get('artist') + ' - ' if t.get('artist') else ''}{t['title']} (probably)" if guesses else None
        return f"{t['artist']} - {t['title']}" if t.get("artist") else t["title"]
    if ev["type"] == "play.ended":
        return idle_text or None
    return None


class StreamTitles(Sink):
    name = "stream titles"
    latest_only = True

    def __init__(self, stream_url, user="admin", password="", idle_text="Between records", guesses=True,
                 opener=None, clock=None, stale_s=STALE_S, **kw):
        u = urllib.parse.urlsplit(stream_url)
        self.admin = f"{u.scheme or 'http'}://{u.netloc.rsplit('@', 1)[-1]}/admin/metadata"
        self.mount = u.path or "/live.mp3"
        self.auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
        self.idle_text, self.guesses, self.fresh_s = idle_text, guesses, stale_s
        self.opener = opener or urllib.request.urlopen
        import time
        self.clock = clock or time.time
        self.shown = None
        super().__init__(types=("track.identified", "play.ended"), **kw)

    def handle(self, ev):
        text = title_for(ev, self.idle_text, self.guesses)
        if text is None or text == self.shown:
            return
        q = urllib.parse.urlencode({"mount": self.mount, "mode": "updinfo", "song": text})
        req = urllib.request.Request(f"{self.admin}?{q}", headers={"Authorization": self.auth})
        with self.opener(req, timeout=8) as r:
            body = r.read()
        if b"successful" not in body.lower() and b"<return>1</return>" not in body:
            raise RuntimeError(f"Icecast refused the title: {body[:120]!r}")
        self.shown = text


class StreamComponentTitles(StreamTitles):
    """The title on the stream component (decision 106): POST <urls.stream's origin>/title with the admin token."""

    def __init__(self, stream_url, token="", idle_text="Between records", guesses=True, opener=None, clock=None,
                 stale_s=STALE_S, **kw):
        u = urllib.parse.urlsplit(stream_url)
        self.url = f"{u.scheme or 'http'}://{u.netloc.rsplit('@', 1)[-1]}/title"
        self.token = token
        super().__init__(stream_url, idle_text=idle_text, guesses=guesses, opener=opener, clock=clock,
                         stale_s=stale_s, **kw)

    def handle(self, ev):
        import json
        text = title_for(ev, self.idle_text, self.guesses)
        if text is None or text == self.shown:
            return
        req = urllib.request.Request(self.url, data=json.dumps({"title": text}).encode(), method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Authorization": f"Bearer {self.token}"})
        with self.opener(req, timeout=8) as r:
            r.read()
        self.shown = text
