"""Covers for the panel: fetched once, cut to a square baseline JPEG that fits the panel, sent in chunks.
Needs Pillow (`pip install needlestack[panel]`); without it the panel shows no artwork."""
from __future__ import annotations

import base64
import io
import math
import urllib.parse
import urllib.request

MAX_BYTES = 12000
CHUNK = 768          # raw bytes per frame: 1024 base64 characters


def resolve(image, base):
    """track.image is a URL or a site-relative path (covers/<file>) served by the catalog (getCover)."""
    if not image:
        return None
    if urllib.parse.urlparse(image).scheme in ("http", "https"):
        return image
    return base.rstrip("/") + "/" + image.lstrip("/")


def fetch(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "needlestack-panel"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(4 * 1024 * 1024)


def to_jpeg(data, px, max_bytes=MAX_BYTES):
    """Square-crop, scale to px, baseline (not progressive) JPEG under max_bytes, or None."""
    try:
        from PIL import Image
    except ImportError:
        return None
    im = Image.open(io.BytesIO(data)).convert("RGB")
    w, h = im.size
    side = min(w, h)
    im = im.crop(((w - side) // 2, (h - side) // 2, (w - side) // 2 + side, (h - side) // 2 + side))
    im = im.resize((px, px), Image.LANCZOS)
    for q in (85, 75, 65, 55, 45, 35):
        out = io.BytesIO()
        im.save(out, "JPEG", quality=q, progressive=False, optimize=True)
        if out.tell() <= max_bytes:
            return out.getvalue()
    return None


def frames(aid, jpeg):
    parts = max(1, math.ceil(len(jpeg) / CHUNK))
    return [{"t": "art", "id": aid, "size": len(jpeg), "part": i, "parts": parts,
             "data": base64.b64encode(jpeg[i * CHUNK:(i + 1) * CHUNK]).decode()} for i in range(parts)]
