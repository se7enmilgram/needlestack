"""The stream as one Home Assistant device over MQTT (docs/mqtt.md, decision 90): what to publish, from web-api's /now.

Pure: no broker, no clock. ``Topics`` names the topics from ``[mqtt]``; ``discovery()`` is HA's device-discovery
document (one retained message describing every entity); ``state()`` is the one JSON document every entity reads,
so they all update together.
"""
from __future__ import annotations

import re
import time

import needlestack

MODES = ["auto", "open", "closed"]


class Topics:
    def __init__(self, m):
        base = m["topic"].strip("/")
        self.state, self.cover, self.avail = f"{base}/state", f"{base}/cover", f"{base}/availability"
        self.mode_set = f"{base}/requests_mode/set"
        self.discovery = f"{m['discovery_prefix'].strip('/')}/device/{m['device_id']}/config"


def cover_url(page, image):
    if not image:
        return None
    if re.match(r"^https?://", image) or not page:
        return image
    return page.rstrip("/") + "/" + image.lstrip("/")


def discovery(m, t):
    """HA's device discovery for [mqtt] m (topics t). unique_id = <device_id>_<entity>, so renaming the device
    keeps the entities."""
    dev = m["device_id"]
    s = lambda key, name, **kw: {"p": "sensor", "name": name, "unique_id": f"{dev}_{key}", **kw}   # noqa: E731
    text = lambda f: "{{ value_json.%s if value_json.%s else '—' }}" % (f, f)                     # noqa: E731
    device = {"identifiers": [dev], "name": m["device_name"], "manufacturer": "Needlestack", "model": "Turntable stream"}
    if m["page_url"]:
        device["configuration_url"] = m["page_url"]
    return {
        "device": device,
        "origin": {"name": "needlestack", "sw_version": needlestack.__version__},
        "availability_topic": t.avail,
        "state_topic": t.state,
        "qos": 1,
        "components": {
            "player": s("player", "Player", device_class="enum", options=["playing", "between_records", "idle"],
                        value_template="{{ value_json.player }}", icon="mdi:record-player"),
            "track": s("track", "Track", value_template=text("title"), icon="mdi:music-note"),
            "artist": s("artist", "Artist", value_template=text("artist"), icon="mdi:account-music"),
            "album": s("album", "Album", value_template=text("album"), icon="mdi:album"),
            "cover": {"p": "image", "name": "Cover", "unique_id": f"{dev}_cover", "url_topic": t.cover},
            "listening": {"p": "binary_sensor", "name": "Listening", "unique_id": f"{dev}_listening",
                          "device_class": "occupancy", "value_template": "{{ value_json.listening }}"},
            "listeners": s("listeners", "Listeners", state_class="measurement", unit_of_measurement="listeners",
                           value_template="{{ value_json.listeners }}", icon="mdi:headphones",
                           json_attributes_topic=t.state,
                           json_attributes_template="{{ {'places': value_json.places, 'hls': value_json.hls, "
                                                    "'mp3': value_json.mp3} | tojson }}"),
            "requests": s("requests", "Requests", device_class="enum", options=["closed", "open", "active"],
                          value_template="{{ value_json.requests }}", icon="mdi:playlist-music"),
            "request_count": s("request_count", "Request count", state_class="measurement",
                               value_template="{{ value_json.request_count }}", icon="mdi:counter",
                               json_attributes_topic=t.state,
                               json_attributes_template="{{ {'requests': value_json.request_list, "
                                                        "'closes_at': value_json.party_ends} | tojson }}"),
            "requests_mode": {"p": "select", "name": "Requests mode", "unique_id": f"{dev}_requests_mode",
                              "command_topic": t.mode_set, "options": MODES, "icon": "mdi:hand-back-right",
                              "value_template": "{{ value_json.requests_mode }}"},
        },
    }


def state(now, page="", localtime=time.localtime):
    """The state document from a /now snapshot. hls / mp3 (how listeners listen) aren't in /now: null."""
    live, p = bool(now.get("live")), now.get("playing") or {}
    n = now.get("listeners") or 0
    reqs = now.get("requests") or []
    party, ends = bool(now.get("party")), now.get("party_ends")
    return {
        "player": "playing" if live and p else "between_records" if live else "idle",
        "artist": p.get("artist"), "title": p.get("title"), "album": p.get("album"),
        "cover": cover_url(page, p.get("image")),
        "listening": "ON" if n else "OFF", "listeners": n,
        "places": ", ".join(f"{w['place']} ×{w['n']}" if w.get("n", 1) > 1 else w["place"]
                            for w in now.get("where") or [] if w.get("place")),
        "hls": None, "mp3": None,
        "requests": "closed" if not party else "active" if reqs else "open",
        "request_count": len(reqs),
        "request_list": [f"{r.get('artist')} – {r.get('title')} (▲{r.get('votes')})" for r in reqs],
        "requests_mode": now.get("requests_mode") or ("open" if now.get("party_manual") else "auto"),
        "party_ends": time.strftime("%Y-%m-%dT%H:%M:%S%z", localtime(ends)) if ends else None,
    }
