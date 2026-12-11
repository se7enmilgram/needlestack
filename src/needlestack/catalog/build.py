"""catalog.json from the store (+ plays.json for the per-install play fields). Pure apart from reading the store."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

import needlestack.contracts as vc

from .store import album_doc


def build_catalog(store, plays=None, generated=None):
    stats = (plays or {}).get("records", {})
    albums = [album_doc(r, stats.get(r["id"])) for r in store.list("confirmed")]
    etag = hashlib.sha256(json.dumps(albums, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
    doc = {"version": 1, "generated": generated or datetime.now(timezone.utc).date().isoformat(),
           "etag": etag, "count": len(albums), "albums": albums}
    vc.validate("catalog", doc)
    errs = vc.semantic_errors("catalog", doc)
    if errs:
        raise vc.ContractError("catalog", errs)
    return doc
