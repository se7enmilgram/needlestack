"""Setup for the stream (stream/setup.toml)."""
from __future__ import annotations


def ready(ctx):
    """With capture's encoder as its upstream (no stream.upstream), capture on this machine must encode."""
    if ctx.get("stream.upstream") or "capture" not in ctx.here or ctx.get("capture.encode"):
        return None
    return ("not started: capture doesn't encode ([capture] encode = false). Run `needlestack setup capture` and "
            "answer yes to the encoder, or give the stream another upstream")
