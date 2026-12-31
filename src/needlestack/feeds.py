"""Derived feeds of the event log: recently played (the catalog's GET /recent-tracks, built from the events it
keeps) and its RSS (public's GET /recent.rss).

Pure functions of events, so the same code serves production and the test rig."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import format_datetime

from needlestack.contracts.rss import MEDIA, NS


def _when(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def recent_tracks(events, limit=50):
    """Identified tracks, newest first. A re-identification of the same track in the same play
    replaces the earlier one; back-to-back repeats of the same song collapse."""
    by_slot = {}
    for ev in events:
        if ev["type"] != "track.identified":
            continue
        d = ev["data"]
        t = d["track"]
        by_slot[(d["play_id"], d["index"])] = {
            "guid": f"{d['play_id']}-{d['index']}", "ts": ev["ts"], "seq": ev["seq"],
            "title": t["title"], "artist": t.get("artist"), "album": t.get("album"),
            "record_id": t.get("record_id"), "image": t.get("image")}
    items, prev = [], None
    # by event time, not seq: a producer's outbox can deliver old events after newer ones
    for it in sorted(by_slot.values(), key=lambda x: (_when(x["ts"]), x["seq"])):
        key = ((it["artist"] or "").casefold(), it["title"].casefold())
        if key != prev:
            items.append(it)
        prev = key
    return list(reversed(items))[:limit]


def render_rss(items, title, link, description="Tracks recently identified on the turntable, newest first."):
    ET.register_namespace("ns", NS)
    ET.register_namespace("media", MEDIA)
    rss = ET.Element("rss", {"version": "2.0"})
    ch = ET.SubElement(rss, "channel")
    for k, v in (("title", f"{title} — recently played"), ("link", link), ("description", description), ("ttl", "5")):
        ET.SubElement(ch, k).text = v
    for it in items:
        e = ET.SubElement(ch, "item")
        ET.SubElement(e, "title").text = f"{it['artist']} — {it['title']}" if it["artist"] else it["title"]
        ET.SubElement(e, "guid", {"isPermaLink": "false"}).text = it["guid"]
        ET.SubElement(e, "pubDate").text = format_datetime(_when(it["ts"]))
        if it["album"]:
            ET.SubElement(e, "category").text = it["album"]
        for k in ("record_id", "artist", "title", "album"):
            if it[k]:
                ET.SubElement(e, f"{{{NS}}}{'record' if k == 'record_id' else k}").text = it[k]
        if it["image"]:
            ET.SubElement(e, f"{{{MEDIA}}}thumbnail", {"url": it["image"]})
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(rss, encoding="utf-8")
