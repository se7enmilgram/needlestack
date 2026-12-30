"""The mqtt component (docs/mqtt.md): the stream as one HA device, from web-api's /now. A fake broker client."""
import json

import needlestack.contracts as vc
from needlestack.mqtt import device as D
from needlestack.mqtt.__main__ import Device, component, main

NOW = {"v": 1, "seq": 40, "live": True, "listeners": 3,
       "playing": {"title": "Disorder", "artist": "Joy Division", "album": "Unknown Pleasures", "image": "covers/up.jpg"},
       "where": [{"place": "New Mexico", "n": 2}, {"place": "Ontario, CA", "n": 1}],
       "party": True, "party_id": 7, "party_manual": False, "requests_mode": "auto", "party_ends": None,
       "requests": [{"id": "b", "artist": "B", "title": "Bravo", "votes": 2}]}


def cfg(**m):
    return vc.load_config({"urls": {"web_api": "http://web:8080"},
                           "mqtt": {"enabled": True, "broker": "mqtt://vinyl@broker.example:1883", "topic": "den/turntable",
                                    "device_id": "den_turntable", "device_name": "Den Turntable",
                                    "page_url": "https://site.example/vinyl/", **m}})


class Msg:
    def __init__(self, topic, payload):
        self.topic, self.payload = topic, payload.encode()


class FakeClient:
    def __init__(self, client_id):
        self.client_id, self.published, self.subscribed, self.will, self.login = client_id, [], [], None, None

    def username_pw_set(self, user, password):
        self.login = (user, password)

    def will_set(self, topic, payload, qos=0, retain=False):
        self.will = (topic, payload, retain)

    def reconnect_delay_set(self, a, b):
        pass

    def connect_async(self, host, port, keepalive=60):
        self.addr = (host, port)

    def loop_start(self):
        pass

    def subscribe(self, topic, qos=0):
        self.subscribed.append(topic)

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, retain))


class Rig:
    def __init__(self, token="tok", **m):
        self.now, self.t, self.posts = dict(NOW), [100.0], []

        def fetch(url):
            if isinstance(self.now, Exception):
                raise self.now
            return self.now
        self.d = Device(cfg(**m), token, fetch=fetch, post=lambda url, body, tok: self.posts.append((url, body, tok)),
                        client=FakeClient, clock=lambda: self.t[0], log=lambda *a: None)
        self.d.start()
        self.c = self.d.client

    def connect(self, reason=0):
        self.d.on_connect(self.c, None, {}, reason)

    def topics(self):
        return [t for t, _, _ in self.c.published]


def test_discovery_keeps_the_entities_unique_ids_and_topics():
    m = cfg()["mqtt"]
    t = D.Topics(m)
    doc = D.discovery(m, t)
    assert t.discovery == "homeassistant/device/den_turntable/config" and t.mode_set == "den/turntable/requests_mode/set"
    assert doc["device"] == {"identifiers": ["den_turntable"], "name": "Den Turntable", "manufacturer": "Needlestack",
                             "model": "Turntable stream", "configuration_url": "https://site.example/vinyl/"}
    assert {c["unique_id"] for c in doc["components"].values()} == {f"den_turntable_{k}" for k in (
        "player", "track", "artist", "album", "cover", "listening", "listeners", "requests", "request_count",
        "requests_mode")}
    assert doc["components"]["requests_mode"]["command_topic"] == t.mode_set
    assert doc["availability_topic"] == "den/turntable/availability" and doc["state_topic"] == "den/turntable/state"


def test_the_state_document_from_now():
    st = D.state(NOW, "https://site.example/vinyl/")
    assert st == {"player": "playing", "artist": "Joy Division", "title": "Disorder", "album": "Unknown Pleasures",
                  "cover": "https://site.example/vinyl/covers/up.jpg", "listening": "ON", "listeners": 3,
                  "places": "New Mexico ×2, Ontario, CA", "hls": None, "mp3": None, "requests": "active",
                  "request_count": 1, "request_list": ["B – Bravo (▲2)"], "requests_mode": "auto", "party_ends": None}
    idle = D.state({"live": False, "playing": None, "listeners": 0, "party": False, "requests": []})
    assert (idle["player"], idle["listening"], idle["requests"], idle["cover"]) == ("idle", "OFF", "closed", None)
    assert D.state({**NOW, "playing": None})["player"] == "between_records"


