"""Readers: find the labels / sleeves in a photo, then read one crop. A reader is chosen in [intake.reader]:

    manual         nothing is read: each photo is one item and you type what it is (the default: no model needed)
    openai_compat  any OpenAI-compatible chat API with a vision model (a local server by default; a hosted one with a
                   key is an opt-in). Two passes: the whole photo -> boxes, then each crop at full resolution -> text.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import time
import urllib.error
import urllib.request

FIND = """This photo shows vinyl records: 7-inch singles, LPs, their labels or their sleeves.
Find EVERY record label (the round paper label in the centre of a disc) and every album cover (a square sleeve front)
that is visible. Answer with a JSON array only, no prose:
[{"bbox_2d": [x1, y1, x2, y2], "type": "label" | "cover", "rotation": 0 | 90 | 180 | 270}]
bbox_2d is the box in this image. rotation = degrees clockwise to turn it so its printed text reads upright."""

READ = {
    "label": """This is one record label (a 7-inch single or an LP label). Read what is printed on it, field by field.
A label carries many names and numbers. Put each in its own field, so that only the right ones are the artist, the
title and the catalog number:
- artist: the performer (not the writer, producer or arranger).
- title: the song on this side (for an LP label: the album title).
- catno: the record company's number for this record, usually printed large near the company name or the edge
  (e.g. "45-3372", "DE 829", "F-101").
- matrix: a matrix or master number: often smaller, under or beside the title, with letters like ST-, ZTSP- or a
  side suffix (e.g. "ST-A-32899", "ZTSP-64862"). Never put it in catno.
- time: a playing time ("2:45"). rpm: "33", "45" or "78" if printed.
- writers: the songwriters (often in brackets under the title). publisher: the publisher and rights society (BMI,
  ASCAP). producer: "Produced by", "Arranged by" and the like.
- album: "From the album ..." text. year: a year if printed.
- promo: true if it says promotion, promotional copy, not for sale, DJ copy, audition or the like.
- sound: "stereo" or "mono" if printed.
- other: any other text or stickers (shop stickers, prices, handwriting), as short strings.
Answer with JSON only, no prose:
{"artist": "...", "title": "...", "side": "A" | "B" | null, "label": "record company", "catno": "...", "matrix": "...",
 "time": "...", "rpm": "...", "writers": "...", "publisher": "...", "producer": "...", "album": "...", "year": "...",
 "promo": false, "sound": null, "other": []}
Use null for anything you can't read. Do not invent text that isn't printed.""",
    "cover": """This is one album cover (a record sleeve). Read what is printed on it.
Answer with JSON only, no prose:
{"artist": "...", "title": "the album title", "label": "record company if printed", "catno": "catalog number if printed"}
Use null for anything you can't read. Do not invent text that isn't printed.""",
}
FIELDS = ("artist", "title", "side", "label", "catno", "year")
EXTRA = ("matrix", "time", "rpm", "writers", "publisher", "producer", "album", "sound")   # read so they aren't the above


class ReaderError(Exception):
    pass


def parse_json(text, want):
    """The first JSON array (want=list) or object (want=dict) in a model's answer, tolerating code fences and prose."""
    m = re.search(r"\[.*\]" if want is list else r"\{.*\}", text or "", re.S)
    if not m:
        raise ReaderError(f"no JSON {'array' if want is list else 'object'} in the answer")
    try:
        out = json.loads(m.group(0))
    except ValueError as e:
        raise ReaderError(f"the answer isn't valid JSON: {e}") from None
    if not isinstance(out, want):
        raise ReaderError("the answer has the wrong shape")
    return out


def _blank(v):
    return not v or v.lower() in ("null", "none", "unknown", "n/a", "...")


