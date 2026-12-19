"""Test rig for the derived feeds: the synthetic evening -> recent.rss and plays.json, checked against
their contracts and against what the evening actually contained."""
import json
from pathlib import Path

import pytest

import needlestack.contracts as vc
from needlestack.catalog.plays import plays_from_events
from needlestack.contracts.rss import NS, rss_errors
from needlestack.testkit import scenario
from needlestack.webapi import feeds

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


def _ev(seq, ts, typ, **data):
    return {"seq": seq, "v": 1, "ts": ts, "type": typ, "source": "identifier", "data": data}


def test_play_history_from_the_old_catalog_counts_until_as_of():
    cat = scenario.catalog()
    up = scenario.UP["record_id"]
    n = len(next(a for a in cat["albums"] if a["id"] == up)["tracks"])
    history = {"as_of": "2026-12-10T20:00:00Z", "plays": {"version": 1, "generated": "2026-12-10T20:00:00Z", "records": {
        up: {"last_played": "2026-11-26", "heard": [0], "ntracks": n, "plays": 3},
        "rg:not-in-the-catalog": {"last_played": "2026-11-01", "heard": [], "ntracks": 1, "plays": 1}}}}
    evs = [_ev(1, "2026-12-10T19:00:00Z", "play.started", play_id=1),          # before as_of: in the history already
           _ev(2, "2026-12-10T19:05:00Z", "play.labelled", play_id=1, record_id=up, side="A"),
           _ev(3, "2026-12-10T21:00:00Z", "play.started", play_id=2),
           _ev(4, "2026-12-10T21:01:00Z", "track.identified", play_id=2, index=0, method="recognizer",
               track={"title": cat_title(cat, up, 1)}),                         # no record id: the label names it
           _ev(5, "2026-12-10T21:09:00Z", "play.labelled", play_id=2, record_id=up, side="A")]
    doc = plays_from_events(evs, cat, tz="America/Denver", history=history)
    vc.validate("plays", doc)
    r = doc["records"][up]
    assert r["plays"] == 4 and r["last_played"] == "2026-12-10" and r["heard"] == [0, 1]
    assert "rg:not-in-the-catalog" not in doc["records"]
    changed = json.loads(json.dumps(history))
    changed["plays"]["records"][up]["ntracks"] = n + 1                          # tracklist changed since: indices unsafe
    assert plays_from_events(evs, cat, history=changed)["records"][up]["heard"] == [1]


def cat_title(cat, rid, i):
    return next(a for a in cat["albums"] if a["id"] == rid)["tracks"][i]["title"]


def test_play_history_import_reaches_catalog_json(tmp_path):
    from needlestack.catalog.importer import import_play_history
    from needlestack.catalog.service import CatalogService
    from needlestack.catalog.store import CatalogStore
    cfg = vc.load_config({"catalog": {"db": str(tmp_path / "c.sqlite3"), "covers": str(tmp_path / "covers")}})
    store = CatalogStore(cfg["catalog"]["db"])
    up = scenario.UP
    a = next(x for x in scenario.catalog()["albums"] if x["id"] == up["record_id"])
    store.add({k: a[k] for k in ("id", "kind", "artist", "title", "tracks")}, status="confirmed")
    doc = {"version": 1, "generated": "2026-12-18T00:00:00Z",
           "records": {a["id"]: {"last_played": "2026-12-08", "heard": [0], "ntracks": len(a["tracks"]), "plays": 3}}}
    assert import_play_history(store, doc, "2026-12-19T03:00:00Z") == 1
    svc = CatalogService(cfg, store=store)
    alb = next(x for x in svc.catalog()["albums"] if x["id"] == a["id"])
    assert alb["plays"] == 3 and alb["last_played"] == "2026-12-08" and alb["tracks"][0]["heard"]
    with pytest.raises(ValueError):
        import_play_history(store, doc, "yesterday")