def test_connecting_publishes_everything_retained_then_only_what_changes(monkeypatch):
    monkeypatch.setenv("NEEDLESTACK_MQTT_PASSWORD", "pw")
    r = Rig()
    r.d.start()                                     # (a second start reads the password from the environment)
    assert r.d.client.login == ("vinyl", "pw") and r.c.will == ("den/turntable/availability", "offline", True)
    r.c = r.d.client
    assert r.c.addr == ("broker.example", 1883) and r.c.client_id == "needlestack-mqtt"
    r.connect()
    assert r.c.subscribed == ["den/turntable/requests_mode/set"]
    r.d.step()
    assert r.topics() == ["homeassistant/device/den_turntable/config", "den/turntable/availability",
                          "den/turntable/cover", "den/turntable/state"]
    assert all(retain for _, _, retain in r.c.published)
    assert dict((t, p) for t, p, _ in r.c.published)["den/turntable/availability"] == "online"
    r.c.published.clear()
    assert r.d.step() == 0                          # nothing changed: nothing sent
    r.now = {**NOW, "listeners": 4}
    r.d.step()
    assert r.topics() == ["den/turntable/state"] and json.loads(r.c.published[0][1])["listeners"] == 4
    r.c.published.clear()
    r.connect()                                     # a reconnect: a new session gets everything again
    r.d.step()
    assert len(r.c.published) == 4


def test_the_device_goes_unavailable_when_now_stops_answering():
    r = Rig()
    r.connect()
    r.d.step()
    r.c.published.clear()
    r.now = OSError("web-api down")
    r.t[0] += 120                                   # past fresh_s
    r.d.step()
    assert r.c.published == [("den/turntable/availability", "offline", True)]
    state, reason = component(r.d).status()["active"]["state"], component(r.d).status()["active"]["reason"]
    assert state == "yellow" and "Den Turntable shows unavailable" in reason


def test_the_requests_mode_select_sets_the_party_with_the_admin_token():
    r = Rig()
    r.connect()
    r.d.on_message(r.c, None, Msg("den/turntable/requests_mode/set", "Open"))
    r.d.on_message(r.c, None, Msg("den/turntable/requests_mode/set", "shred"))       # not a mode: ignored
    r.d.on_message(r.c, None, Msg("den/turntable/other", "open"))
    assert r.posts == [("http://web:8080/party", {"mode": "open"}, "tok")]
    assert not vc.errors("api#/$defs/set_party", r.posts[0][1])
    none = Rig(token=None)
    none.connect()
    none.d.on_message(none.c, None, Msg("den/turntable/requests_mode/set", "closed"))
    assert none.posts == [] and "no NEEDLESTACK_ADMIN_TOKEN" in none.d.last_command[1]


def test_status_says_what_the_device_shows_and_a_refused_login_is_red():
    r = Rig()
    r.d.refresh()
    assert component(r.d).status()["active"]["state"] == "yellow"                  # not connected yet
    r.connect()
    a = component(r.d).status()["active"]
    assert (a["state"], a["reason"]) == ("green", "Den Turntable: playing, 3 listening")
    assert "republish" in [x["id"] for x in component(r.d).status()["actions"]]
    bad = Rig()
    bad.connect(reason=type("R", (), {"is_failure": True, "__str__": lambda s: "Bad user name or password"})())
    a = component(bad.d).status()["active"]
    assert a["state"] == "red" and "Bad user name or password" in a["reason"]


def test_republish_sends_everything_again():
    r = Rig()
    r.connect()
    r.d.step()
    r.c.published.clear()
    assert r.d.republish() == "published 4 message(s) again"


def test_no_discovery_when_off_and_off_by_default():
    r = Rig(ha_discovery=False)
    r.connect()
    r.d.step()
    assert "homeassistant/device/den_turntable/config" not in r.topics()
    assert main(["--listen", ""]) == 0
