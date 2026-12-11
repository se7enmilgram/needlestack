"""Import a catalog.json (the contract shape) into a catalog database: moving an existing catalog to Needlestack,
or restoring one. Run it with the catalog service stopped (it writes the database directly):

    python -m needlestack.catalog.importer [--config needlestack.toml] catalog.json [--covers DIR]

- Track lists whose discs were numbered separately are disc-qualified (1-1 .. 2-9).
- Covers given as site-relative paths are copied from --covers (default: next to catalog.json) into [catalog] covers.
- Records already in the database are skipped; anything the contract refuses is listed, and nothing of it is written.
- Play statistics in the file (plays, last_played, heard) are not imported: they come from the event feed."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

import needlestack.contracts as vc

from .positions import requalify
from .resolve import cover_file
from .store import CatalogStore


def import_catalog(store, doc, covers_from=None, covers_to=None):
    """-> {"added", "skipped", "refused": [str], "requalified": [id], "covers": n}."""
    out = {"added": 0, "skipped": 0, "refused": [], "requalified": [], "covers": 0}
    for a in doc.get("albums", []):
        if store.exists(a["id"]):
            out["skipped"] += 1
            continue
        album = dict(a)
        fixed = requalify(a["tracks"])
        if fixed is not a["tracks"]:
            album["tracks"] = fixed
            out["requalified"].append(a["id"])
        cover = a.get("cover")
        if cover and not cover.startswith(("http://", "https://")) and covers_from and covers_to:
            src = Path(covers_from) / Path(cover).name
            if src.is_file():
                name = cover_file(a["id"], src.read_bytes()[:16])
                Path(covers_to).mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, Path(covers_to) / name)
                album["cover"] = f"covers/{name}"
                out["covers"] += 1
            else:
                album["cover"] = None
        try:
            store.add_album(album)
            out["added"] += 1
        except vc.ContractError as e:
            out["refused"].append(f"{a['id']} ({a.get('artist')} - {a.get('title')}): {e.errors[0]}")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Import a catalog.json into the catalog database")
    ap.add_argument("--config")
    ap.add_argument("catalog")
    ap.add_argument("--covers", help="directory holding the covers the file refers to (default: <catalog dir>/covers)")
    a = ap.parse_args(argv)
    cfg = vc.load_config(a.config)["catalog"]
    path = Path(a.catalog)
    doc = json.loads(path.read_text())
    vc.validate("catalog", doc, mode="tolerant")
    res = import_catalog(CatalogStore(cfg["db"]), doc, a.covers or path.parent / "covers", cfg["covers"])
    print(f"added {res['added']}, already there {res['skipped']}, covers copied {res['covers']}, "
          f"disc-qualified {len(res['requalified'])}, refused {len(res['refused'])}")
    for r in res["refused"]:
        print(f"  refused: {r}")
    return 1 if res["refused"] else 0


if __name__ == "__main__":
    sys.exit(main())
