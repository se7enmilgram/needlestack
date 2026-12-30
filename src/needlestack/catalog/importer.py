"""Import a catalog.json (the contract shape) into a catalog database: moving an existing catalog to Needlestack,
or restoring one. Run it with the catalog service stopped (it writes the database directly):

    python -m needlestack.catalog.importer [--config needlestack.toml] catalog.json [--covers DIR]

- Track lists whose discs were numbered separately are disc-qualified (1-1 .. 2-9).
- Covers given as site-relative paths are copied from --covers (default: next to catalog.json) into [catalog] covers.
- Records already in the database are skipped; anything the contract refuses is listed, and nothing of it is written.
- Play statistics in the file (plays, last_played, heard) are not imported: they come from the event feed. The old
  catalog's statistics can be kept with --plays (its plays.json) --as-of: plays before that time count from it."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import needlestack.contracts as vc

from .positions import requalify
from .resolve import cover_file
from .store import CatalogStore


# what a catalog.json says about a record that the store can take as an edit (a key the file leaves out = it says
# nothing about it: when migrating from an older catalog, other import steps may fill it, e.g. genres)
FROM_FILE = ("kind", "rpm", "artist", "title", "year", "cover", "shelf", "shelf_pos", "genre", "genres", "styles",
             "musicbrainz")


def _tracks_key(tracks):
    return [(t.get("n"), t.get("title"), t.get("len")) for t in tracks or []]


def import_catalog(store, doc, covers_from=None, covers_to=None, update=False):
    """-> {"added", "skipped", "refused": [str], "requalified": [id], "covers": n} (+ "updated": [id] with `update`).

    update=False: records already in the store are left alone (a first import). update=True: the file is the record
    of truth (moving from another catalog): a record already in the store takes the file's details, tracks and
    cover, and is confirmed - so edits made by hand in the old catalog win over what this one worked out itself."""
    out = {"added": 0, "skipped": 0, "refused": [], "requalified": [], "covers": 0, **({"updated": []} if update else {})}
    for a in doc.get("albums", []):
        if store.exists(a["id"]) and not update:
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
            if store.exists(a["id"]):
                if _update(store, album):
                    out["updated"].append(a["id"])
                else:
                    out["skipped"] += 1
                continue
            store.add_album(album)
            out["added"] += 1
        except vc.ContractError as e:
            out["refused"].append(f"{a['id']} ({a.get('artist')} - {a.get('title')}): {e.errors[0]}")
    return out


def _update(store, album):
    """Bring a stored record in line with the file's. -> True if anything changed."""
    r = store.get(album["id"])
    fields = {k: album[k] for k in FROM_FILE if k in album and album[k] != r.get(k)}
    tracks = album["tracks"] if _tracks_key(album.get("tracks")) != _tracks_key(r.get("tracks")) else None
    if fields or tracks is not None:
        store.update(album["id"], tracks=tracks, **fields)
    if r["status"] != "confirmed":
        store.set_status(album["id"], "confirmed")
    return bool(fields) or tracks is not None or r["status"] != "confirmed"


def import_play_history(store, plays_doc, as_of):
    """The old catalog's play statistics (a plays.json document) up to as_of (date-time): kept beside the events and
    merged into plays.json; plays that started before as_of count from it, not from the events. Replaces any history
    imported before. -> number of records with history."""
    vc.validate("plays", plays_doc, mode="tolerant")
    datetime.fromisoformat(as_of.replace("Z", "+00:00"))       # a date-time, or this raises
    store.kv_set("play_history", json.dumps({"as_of": as_of, "plays": plays_doc}))
    return len(plays_doc.get("records", {}))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Import a catalog.json into the catalog database")
    ap.add_argument("--config")
    ap.add_argument("catalog")
    ap.add_argument("--covers", help="directory holding the covers the file refers to (default: <catalog dir>/covers)")
    ap.add_argument("--update", action="store_true",
                    help="the file wins: records already in the database take its details, tracks and cover")
    ap.add_argument("--plays", help="the old catalog's plays.json: its play statistics are kept (see --as-of)")
    ap.add_argument("--as-of", help="with --plays: the time the old catalog stopped counting (default: now)")
    a = ap.parse_args(argv)
    cfg = vc.load_config(a.config)["catalog"]
    path = Path(a.catalog)
    doc = json.loads(path.read_text())
    vc.validate("catalog", doc, mode="tolerant")
    res = import_catalog(CatalogStore(cfg["db"]), doc, a.covers or path.parent / "covers", cfg["covers"], update=a.update)
    print(f"added {res['added']}, already there {res['skipped']}, "
          + (f"updated {len(res['updated'])}, " if a.update else "") + f"covers copied {res['covers']}, "
          f"disc-qualified {len(res['requalified'])}, refused {len(res['refused'])}")
    for r in res["refused"]:
        print(f"  refused: {r}")
    if a.plays:
        as_of = a.as_of or datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        n = import_play_history(CatalogStore(cfg["db"]), json.loads(Path(a.plays).read_text()), as_of)
        print(f"play history: {n} records as of {as_of}")
    return 1 if res["refused"] else 0


if __name__ == "__main__":
    sys.exit(main())
