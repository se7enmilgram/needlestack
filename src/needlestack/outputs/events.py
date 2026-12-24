"""``[outputs] events``: the feed's events, as they are, to MQTT and webhooks (filtered by ``types``).

MQTT: each event is published (QoS 0) to ``<prefix>/<type>`` as its JSON, and ``<prefix>/now`` keeps a **retained**
summary of what's playing (``{"playing", "track", "play_id", "since"}``), so a subscriber that connects later (a
home-automation sensor) knows at once. The URL is ``mqtt://user@host:port/prefix`` (or ``env:NAME`` holding one);
the password comes from ``NEEDLESTACK_MQTT_PASSWORD``. Each delivery is one short connection: a few events a minute
don't need a session to keep alive, and nothing goes stale between them.

Webhooks: the event JSON is POSTed to each URL (``env:NAME`` holds a URL, e.g. one with a secret in it).
"""
from __future__ import annotations

import json
import os
import socket
import struct
import urllib.parse
import urllib.request

from .follow import Sink


def resolve(url):
    """'env:NAME' -> os.environ[NAME]; anything else as is."""
    if url.startswith("env:"):
        v = os.environ.get(url[4:], "")
        if not v:
            raise ValueError(f"{url[4:]} is not set")
        return v
    return url


class Webhook(Sink):
    def __init__(self, url, opener=None, **kw):
        self.url = resolve(url)
        self.name = f"webhook {urllib.parse.urlsplit(self.url).netloc}"
        self.opener = opener or urllib.request.urlopen
        super().__init__(**kw)

    def handle(self, ev):
        req = urllib.request.Request(self.url, data=json.dumps(ev).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with self.opener(req, timeout=10) as r:
            if r.status >= 300:
                raise RuntimeError(f"answered {r.status}")


def _s(b):
    return struct.pack(">H", len(b)) + b


def _packet(kind, body):
    out, n = bytearray([kind]), len(body)
    while True:
        b, n = n % 128, n // 128
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out) + body


REFUSED = {1: "unacceptable protocol version", 2: "client id rejected", 3: "broker unavailable",
           4: "bad user name or password", 5: "not authorised"}


def mqtt_publish(host, port, messages, user="", password="", client_id="needlestack-outputs", timeout=10,
                 connect=socket.create_connection):
    """One connection: CONNECT, PUBLISH each (topic, payload bytes, retain), DISCONNECT. MQTT 3.1.1, QoS 0."""
    flags = 0x02 | (0x80 if user else 0) | (0x40 if user and password else 0)
    body = _s(b"MQTT") + bytes([4, flags]) + struct.pack(">H", 30) + _s(client_id.encode())
    if user:
        body += _s(user.encode())
        if password:
            body += _s(password.encode())
    with connect((host, int(port)), timeout=timeout) as c:
        c.sendall(_packet(0x10, body))
        ack = b""
        while len(ack) < 4:
            chunk = c.recv(4 - len(ack))
            if not chunk:
                raise ConnectionError("the broker closed the connection")
            ack += chunk
        if ack[0] != 0x20:
            raise ConnectionError("not an MQTT broker")
        if ack[3]:
            raise PermissionError(REFUSED.get(ack[3], f"refused ({ack[3]})"))
        for topic, payload, retain in messages:
            c.sendall(_packet(0x30 | (1 if retain else 0), _s(topic.encode()) + payload))
        c.sendall(b"\xe0\x00")


def now_summary(ev, prev=None):
    """The retained <prefix>/now document after an event, or None if the event doesn't change it."""
    d = ev["data"]
    if ev["type"] == "play.started":
        return {"playing": True, "play_id": d["play_id"], "track": None, "since": ev["ts"]}
    if ev["type"] == "track.identified":
        return {"playing": True, "play_id": d["play_id"], "track": {**d["track"], "method": d.get("method")},
                "since": ev["ts"]}
    if ev["type"] == "track.started" and d["index"] > 0:
        return {"playing": True, "play_id": d["play_id"], "track": None, "since": ev["ts"]}
    if ev["type"] == "play.ended":
        return {"playing": False, "play_id": d["play_id"], "track": None, "since": ev["ts"]}
    return None


class Mqtt(Sink):
    def __init__(self, url, password=None, publish=mqtt_publish, **kw):
        u = urllib.parse.urlsplit(resolve(url))
        if u.scheme not in ("mqtt", "mqtts"):
            raise ValueError("[outputs] events.mqtt must be mqtt://user@host:port/prefix")
        if u.scheme == "mqtts":
            raise ValueError("mqtts isn't supported yet: use mqtt:// on the LAN")
        self.host, self.port, self.user = u.hostname, u.port or 1883, urllib.parse.unquote(u.username or "")
        self.prefix = u.path.strip("/") or "needlestack"
        self.password = os.environ.get("NEEDLESTACK_MQTT_PASSWORD", "") if password is None else password
        self.publish = publish
        self.name = f"mqtt {self.host}"
        super().__init__(**kw)

    def handle(self, ev):
        msgs = [(f"{self.prefix}/{ev['type']}", json.dumps(ev).encode(), False)]
        now = now_summary(ev)
        if now is not None:
            msgs.append((f"{self.prefix}/now", json.dumps(now).encode(), True))
        self.publish(self.host, self.port, msgs, self.user, self.password)