def clean_read(d):
    """A model's read -> {field: str} with nulls, "null" and placeholders dropped; the extra fields (matrix, time,
    writers, ...) kept alongside, "promo" as true or absent, "other" as a short list. A catalog number that is the
    matrix number is dropped: it's the wrong number."""
    out = {}
    for k in EXTRA:
        v = d.get(k)
        if isinstance(v, (str, int)) and not _blank(v := re.sub(r"\s+", " ", str(v)).strip()):
            out[k] = v.lower() if k == "sound" else v
    if out.get("sound") not in (None, "stereo", "mono"):
        del out["sound"]
    if d.get("promo") is True:
        out["promo"] = True
    other = [re.sub(r"\s+", " ", str(x)).strip() for x in d.get("other") or [] if isinstance(x, (str, int))] \
        if isinstance(d.get("other"), list) else []
    if [x for x in other if not _blank(x)]:
        out["other"] = [x for x in other if not _blank(x)][:8]
    for k in FIELDS:
        v = d.get(k)
        if v is None or not isinstance(v, (str, int)):
            continue
        v = re.sub(r"\s+", " ", str(v)).strip()
        if not v or v.lower() in ("null", "none", "unknown", "n/a", "...") or v.startswith("the song title") or v.startswith("catalog number"):
            continue
        out[k] = v.upper()[:1] if k == "side" and v[:1].upper() in "ABCD" else v
        if k == "side" and out[k] not in "ABCD":
            del out[k]
    m = lambda c: re.sub(r"[^0-9a-z]", "", (c or "").lower())
    if out.get("catno") and out.get("matrix") and m(out["catno"]) == m(out["matrix"]):
        del out["catno"]
    return out


def clean_boxes(found):
    """[{"box": [x1, y1, x2, y2] in 0..1000, "type", "rotation"}] from a model's answer; nonsense boxes dropped."""
    out = []
    for b in found:
        if not isinstance(b, dict):
            continue
        box = b.get("bbox_2d") or b.get("box")
        if not (isinstance(box, list) and len(box) == 4 and all(isinstance(x, (int, float)) for x in box)):
            continue
        x1, y1, x2, y2 = (max(0.0, min(1000.0, float(x))) for x in box)
        if x2 - x1 < 20 or y2 - y1 < 20:
            continue
        rot = b.get("rotation") if b.get("rotation") in (0, 90, 180, 270) else 0
        out.append({"box": [x1, y1, x2, y2], "type": "cover" if b.get("type") == "cover" else "label", "rotation": rot})
    return out


class Manual:
    name = "manual"

    def find(self, image):
        return []

    def read(self, image, kind):
        return {}


class OpenAICompat:
    """A vision model behind an OpenAI-compatible /chat/completions. `body` is merged into every request (e.g.
    {"chat_template_kwargs": {"enable_thinking": false}} for a reasoning model)."""
    name = "openai_compat"

    def __init__(self, url, model, api_key=None, timeout_s=300, find_size=1280, read_size=768, body=None, opener=None):
        self.url, self.model, self.key = url.rstrip("/"), model, api_key
        self.timeout, self.find_size, self.read_size = timeout_s, find_size, read_size
        self.body = body or {}
        self._open = opener or urllib.request.urlopen

    def _ask(self, image, prompt, size, max_tokens):
        im = image.copy()
        im.thumbnail((size, size))
        b = io.BytesIO()
        im.convert("RGB").save(b, "JPEG", quality=88)
        body = {"model": self.model, "temperature": 0, "max_tokens": max_tokens, **self.body,
                "messages": [{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(b.getvalue()).decode()}},
                    {"type": "text", "text": prompt}]}]}
        h = {"Content-Type": "application/json", **({"Authorization": f"Bearer {self.key}"} if self.key else {})}
        req = urllib.request.Request(self.url + "/chat/completions", json.dumps(body).encode(), h)
        try:
            with self._open(req, timeout=self.timeout) as r:
                out = json.load(r)
        except urllib.error.HTTPError as e:
            raise ReaderError(f"the reader said {e.code}: {e.read(300).decode(errors='replace')}") from None
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise ReaderError(f"the reader is unreachable: {e}") from None
        try:
            return out["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise ReaderError("the reader's answer has no message") from None

    def find(self, image):
        return clean_boxes(parse_json(self._ask(image, FIND, self.find_size, 1500), list))

    def read(self, image, kind):
        return clean_read(parse_json(self._ask(image, READ.get(kind, READ["label"]), self.read_size, 700), dict))


def make(cfg):
    r = cfg["intake"]["reader"]
    if r["kind"] == "manual":
        return Manual()
    if r["kind"] == "openai_compat":
        key = os.environ.get(r["api_key_env"]) if r.get("api_key_env") else None
        return OpenAICompat(r["url"], r["model"], key, r["timeout_s"], r["find_size"], r["read_size"], r.get("body"))
    raise ValueError(f"unknown reader {r['kind']}")


def timed(fn, *a):
    t = time.monotonic()
    out = fn(*a)
    return out, time.monotonic() - t
