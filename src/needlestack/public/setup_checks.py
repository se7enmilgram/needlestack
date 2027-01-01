"""Setup for the public component (public/setup.toml)."""
from __future__ import annotations


def site_dir(ctx):
    """The served model (the default): public serves <data>/site, which the publisher writes (a dir target)."""
    return str(ctx.paths.data / "site")
