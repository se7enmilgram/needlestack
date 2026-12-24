"""Recognizer plugins (docs/identifier.md, "Recognizer"): opt-in with ``[identifier] recognizers``.

A recognizer is an object with
  name        the source name in events and the matcher ("shazam")
  clip_s      how much audio it wants (seconds)
  offsets     True if it says where in the song the clip starts (enables the length schedule)
  identify(pcm, rate) -> None or {"title", "artist", "album"?, "key"?, "isrc"?, "image"?, "url"?, "offset"?}
              pcm = s16le mono. May block; the identifier abandons a call after ``timeout_s``.

``load(names, cfg)`` builds the enabled ones; a plugin whose dependency is missing raises ``ImportError`` naming the
extra to install. Third parties register with ``REGISTRY[name] = factory(cfg) -> recognizer``.
"""
from __future__ import annotations

import asyncio
import io
import wave

TIMEOUT_S = 30


class Shazam:
    """Shazam through the unofficial shazamio client: personal use only (config.schema.json says so too)."""
    name = "shazam"
    clip_s = 12
    offsets = True

    def __init__(self, cfg=None, timeout_s=TIMEOUT_S):
        try:
            from shazamio import Shazam as _S          # noqa: PLC0415
        except ImportError as e:
            raise ImportError("recognizer shazam needs the shazam extra: pip install 'needlestack[shazam]'") from e
        self._S, self.timeout_s = _S, timeout_s

    def identify(self, pcm, rate=16000):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm)

        async def go():                       # a stalled connection can hang forever: cap it
            return await asyncio.wait_for(self._S().recognize(buf.getvalue()), self.timeout_s)
        return parse_shazam(asyncio.run(go()))


def parse_shazam(r):
    t = (r or {}).get("track")
    if not t:
        return None
    meta = {m.get("title"): m.get("text") for s in t.get("sections", []) for m in s.get("metadata", []) or []}
    img = t.get("images") or {}
    match = (r.get("matches") or [{}])[0]
    out = {"title": t.get("title"), "artist": t.get("subtitle") or "", "album": meta.get("Album"),
           "key": t.get("key"), "isrc": t.get("isrc"), "image": img.get("coverarthq") or img.get("coverart"),
           "url": t.get("url"), "offset": match.get("offset")}
    return out if out["title"] else None


REGISTRY = {"shazam": lambda cfg: Shazam(cfg)}


def load(names, cfg=None):
    out = []
    for n in names:
        if n not in REGISTRY:
            raise ValueError(f"recognizer {n!r} isn't available (known: {', '.join(sorted(REGISTRY))})")
        out.append(REGISTRY[n](cfg))
    return out
