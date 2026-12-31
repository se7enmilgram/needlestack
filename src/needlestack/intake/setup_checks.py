"""Setup for intake (intake/setup.toml): the reader's server and its models."""
from __future__ import annotations

import json
import os
import urllib.request

from needlestack.setup import SetupCheckFailed


def _models(url, key="", opener=None):
    req = urllib.request.Request(url.rstrip("/") + "/models", headers={"Authorization": f"Bearer {key}"} if key else {})
    with (opener or urllib.request.urlopen)(req, timeout=10) as r:
        return [m["id"] for m in json.loads(r.read()).get("data", []) if m.get("id")]


def _key(ctx):
    name = ctx.get("intake.reader.api_key_env")
    return (ctx.secret(name) or os.environ.get(name, "")) if name else ""


def server(url, ctx, opener=None):
    """The reader's API answers its model list (nothing is read or sent)."""
    try:
        ids = _models(url, _key(ctx), opener)
    except Exception as e:
        raise SetupCheckFailed(f"{url} didn't answer /models ({e})")
    return f"{len(ids)} model(s) there"


def models(ctx, opener=None):
    """The menu: the models the reader's server has."""
    return [{"value": m, "label": m} for m in _models(ctx.get("intake.reader.url"), _key(ctx), opener)]
