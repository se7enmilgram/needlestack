"""Test rig for the derived feeds: the synthetic evening -> recent.rss and plays.json, checked against
their contracts and against what the evening actually contained."""
import json
from pathlib import Path

import pytest

import needlestack.contracts as vc
from needlestack.catalog.plays import plays_from_events
from needlestack.contracts.rss import NS, rss_errors
from needlestack.testkit import scenario
from needlestack import feeds

ROOT = Path(__file__).resolve().parents[1]
RSS = ROOT / "contracts" / "examples" / "rss"


@pytest.fixture(scope="module")
def evening():
    return [{"seq": i, **e} for i, e in enumerate(scenario.evening(), 1)]


@pytest.mark.parametrize("p", sorted(RSS.glob("*.xml")), ids=lambda p: p.stem)
def test_valid_rss_fixture(p):
    assert rss_errors(p.read_bytes()) == []


@pytest.mark.parametrize("p", sorted((RSS / "invalid").glob("*.xml")), ids=lambda p: p.stem)
def test_invalid_rss_fixture(p):
    assert rss_errors(p.read_bytes())


def test_rss_from_the_evening(evening):
    items = feeds.recent_tracks(evening)
    identified = [e for e in evening if e["type"] == "track.identified"]
    assert len(items) == len(identified) == 9
    assert items[0]["title"] == "Gettin' Live" and items[-1]["title"] == "Disorder"   # newest first
    xml = feeds.render_rss(items, "Now spinning", "https://example.github.io/records/")
    assert rss_errors(xml) == []
    assert f'xmlns:ns="{NS}"'.encode() in xml


def test_rss_collapses_reidentification_and_repeats(evening):
    again = dict(next(e for e in evening if e["type"] == "track.identified"), seq=10_000)
    assert len(feeds.recent_tracks(evening + [again])) == 9
    rep = dict(again, seq=10_001, ts="2026-12-10T23:00:00Z", data=dict(again["data"], play_id=99, index=0))
    items = feeds.recent_tracks(evening + [rep])
    assert len(items) == 10          # a second play of the same song later is a new item
    assert rss_errors(feeds.render_rss(items, "t", "https://e.org/")) == []


def test_rss_limit(evening):
    assert len(feeds.recent_tracks(evening, limit=3)) == 3


def test_plays_from_the_evening(evening):
    cat = scenario.catalog()
    vc.validate("catalog", cat)
    doc = plays_from_events(evening, cat, generated="2026-12-10T21:00:00Z")
    vc.validate("plays", doc)
    assert vc.semantic_errors("plays", doc) == []
    assert doc == vc.examples("plays")["evening"]          # the committed fixture IS the rig's output


def test_plays_ignore_undone_and_rejected(evening):
    cat = scenario.catalog()
    ml = scenario.ML["record_id"]
    assert ml not in plays_from_events(evening, cat)["records"]
    rej = {"seq": 20_000, "v": 1, "ts": "2026-12-10T22:00:00Z", "type": "play.rejected", "source": "cli",
           "data": {"play_id": 1, "reason": "wrong record"}}
    assert scenario.UP["record_id"] not in {k for k, v in plays_from_events(evening + [rej], cat)["records"].items() if v["plays"]}


def test_plays_local_date_uses_site_timezone(evening):
    late = [dict(e, ts="2026-12-11T03:30:00Z") if e["type"] == "play.started" and e["data"]["play_id"] == 1 else e for e in evening]
    doc = plays_from_events(late, scenario.catalog(), tz="America/Denver")
    assert doc["records"][scenario.UP["record_id"]]["last_played"] == "2026-12-10"


def test_rss_orders_by_time_when_an_outbox_delivers_late(evening):
    late = {"seq": 30_000, "v": 1, "ts": "2026-12-10T18:00:00Z", "type": "track.identified", "source": "identifier",
            "data": {"play_id": 77, "index": 0, "method": "local", "evidence": ["queued while web-api was down"],
                     "track": {"title": "Earlier Song", "artist": "Someone"}}}
    items = feeds.recent_tracks(evening + [late])
    assert items[-1]["title"] == "Earlier Song"
    assert rss_errors(feeds.render_rss(items, "t", "https://e.org/")) == []
