"""The shared follower (needlestack.follow): one position rule, one gap report, the age limit in one place."""
import json

import needlestack.contracts as vc
from needlestack.follow import GAP_WARN_S, FilePosition, Follower, KvPosition
from needlestack.outputs.follow import Follower as OutputsFollower, Sink, need_of

TS = "2026-12-10T19:00:26Z"
T0 = __import__("datetime").datetime.fromisoformat(TS.replace("Z", "+00:00")).timestamp()


def ev(seq, ts=TS):
    e = {"v": 1, "seq": seq, "ts": ts, "type": "listeners.changed", "source": "web-api", "data": {"count": seq, "where": []}}
    vc.validate("event", e)
    return e


class Feed:
    def __init__(self, events, oldest=1):
        self.events, self.oldest = events, oldest

    def __call__(self, since, limit=500):
        evs = [e for e in self.events if e["seq"] > since][:limit]
        return {"events": evs, "last_seq": self.events[-1]["seq"] if self.events else 0, "oldest_seq": self.oldest}


class Got:
    def __init__(self):
        self.seen, self.steps = [], 0

    def offer(self, e):
        self.seen.append(e["seq"])

    def done(self):
        self.steps += 1


def test_first_start_end_vs_start(tmp_path):
    feed = Feed([ev(1), ev(2)])
    a, b = Got(), Got()
    Follower(feed, [a], FilePosition(tmp_path / "a.json"), first="end").step()
    Follower(feed, [b], FilePosition(tmp_path / "b.json"), first="start").step()
    assert a.seen == [] and b.seen == [1, 2] and a.steps == b.steps == 1


def test_a_gap_is_reported_once_the_same_way_and_kept(tmp_path):
    logs = []
    pos = FilePosition(tmp_path / "c.json")
    pos.save(since=2)
    f = Follower(Feed([ev(10), ev(11)], oldest=10), [Got()], pos, name="x", log=logs.append, clock=lambda: T0)
    f.step()
    assert logs == ["x: events 3..9 (7) were purged by web-api before they were read; carrying on after them"]
    doc = json.loads((tmp_path / "c.json").read_text())
    assert doc["since"] == 11 and doc["missed"] == 7 and doc["last_gap"]["from"] == 3
    row, color, reason = f.gap_state(every=True)
    assert color == "yellow" and "7 event(s)" in reason and row[1].startswith("7 in all")
    assert f.gap_state(every=False)[1] == "green"                    # fresh/latest consumers just note it
    f.clock = lambda: T0 + GAP_WARN_S + 1
    assert f.gap_state(every=True)[1] == "green"                     # a day later: noted, not a warning


def test_kv_position_keeps_the_catalog_keys():
    kv = {}
    pos = KvPosition(lambda k, d=None: kv.get(k, d), kv.__setitem__)
    assert pos.since() is None
    Follower(Feed([ev(5)], oldest=5), [Got()], pos, first="start", clock=lambda: T0, log=lambda m: None).step()
    assert kv["feed_seq"] == "5" and kv["feed_missed"] == "4" and json.loads(kv["feed_last_gap"])["to"] == 4


def test_a_broken_event_is_skipped_and_still_moves_the_position(tmp_path):
    bad = {"v": 1, "seq": 1, "ts": TS, "type": "track.identified", "source": "identifier", "data": {"play_id": "x"}}
    g = Got()
    f = Follower(Feed([bad, ev(2)]), [g], first="start", log=lambda m: None)
    assert f.step() == 2 and g.seen == [2] and f.since == 2


class Push(Sink):
    name = "push"
    fresh_s = 600

    def __init__(self, now):
        self.clock, self.got = (lambda: now), []
        super().__init__(sync=True)

    def handle(self, e):
        self.got.append(e["seq"])


def test_the_age_limit_is_the_sinks_need_not_its_code():
    old = Push(T0 + 3600)
    old.offer(ev(1))
    new = Push(T0 + 30)
    new.offer(ev(1))
    assert old.got == [] and old.stale == 1 and new.got == [1] and new.stale == 0
    assert need_of(old) == "fresh(600)" and old.status()["need"] == "fresh(600)"


