"""Setup for MQTT (mqtt/setup.toml, and the outputs' event copies): log in to the broker, publish nothing."""
from __future__ import annotations

import socket
import struct
import urllib.parse

from needlestack.setup import SetupCheckFailed

REFUSED = {1: "the broker doesn't speak MQTT 3.1.1", 2: "client id refused", 3: "broker unavailable",
           4: "wrong user name or password", 5: "not authorised"}


def mqtt_check(host, port, user, password, timeout=10):
    """Log in with an MQTT 3.1.1 CONNECT and disconnect: proves the credentials without publishing anything.
    Returns None when accepted, else the reason."""
    def s(b):
        return struct.pack(">H", len(b)) + b
    body = s(b"MQTT") + bytes([4, 0xC2]) + struct.pack(">H", 30) + s(b"needlestack-setup") + s(user.encode()) + s(password.encode())
    pkt, n = bytearray([0x10]), len(body)
    while True:                                         # remaining-length varint
        b, n = n % 128, n // 128
        pkt.append(b | (0x80 if n else 0))
        if not n:
            break
    with socket.create_connection((host, int(port)), timeout=timeout) as c:
        c.sendall(bytes(pkt) + body)
        ack = b""
        while len(ack) < 4:
            chunk = c.recv(4 - len(ack))
            if not chunk:
                return "the connection was closed (wrong port, or not an MQTT broker?)"
            ack += chunk
        if ack[0] != 0x20:
            return "not an MQTT broker"
        if ack[3]:
            return REFUSED.get(ack[3], f"refused (code {ack[3]})")
        c.sendall(b"\xe0\x00")                         # DISCONNECT
    return None


def _login(url, password, ctx):
    if url.startswith("env:"):
        url = ctx.secret(url[4:]) or ""
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("mqtt", "mqtts") or not u.hostname:
        raise SetupCheckFailed("set the broker first (mqtt://user@host:1883)")
    try:
        why = mqtt_check(u.hostname, u.port or 1883, u.username or "", password)
    except (OSError, ValueError) as e:
        why = f"can't reach {u.hostname}:{u.port or 1883} ({e})"
    if why:
        raise SetupCheckFailed(f"the broker said: {why}")
    return f"logged in as {u.username} (nothing was published)"


def login(password, ctx):
    return _login(ctx.get("mqtt.broker") or "", password, ctx)


def login_events(password, ctx):
    return _login(ctx.get("outputs.events.mqtt") or "", password, ctx)


def broker_url(value, ctx):
    if value and not value.startswith("env:"):
        u = urllib.parse.urlsplit(value)
        if u.scheme not in ("mqtt", "mqtts") or not u.hostname:
            raise SetupCheckFailed("expected mqtt://user@host:1883 (no password: that's asked next)")
        if u.password:
            raise SetupCheckFailed("leave the password out of the URL: it goes in secrets.env (asked next)")
