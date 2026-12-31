"""The mqtt component: the stream as one Home Assistant device over MQTT (docs/mqtt.md, decision 90).

    python -m needlestack.mqtt --config needlestack.toml [--listen 0.0.0.0:8189] [--data /data/mqtt]

One standing connection to ``[mqtt] broker`` (``mqtt://user@host:port`` or ``env:NAME``; the password from
``NEEDLESTACK_MQTT_PASSWORD``) with a last will, so the device goes unavailable when this stops. It publishes, all
retained: HA's device discovery (``ha_discovery``), the state document (``<topic>/state``), the cover URL
(``<topic>/cover``, kept when nothing plays) and availability (``<topic>/availability``: online while connected AND
web-api's /now answered within ``fresh_s``). State is re-read from /now on every feed event and every ``poll_s``,
and published only when it changed. The "Requests mode" select (``<topic>/requests_mode/set``) is carried out with
web-api's setParty (admin token). Needs paho-mqtt (``pip install needlestack[mqtt]``).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request

import needlestack.contracts as vc
from needlestack.outputs.events import resolve
from needlestack.outputs.follow import Follower, Sink, http_fetch

from .device import MODES, Topics, discovery, state


class Kick(Sink):
    need = "latest"
    """Any feed event: re-read /now now."""
    name = "state refresh"

    def __init__(self, event, **kw):
        self.event = event
        super().__init__(sync=True, **kw)

    def handle(self, ev):
        self.event.set()


def _get(url, timeout=5):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


def _post(url, body, token, timeout=8):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def paho_client(client_id):
    try:
        import paho.mqtt.client as mqtt
    except ImportError as e:
        raise RuntimeError("paho-mqtt isn't installed: pip install needlestack[mqtt]") from e
    return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)


def _failed(reason):
    return bool(getattr(reason, "is_failure", reason))


class Device:
    def __init__(self, cfg, token=None, fetch=_get, post=_post, client=paho_client, clock=time.monotonic, log=print):
        self.m, self.web = cfg["mqtt"], cfg["urls"]["web_api"].rstrip("/")
        self.t, self.token = Topics(self.m), token
        self.fetch, self.post, self.make_client, self.clock, self.log = fetch, post, client, clock, log
        self.kick, self.lock = threading.Event(), threading.Lock()
        self.client = None
        self.connected, self.refused, self.error = False, None, None
        self.now, self.now_at, self.now_error = None, None, None
        self.sent = {}                         # topic -> payload last published (cleared on (re)connect)
        self.published = 0
        self.last_command = None

    # ---------- the broker ----------
    def start(self):
        u = urllib.parse.urlsplit(resolve(self.m["broker"]))
        if u.scheme != "mqtt":
            raise ValueError("[mqtt] broker must be mqtt://user@host:port (mqtts isn't supported yet)")
        c = self.make_client(self.m["client_id"])
        if u.username:
            c.username_pw_set(urllib.parse.unquote(u.username), os.environ.get("NEEDLESTACK_MQTT_PASSWORD") or None)
        c.will_set(self.t.avail, "offline", qos=1, retain=True)
        c.on_connect, c.on_disconnect, c.on_message = self.on_connect, self.on_disconnect, self.on_message
        c.reconnect_delay_set(2, 60)
        c.connect_async(u.hostname, u.port or 1883, keepalive=30)
        c.loop_start()
        self.client = c
        self.log(f"mqtt: {self.m['device_name']} on {u.hostname} as {urllib.parse.unquote(u.username or '-')}")

    def on_connect(self, client, userdata, flags, reason, properties=None):
        if _failed(reason):
            self.refused = str(reason)
            self.log(f"mqtt: the broker refused: {reason}")
            return
        self.connected, self.refused = True, None
        self.log("mqtt: connected")
        client.subscribe(self.t.mode_set, qos=1)
        with self.lock:
            self.sent = {}                     # a new session: publish everything again
        self.kick.set()

    def on_disconnect(self, client, userdata, flags=None, reason=None, properties=None):
        self.connected = False
        self.log(f"mqtt: disconnected ({reason})")

    def on_message(self, client, userdata, msg):
        mode = msg.payload.decode("utf-8", "replace").strip().lower()
        if msg.topic != self.t.mode_set or mode not in MODES:
            return
        if not self.token:
            self.last_command = (mode, "not carried out: no NEEDLESTACK_ADMIN_TOKEN")
            self.log(f"mqtt: requests mode -> {mode}: no admin token")
            return
        try:
            self.post(self.web + "/party", {"mode": mode}, self.token)
            self.last_command = (mode, "done")
            self.log(f"mqtt: requests mode -> {mode}")
        except Exception as e:
            self.last_command = (mode, f"failed: {e}")
            self.log(f"mqtt: requests mode -> {mode} FAILED: {e!r}")
        self.kick.set()

    # ---------- publishing ----------
    def refresh(self):
        try:
            self.now, self.now_at, self.now_error = self.fetch(self.web + "/now"), self.clock(), None
        except Exception as e:
            self.now_error = f"{type(e).__name__}: {e}"[:200]

    def fresh(self):
        return self.now is not None and self.now_at is not None and self.clock() - self.now_at < self.m["fresh_s"]

    def messages(self):
        """(topic, payload) to publish now: what changed since the last publish."""
        out = []
        if self.m["ha_discovery"]:
            out.append((self.t.discovery, json.dumps(discovery(self.m, self.t), sort_keys=True)))
        out.append((self.t.avail, "online" if self.fresh() else "offline"))
        if self.now is not None:
            st = state(self.now, self.m["page_url"])
            if st["cover"]:
                out.append((self.t.cover, st["cover"]))
            out.append((self.t.state, json.dumps(st, ensure_ascii=False, sort_keys=True)))
        with self.lock:
            return [(t, p) for t, p in out if self.sent.get(t) != p]

    def publish(self):
        if not (self.client and self.connected):
            return 0
        n = 0
        for topic, payload in self.messages():
            self.client.publish(topic, payload, qos=1, retain=True)
            with self.lock:
                self.sent[topic] = payload
            n += 1
        self.published += n
        return n

    def step(self):
        self.refresh()
        return self.publish()

    def run(self):
        while True:
            self.kick.wait(self.m["poll_s"])
            self.kick.clear()
            try:
                self.step()
                self.error = None
            except Exception as e:
                self.error = f"{type(e).__name__}: {e}"[:200]
                self.log(f"mqtt: {self.error}")

    def republish(self):
        if not self.connected:
            from needlestack.component import Refused
            raise Refused("not connected to the broker")
        with self.lock:
            self.sent = {}
        return f"published {self.step()} message(s) again"


def component(d, follower=None):
    from needlestack.component import Action, Component, restart_action

    def active():
        det = [("broker", "connected" if d.connected else f"refused: {d.refused}" if d.refused else "connecting"),
               ("web-api /now", "fresh" if d.fresh() else (d.now_error or "not read yet"),
                "green" if d.fresh() else "yellow"),
               ("published", d.published),
               ("requests mode", "no admin token: commands are refused" if not d.token else
                (f"last: {d.last_command[0]} ({d.last_command[1]})" if d.last_command else "no command yet"))]
        if follower is not None:
            det.append(("feed position", follower.since if follower.since is not None else "not started"))
            det.append(follower.gap_state(every=False)[0])
        if d.refused:
            return "red", f"the broker refused the login ({d.refused})", det
        if not d.connected:
            return "yellow", "connecting to the broker", det
        if not d.fresh():
            return "yellow", f"web-api's /now isn't answering: {d.m['device_name']} shows unavailable", det
        snap = state(d.now, d.m["page_url"])
        return "green", f"{d.m['device_name']}: {snap['player'].replace('_', ' ')}, {snap['listeners']} listening", det
    return Component("mqtt", active, actions=[
        Action("republish", "Publish everything again now", run=d.republish), restart_action()])


def main(argv=None):
    ap = argparse.ArgumentParser(description="Needlestack mqtt: the stream as a Home Assistant device")
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8189"))
    ap.add_argument("--data", default=os.environ.get("NEEDLESTACK_MQTT_DATA", "/data/mqtt"))
    a = ap.parse_args(argv)
    cfg = vc.load_config(a.config)
    log = lambda *x: print(*x, flush=True)   # noqa: E731
    token = os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None
    if not cfg["mqtt"]["enabled"] or not cfg["mqtt"]["broker"]:
        from needlestack.component import stay_off
        return stay_off("mqtt", "off ([mqtt] enabled / broker)", a.listen, token)
    d = Device(cfg, token, log=log)
    f = Follower(http_fetch(cfg["urls"]["web_api"]), [Kick(d.kick, log=log)], data_dir=a.data, log=log)
    if a.listen:
        from needlestack.component import serve
        srv = serve(component(d, f), a.listen, token)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    d.start()
    threading.Thread(target=f.run, daemon=True, name="feed").start()
    d.run()


if __name__ == "__main__":
    sys.exit(main())
