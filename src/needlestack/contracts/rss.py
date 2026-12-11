"""Contract for the recently-played feed (GET /recent.rss): RSS 2.0 plus Needlestack extension elements.

JSON Schema can't describe XML, so the contract is this checker plus fixtures in
contracts/examples/rss/ (valid) and contracts/examples/rss/invalid/ (must fail).

Required per item: title, guid (unique), pubDate (RFC 822), ns:title. Optional: ns:artist, ns:album,
ns:record (a record id), media:thumbnail@url, link, category, description. Items are newest first."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

NS = "https://se7enmilgram.github.io/needlestack/ns/rss/1"
MEDIA = "http://search.yahoo.com/mrss/"
RECORD_ID = re.compile(r"^[a-z][a-z0-9]*:.+$")


def rss_errors(xml: bytes | str, ns: str = NS) -> list[str]:
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as e:
        return [f"not XML: {e}"]
    errs = []
    if root.tag != "rss" or root.get("version") != "2.0":
        return ["root must be <rss version=\"2.0\">"]
    chans = root.findall("channel")
    if len(chans) != 1:
        return ["exactly one <channel>"]
    ch = chans[0]
    for k in ("title", "link", "description"):
        if not (ch.findtext(k) or "").strip():
            errs.append(f"channel/{k} missing")
    guids, last = set(), None
    for i, it in enumerate(ch.findall("item")):
        where = f"item[{i}]"
        for k in ("title", "guid", "pubDate"):
            if not (it.findtext(k) or "").strip():
                errs.append(f"{where}/{k} missing")
        g = it.findtext("guid")
        if g in guids:
            errs.append(f"{where}/guid duplicate {g!r}")
        guids.add(g)
        try:
            when = parsedate_to_datetime(it.findtext("pubDate") or "")
            if when.tzinfo is None:
                raise ValueError("no zone")
            if last is not None and when > last:
                errs.append(f"{where}: not newest-first")
            last = when
        except (TypeError, ValueError):
            errs.append(f"{where}/pubDate not RFC 822 with a zone")
        if not (it.findtext(f"{{{ns}}}title") or "").strip():
            errs.append(f"{where}: <{{{ns}}}title> missing (wrong extension namespace?)")
        rec = it.findtext(f"{{{ns}}}record")
        if rec is not None and not RECORD_ID.match(rec):
            errs.append(f"{where}: record {rec!r} is not a record id")
        th = it.find(f"{{{MEDIA}}}thumbnail")
        if th is not None and not th.get("url"):
            errs.append(f"{where}: media:thumbnail without url")
    return errs
