"""Ship finished takes from the recorder's spool (e.g. a RAM disk) to the archive's incoming directory (e.g. NFS).

Run beside the recorder when the spool is local and `incoming` is a mounted share: no SSH, no rsync, no second
copy on the capture host's card. Each pass:

- finished FLACs (a take, or a chunk of one: `take-N.cNNN.flac`) are copied to a hidden temp name in `incoming`,
  fsynced, renamed into place, then removed from the spool. A `.part` is still being written and is never touched;
- a manifest (`take-N.json`) goes only once none of its take's audio is left in the spool, so a manifest in
  `incoming` always means the whole take is there (the keeper's rule);
- the take index (`archive-index.json`) is copied whenever it changed, and left in the spool for the identifier.

If `incoming` is unreachable, the pass fails and the next one retries; the recorder never waits on it.

`incoming` must really be the archive's, not the empty folder an unmounted share leaves behind (takes written there
would go to the capture host's card and be removed from the spool): it is trusted when it is a mount point itself,
sits in an archive root (a `masters/` beside it), or holds a `.needlestack-incoming` marker (a plain local folder:
`touch <incoming>/.needlestack-incoming`). Otherwise the pass fails as if unreachable. `--check` says which.

    python -m needlestack.archive.mover --spool /run/vinyl-spool --dest "/mnt/archive/incoming" [--every 15]"""
from __future__ import annotations

import argparse
import os
import shutil
import time
from pathlib import Path

INDEX = "archive-index.json"
MARKER = ".needlestack-incoming"


def unready(dest):
    """Why `dest` can't be trusted as the archive's incoming folder (None: it can). See the module doc."""
    dest = Path(dest)
    if not dest.is_dir():
        return f"{dest} isn't there (share not mounted?)"
    if os.path.ismount(dest) or (dest.parent / "masters").is_dir() or (dest / MARKER).exists():
        return None
    return (f"{dest} is neither a mount point, nor an archive's incoming/ (no masters/ beside it), nor marked "
            f"{MARKER}: is the share mounted? (a plain local folder: touch {dest / MARKER})")


def _copy(src, dest_dir):
    tmp = dest_dir / f".{src.name}.moving"
    with open(src, "rb") as a, open(tmp, "wb") as b:
        shutil.copyfileobj(a, b, 1 << 20)
        b.flush()
        os.fsync(b.fileno())
    os.replace(tmp, dest_dir / src.name)


def step(spool, dest, log=print):
    """One pass. -> {"audio": n, "manifests": n, "index": bool}."""
    spool, dest = Path(spool), Path(dest)
    why = unready(dest)
    if why:
        raise OSError(why)
    out = {"audio": 0, "manifests": 0, "index": False}
    for f in sorted(spool.glob("take-*.flac")):
        _copy(f, dest)
        f.unlink()
        out["audio"] += 1
    for m in sorted(spool.glob("take-*.json")):
        take = m.stem.removeprefix("take-")
        if any(spool.glob(f"take-{take}.flac*")) or any(spool.glob(f"take-{take}.c[0-9][0-9][0-9].flac*")):
            continue                                       # its audio isn't all across yet
        _copy(m, dest)
        m.unlink()
        out["manifests"] += 1
    idx = spool / INDEX
    if idx.exists():
        d = dest / INDEX
        if not d.exists() or d.read_bytes() != idx.read_bytes():
            _copy(idx, dest)
            out["index"] = True
    return out


def fill(spool):
    st = os.statvfs(spool)
    return 1 - st.f_bavail / st.f_blocks if st.f_blocks else 0.0


def run(spool, dest, every=15.0, log=None, sleep=time.sleep, passes=None):
    log = log or (lambda *a: print(*a, flush=True))
    down, warned, n = False, False, 0
    while passes is None or n < passes:
        n += 1
        try:
            r = step(spool, dest, log)
            if down:
                log(f"mover: {dest} reachable again")
            down = False
            if r["audio"] or r["manifests"]:
                log(f"mover: shipped {r['audio']} audio file(s), {r['manifests']} manifest(s)")
        except OSError as e:
            if not down:
                log(f"mover: can't ship to {dest} ({e}); takes wait in {spool}")
            down = True
        f = fill(spool)
        if f > 0.5 and not warned:
            log(f"mover: spool {f:.0%} full; takes are piling up")
        warned = f > 0.5
        sleep(every)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m needlestack.archive.mover", description=__doc__.splitlines()[0])
    ap.add_argument("--spool", help="the recorder's --spool (required unless --check)")
    ap.add_argument("--dest", required=True, help="the archive's incoming directory (a mounted share)")
    ap.add_argument("--every", type=float, default=15)
    ap.add_argument("--check", action="store_true", help="say whether --dest is trusted as incoming, then stop")
    a = ap.parse_args(argv)
    if a.check:
        why = unready(a.dest)
        print(why or f"{a.dest}: ok, the mover ships there")
        raise SystemExit(1 if why else 0)
    if not a.spool:
        ap.error("--spool is required")
    run(a.spool, a.dest, a.every)


if __name__ == "__main__":
    main()
