"""The ha component's webhooks (docs/ha.md): the bodies HA's automations expect, from feed events."""
from datetime import datetime, timezone

import needlestack.contracts as vc
from needlestack.ha.sinks import HaListeners, HaNowPlaying, PresenceHealth, RequestPush, ShelfLight, places_text, where

UP = "rg:0d78f9b4-0000-4000-8000-000000000001"
T0 = datetime(2026, 12, 10, 19, 0, tzinfo=timezone.utc).timestamp()


def ev(seq, typ, data, t):
    e = {"v": 1, "seq": seq, "ts": datetime.fromtimestamp(T0 + t, timezone.utc).isoformat().replace("+00:00", "Z"),
         "type": typ, "source": "identifier", "data": data}
    vc.validate("event", e)
    return e


def named(seq, t, title, index=0, method="local", play=1, rid=UP, album="Unknown Pleasures", continues=None):
    tr = {"title": title, "artist": "Joy Division", "album": album, "record_id": rid, "side": "A",
          "image": "covers/up.jpg"}
    return ev(seq, "track.identified", {"play_id": play, "index": index, "track": tr, "method": method,
                                        "evidence": ["x"], **({"continues": continues} if continues else {})}, t)


def ended(seq, t, play=1):
    return ev(seq, "play.ended", {"play_id": play, "duration_s": 200.0, "quality": "clean"}, t)


class Posts:
    def __init__(self):
        self.got = []

    def __call__(self, url, body):
        self.got.append(body)


def test_ha_now_playing_payloads():
    p = Posts()
    h = HaNowPlaying("http://ha/api/webhook/x", "https://site.example/vinyl/", post=p, clock=lambda: T0 + 60, sync=True)
    h.offer(named(1, 10, "Disorder"))
    h.offer(ev(2, "track.started", {"play_id": 1, "index": 1, "offset_s": 42.0}, 42))
    h.offer(named(3, 50, "Day of the Lords", index=1, method="guess"))
    h.offer(ended(4, 59))
    assert p.got == [
        {"event": "track", "notify": True, "artist": "Joy Division", "title": "Disorder", "album": "Unknown Pleasures",
         "source_album": None, "image": "https://site.example/vinyl/covers/up.jpg", "url": None},
        {"event": "clear", "reason": "gap"},
        {"event": "track", "notify": False, "artist": "Joy Division", "title": "Day of the Lords (probably)",
         "album": "Unknown Pleasures", "source_album": None, "image": "https://site.example/vinyl/covers/up.jpg",
         "url": None},
        {"event": "clear", "reason": "side_over"}]


def test_ha_never_gets_a_stale_track():
    p = Posts()
    h = HaNowPlaying("http://ha/x", "https://s/", post=p, clock=lambda: T0 + 3600, sync=True)
    h.offer(named(1, 10, "Disorder"))
    assert p.got == []


# A site's own stages: the fields its automation needs (here a light effect's speed and intensity).
STAGES = [{"after_s": 60, "speed": 232, "intensity": 42}, {"after_s": 30, "speed": 207, "intensity": 234},
          {"after_s": 120, "speed": 245, "intensity": 129}]


def test_the_shelf_light_counts_down_the_silence_and_comes_back():
    p = Posts()
    now = [T0]
    s = ShelfLight("http://ha/shelf", post=p, clock=lambda: now[0], stages=STAGES, sync=True)
    s.offer(ev(1, "play.started", {"play_id": 1}, 0))
    assert p.got == []                                     # nothing to put back
    now[0] = T0 + 210
    s.offer(ended(2, 200))                                 # the side's last sound was at 200 s
    for t in (215, 231, 245, 261, 330, 501):
        s.tick(T0 + t)
    assert [x["event"] for x in p.got] == ["white", "blink", "blink", "blink", "restore"]
    assert [x for x in p.got if x["event"] == "blink"] == [
        {"event": "blink", "speed": 207, "intensity": 234}, {"event": "blink", "speed": 232, "intensity": 42},
        {"event": "blink", "speed": 245, "intensity": 129}]
    p.got.clear()
    s.offer(ended(3, 600, play=2))
    s.offer(ev(4, "play.started", {"play_id": 3}, 640))    # music's back: the light goes back
    assert [x["event"] for x in p.got] == ["white", "restore"]


def test_the_default_stages_say_only_which_stage():
    p = Posts()
    s = ShelfLight("http://ha/shelf", post=p, clock=lambda: T0, sync=True)
    s.offer(ended(1, 0))
    for t in (10, 31, 45, 61, 121, 130):
        s.tick(T0 + t)
    assert p.got == [{"event": "white"}, {"event": "blink", "stage": 1}, {"event": "blink", "stage": 2},
                     {"event": "blink", "stage": 3}]


def test_the_stages_come_from_config():
    from needlestack.ha.__main__ import sinks_from
    cfg = vc.load_config({"ha": {"enabled": True, "shelf_light": "http://ha/shelf", "shelf_light_stages": STAGES}})
    (light,) = sinks_from(cfg, log=lambda *a: None, start_threads=False)
    assert [st["after_s"] for st in light.stages] == [30, 60, 120] and light.stages[0]["speed"] == 207
    assert vc.load_config({})["ha"]["shelf_light_stages"][0] == {"after_s": 30, "stage": 1}


