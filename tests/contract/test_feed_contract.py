"""The event-feed contract (docs/api.md#feed), run against every implementation of it."""
import pytest

import needlestack.contracts as vc
from fakes.feed import FakeFeed
from needlestack.testkit import scenario
from needlestack.webapi.eventlog import EventLog, epoch_of

DAY = 86400
T0 = epoch_of("2026-12-10T19:00:00Z")


@pytest.fixture(params=["fake", "sqlite"])
def make(request, tmp_path):
    made = []

    def _make(**kw):
        kw.setdefault("clock", lambda: T0)
        f = FakeFeed(**kw) if request.param == "fake" else EventLog(str(tmp_path / "events.sqlite3"), **kw)
        made.append(f)
        return f
    yield _make
    for f in made:
        f.close()


def ev(type="listeners.changed", data=None, ts=None):
    return {"v": 1, "type": type, "source": "web-api", "data": data if data is not None else {"count": 1},
            **({"ts": ts} if ts else {})}


def test_default_retention_is_14_days(make):
    assert make().retention_days == 14 == vc.load_config()["web_api"]["retention_days"]


def test_scaffold_evening_round_trips(make):
    f = make()
    out = [f.publish(e) for e in scenario.evening()]
    assert [e["seq"] for e in out] == list(range(1, len(out) + 1))
    page = f.since(0, limit=1000)
    vc.validate("api#/$defs/events_page", page)
    assert page["events"] == out and page["last_seq"] == len(out)


def test_published_events_are_valid_and_stamped(make):
    e = make().publish(ev())
    vc.validate("event", e)
    assert e["ts"].endswith("Z")


def test_invalid_publish_is_rejected_and_burns_no_seq(make):
    f = make()
    with pytest.raises(vc.ContractError):
        f.publish(ev("play.started", {"play_id": 1, "shelf_light": "on"}))
    with pytest.raises(vc.ContractError):
        f.publish({**ev(), "seq": 7})                 # seq is web-api's to assign
    assert f.publish(ev())["seq"] == 1


def test_since_and_limit(make):
    f = make()
    for i in range(5):
        f.publish(ev(data={"count": i}))
    assert [e["seq"] for e in f.since(1, limit=2)["events"]] == [2, 3]
    assert f.since(5)["events"] == [] and f.since(5)["last_seq"] == 5


def test_catch_up_equals_live(make):
    f = make()
    live = []
    f.subscribe(live.append)
    for e in scenario.evening():
        f.publish(e)
    assert live == f.since(0, limit=1000)["events"]
    assert vc.fold_now(live) == vc.fold_now(f.since(0, limit=1000)["events"])


def test_purge_by_age_and_seq_never_reused(make):
    f = make()
    f.publish(ev(ts="2026-11-20T00:00:00Z"))          # 20 days old
    f.publish(ev(ts="2026-12-01T00:00:00Z"))          # 9 days old
    assert f.purge(now=T0) == 1
    page = f.since(0)
    assert [e["seq"] for e in page["events"]] == [2] and page["oldest_seq"] == 2
    assert f.publish(ev())["seq"] == 3


def test_retention_is_configurable(make):
    f = make(retention_days=30)
    f.publish(ev(ts="2026-11-20T00:00:00Z"))
    assert f.purge(now=T0) == 0


def test_sqlite_survives_restart(tmp_path):
    p = str(tmp_path / "e.sqlite3")
    a = EventLog(p)
    a.publish(ev())
    a.publish(ev())
    a.close()
    b = EventLog(p)
    assert b.since(0)["last_seq"] == 2 and b.publish(ev())["seq"] == 3
    b.close()


def test_every_page_names_its_log(make):
    f = make()
    page = f.since(0)
    vc.validate("api#/$defs/events_page", page)
    assert page["log"] and f.since(0)["log"] == page["log"]


def test_sqlite_log_id_is_kept_and_seq_survives_a_restore(tmp_path):
    p = tmp_path / "e.sqlite3"
    a = EventLog(str(p))
    a.publish(ev())
    a._db.execute("PRAGMA wal_checkpoint(FULL)")
    snapshot, log_id = p.read_bytes(), a.log_id
    a.publish(ev())
    a.publish(ev())
    a.close()
    for s in ("-wal", "-shm"):
        (tmp_path / f"e.sqlite3{s}").unlink(missing_ok=True)
    p.write_bytes(snapshot)                                # docs/backups.md: restore
    b = EventLog(str(p))
    assert b.log_id == log_id and b.since(0)["last_seq"] == 3 and b.publish(ev())["seq"] == 4
    b.close()
    p.unlink()                                             # a new database: a new log
    c = EventLog(str(p))
    assert c.log_id != log_id and c.publish(ev())["seq"] == 5
    c.close()
