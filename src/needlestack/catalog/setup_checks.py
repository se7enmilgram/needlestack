"""Setup for the catalog (catalog/setup.toml)."""
from __future__ import annotations

import json
import urllib.request

from needlestack.setup import SetupCheckFailed

PROJECT = "https://github.com/se7enmilgram/needlestack"


def discogs_check(token, contact=PROJECT, opener=None):
    """The Discogs username a token belongs to (raises on a refused token)."""
    req = urllib.request.Request("https://api.discogs.com/oauth/identity",
                                 headers={"Authorization": f"Discogs token={token}",
                                          "User-Agent": f"Needlestack-setup ( {contact} )"})
    with (opener or urllib.request.urlopen)(req, timeout=15) as r:
        return json.loads(r.read())["username"]


def discogs_identity(token, ctx, opener=None):
    try:
        user = discogs_check(token, ctx.get("catalog.contact") or PROJECT, opener)
    except Exception as e:
        raise SetupCheckFailed(f"Discogs refused the token ({e})")
    return f"Discogs user {user}. Import your collection with: needlestack import discogs {user}"