def test_a_locked_groove_turns_the_light_red_until_it_clears():
    p = Posts()
    s = ShelfLight("http://ha/shelf", post=p, clock=lambda: T0, sync=True)
    s.offer(named(1, 10, "Disorder"))
    s.offer(ev(2, "groove.locked", {"play_id": 1, "t": 30.0, "score": 0.93}, 30))
    s.offer(ev(3, "groove.cleared", {"play_id": 1, "t": 50.0}, 50))
    assert p.got == [{"event": "stuck", "title": "Disorder", "record": "Unknown Pleasures"}, {"event": "restore"}]


def test_a_lock_that_ends_in_silence_is_put_back_before_the_white():
    p = Posts()
    s = ShelfLight("http://ha/shelf", post=p, clock=lambda: T0 + 100, sync=True)
    s.offer(ev(2, "groove.locked", {"play_id": 1, "t": 30.0}, 30))
    s.offer(ended(3, 90))
    assert [x["event"] for x in p.got] == ["stuck", "restore", "white"]


def test_a_new_request_pushes_where_the_record_is():
    albums = [{"id": "a", "title": "Alpha", "shelf": "45s crate", "shelf_pos": 1},
              {"id": "b", "title": "Bravo", "shelf": "45s crate", "shelf_pos": 2, "cover": "covers/b.jpg"},
              {"id": "c", "title": "Charlie", "shelf": "45s crate", "shelf_pos": 3}]
    sent = []
    fetch = lambda url, timeout=10: {"albums": albums} if url.endswith("catalog.json") else {"requests": [{}, {}]}
    s = RequestPush("http://ha/hook", "https://site/vinyl/", "http://web", fetch=fetch,
                    post=lambda url, body: sent.append(body), clock=lambda: 1000.0, sync=True, log=lambda *a: None)
    ev = {"v": 1, "seq": 1, "type": "request.added", "ts": datetime.fromtimestamp(995, timezone.utc).isoformat(),
          "data": {"id": "b", "artist": "B", "title": "Bravo", "record_id": "b", "at": 995.0, "votes": 1}}
    s.offer(ev)
    assert sent == [{"event": "request", "artist": "B", "title": "Bravo", "cover": "https://site/vinyl/covers/b.jpg",
                     "where": "45s crate · between Alpha and Charlie", "open": 2, "tag": sent[0]["tag"]}]
    assert where(None, albums) == "not shelved yet"


def pub_ev(seq, typ, data, at):
    e = {"v": 1, "seq": seq, "ts": datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z"),
         "type": typ, "source": "public", "data": data}
    vc.validate("event", e)
    return e


def test_a_new_listener_pushes():
    sent = []
    now = {"live": True, "playing": {"artist": "Joy Division", "title": "Disorder", "album": "Unknown Pleasures"}}
    s = HaListeners("http://ha/listen", "http://web", fetch=lambda url: now, post=lambda url, body: sent.append(body),
                    clock=lambda: 1000.0, sync=True, log=lambda *a: None)
    s.offer(pub_ev(1, "listener.joined", {"new": 3, "places": ["Ontario, CA", "New Mexico", "New Mexico"], "count": 4}, 995))
    s.offer(pub_ev(2, "listener.joined", {"new": 1, "places": ["Texas"], "count": 1}, 500))        # replayed: stale
    assert sent == [{"event": "listeners", "new": 3, "places": "New Mexico ×2, Ontario, CA", "total": 4,
                     "playing": "Unknown Pleasures"}]
    assert places_text([""]) == "somewhere"


def test_the_presence_heartbeat_goes_at_once_when_the_count_crosses_zero():
    sent = []
    status = {"active": {"state": "green"}}
    h = PresenceHealth("http://ha/health", "http://public/component/status", "http://web",
                       fetch=lambda url: status if "status" in url else {"listeners": 0},
                       post=lambda url, body: sent.append(body), clock=lambda: 1000.0, sync=True, log=lambda *a: None)
    h.beat()
    assert h.sent == 1
    assert sent[-1] == {"ok": True, "mode": "all", "sessions": 0, "listeners": 0, "hls": None, "relay": None,
                        "pi_snapshot_age_s": None, "via": "needlestack"}
    h.offer(pub_ev(1, "listeners.changed", {"count": 2, "where": []}, 999))
    assert h._now.is_set()                                   # 0 -> 2: HA hears now, not in a minute
    h._now.clear()
    h.offer(pub_ev(2, "listeners.changed", {"count": 1, "where": []}, 999))
    assert not h._now.is_set()
    status["active"]["state"] = "red"
    h.beat()
    assert sent[-1]["ok"] is False and sent[-1]["listeners"] == 1


# ---------- the component: config turns each webhook on ----------
def test_each_webhook_that_is_set_turns_its_output_on(monkeypatch):
    from needlestack.ha.__main__ import main, sinks_from
    monkeypatch.setenv("HA_NOW", "http://ha.example/api/webhook/now")
    cfg = vc.load_config({"ha": {"enabled": True, "page": "https://site.example/vinyl/", "now_playing": "env:HA_NOW",
                                 "heartbeat": "http://ha.example/api/webhook/beat"}})
    got = sinks_from(cfg, log=lambda *a: None, start_threads=False)
    assert [s.name for s in got] == ["ha now playing", "ha presence heartbeat"]
    assert got[0].url == "http://ha.example/api/webhook/now" and got[0].site == "https://site.example/vinyl/"
    assert got[1].status_url == "http://public:8095/component/status" and got[1].every_s == 60
    assert sinks_from(vc.load_config({"ha": {"enabled": True}}), start_threads=False) == []
    assert main(["--listen", ""]) == 0                                       # off by default: says so and exits
