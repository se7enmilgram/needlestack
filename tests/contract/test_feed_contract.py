"""The event-feed contract (docs/api.md#feed). Runs against FakeFeed today; the real web-api gets
an adapter with the same three methods and this module is parametrised over both."""
import pytest

import vinyl_contracts as vc
from fakes.feed import FakeFeed


@pytest.fixture(params=["fake"])
def feed(request):
    return FakeFeed(retain=5)


def test_seq_strictly_increases(feed):
    a = feed.publish("play.started", "identifier", {"play_id": 1})
    b = feed.publish("listeners.changed", "web-api", {"count": 1})
    assert b["seq"] > a["seq"]


def test_published_events_are_valid(feed):
    vc.validate("event", feed.publish("play.started", "identifier", {"play_id": 1}))


def test_invalid_publish_is_rejected_and_burns_no_seq(feed):
    with pytest.raises(vc.ContractError):
        feed.publish("play.started", "identifier", {"play_id": 1, "shelf_light": "on"})
    assert feed.publish("play.started", "identifier", {"play_id": 1})["seq"] == 1


def test_since_returns_only_newer_events(feed):
    for i in range(1, 4):
        feed.publish("listeners.changed", "web-api", {"count": i})
    assert [e["seq"] for e in feed.since(1)] == [2, 3]
    assert feed.since(3) == []


def test_catch_up_equals_live(feed):
    live = []
    feed.subscribe(live.append)
    feed.publish("play.started", "identifier", {"play_id": 7})
    feed.publish("play.ended", "identifier", {"play_id": 7, "duration_s": 60, "quality": "clean"})
    assert live == feed.since(0)
    assert vc.fold_now(live) == vc.fold_now(feed.since(0))


def test_retention_keeps_newest(feed):
    for i in range(8):
        feed.publish("listeners.changed", "web-api", {"count": i})
    assert [e["seq"] for e in feed.since(0)] == [4, 5, 6, 7, 8]