def test_needs_are_declared():
    from needlestack.ha.sinks import HaListeners, HaNowPlaying, PresenceHealth, RequestPush, ShelfLight
    from needlestack.outputs.events import Webhook
    from needlestack.outputs.titles import StreamTitles
    assert HaNowPlaying.fresh_s == RequestPush.fresh_s == 600 and HaListeners.fresh_s == 120
    assert ShelfLight.need == PresenceHealth.need == "latest"
    assert need_of(StreamTitles("http://icecast:8000/live.mp3", sync=True)) == "fresh(600)"
    w = Webhook("http://example.invalid/hook", sync=True)
    assert need_of(w) == "every"
    f = OutputsFollower(Feed([]), [w])
    assert f.needs_every()


def test_a_restored_web_api_log_is_followed_without_skipping(tmp_path):
    """Restoring web-api's backup (docs/backups.md): seq carries on above everything handed out (the high-water
    file), so a follower past the restored copy's end still reads what comes next."""
    import os
    import shutil
    from needlestack.webapi.eventlog import EventLog
    p = str(tmp_path / "events.sqlite3")
    log = EventLog(p)
    pub = lambda n: log.publish({"v": 1, "type": "listeners.changed", "source": "public", "data": {"count": n, "where": []}})
    for i in range(3):
        pub(i)
    log._db.execute("PRAGMA wal_checkpoint(FULL)")
    shutil.copy(p, p + ".bak")
    for i in range(3):
        pub(i)
    got, pos = Got(), FilePosition(tmp_path / "cursor.json")
    Follower(lambda s, l=500: log.since(s, l), [got], pos, first="start").step()
    assert got.seen == [1, 2, 3, 4, 5, 6]
    log.close()
    for s in ("-wal", "-shm"):
        if os.path.exists(p + s):
            os.remove(p + s)
    shutil.copy(p + ".bak", p)
    log = EventLog(p)
    for i in range(3):
        pub(10 + i)
    got.seen.clear()
    f = Follower(lambda s, l=500: log.since(s, l), [got], FilePosition(tmp_path / "cursor.json"), first="start")
    f.step()
    assert got.seen == [7, 8, 9] and f.error is None


class LogFeed(Feed):
    def __init__(self, events, log="a", last=None):
        super().__init__(events)
        self.log, self.last = log, last

    def __call__(self, since, limit=500):
        page = super().__call__(since, limit)
        return {**page, "log": self.log, **({"last_seq": self.last} if self.last is not None else {})}


def test_a_new_log_is_read_from_its_start_and_the_log_id_is_kept(tmp_path):
    logs, got = [], Got()
    pos = FilePosition(tmp_path / "c.json")
    f = Follower(LogFeed([ev(1), ev(2), ev(3)]), [got], pos, first="end", name="x", log=logs.append)
    f.step()
    assert json.loads((tmp_path / "c.json").read_text()) == {"since": 3, "log": "a"}
    f.fetch = LogFeed([ev(1), ev(2)], log="b")             # web-api's database was replaced
    f.step()
    assert got.seen == [1, 2] and logs[-1] == "x: web-api's event log changed (a -> b); reading it from its start"
    assert json.loads((tmp_path / "c.json").read_text()) == {"since": 2, "log": "b"}


def test_a_position_past_the_end_of_the_same_log_moves_back(tmp_path):
    logs, got = [], Got()
    kv = {"feed_seq": "9", "feed_log": "a"}
    pos = KvPosition(kv.get, kv.__setitem__)
    feed = LogFeed([ev(1), ev(2), ev(3)])
    f = Follower(feed, [got], pos, name="x", log=logs.append)
    f.step()
    assert got.seen == [] and kv["feed_seq"] == "3" and "past the event log's end (3)" in logs[-1]
    feed.events.append(ev(4))
    f.step()
    assert got.seen == [4]
