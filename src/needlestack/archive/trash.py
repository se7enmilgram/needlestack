"""The archive's trash (decision 98): nothing the archive deletes is gone at once.

Deleting a take - by hand (deleteTake, a bulk delete on the console), or by the keeper (a rejected play, a spare past
its grace period, a piece spliced onto another take, an orphan chunk) - renames each of its files to
`.deleted.<name>` in the same folder, stamped with the time it was deleted. Nothing that lists takes sees them
(every listing matches `take-*`). The archive component empties the trash: on a timer (`[archive] trash_every_min`,
60) it deletes for good what has been there longer than `trash_days` (7), then the oldest files while the trash
holds more than `trash_max_gb` (200); its "Empty the trash" action deletes everything there now. To get a file back
before then, rename it without the `.deleted.` prefix (the keeper picks the take up on its next run)."""
from __future__ import annotations

import os
import time
from pathlib import Path

PREFIX = ".deleted."
GLOBS = ("incoming/" + PREFIX + "*", "masters/*/*/" + PREFIX + "*")


def trash(path, now=None):
    """Move one file to the trash (same folder, `.deleted.` prefix, mtime = when). -> its new path, None if missing."""
    path = Path(path)
    if not path.exists():
        return None
    dest = path.with_name(PREFIX + path.name)
    os.replace(path, dest)
    t = time.time() if now is None else now
    try:
        os.utime(dest, (t, t))
    except OSError:
        pass                                              # it still goes, a little later than it would
    return dest


def items(root):
    """[(deleted at, bytes, path)], oldest first."""
    out = []
    for g in GLOBS:
        for p in Path(root).glob(g):
            try:
                st = p.stat()
            except OSError:
                continue
            if p.is_file():
                out.append((st.st_mtime, st.st_size, p))
    return sorted(out, key=lambda x: (x[0], str(x[2])))


def usage(root):
    """-> (files, bytes, oldest deletion time or None)."""
    it = items(root)
    return len(it), sum(s for _, s, _ in it), (it[0][0] if it else None)


def _tidy(root, gone):
    """Side and record folders under masters/ that only held trash."""
    masters = Path(root) / "masters"
    for d in sorted({p.parent for p in gone}, key=lambda d: len(d.parts), reverse=True):
        for x in (d, d.parent):                           # masters/<record>/<side>, then masters/<record>
            if masters not in x.parents:
                continue
            try:
                x.rmdir()                                 # only when empty
            except OSError:
                pass


def purge(root, keep_days=7.0, max_bytes=200e9, now=None, everything=False):
    """Delete for good: everything (everything=True), or what is older than keep_days, then the oldest while the
    trash holds more than max_bytes (None = no limit). -> (files, bytes)."""
    now = time.time() if now is None else now
    it = items(root)
    total, gone, freed = sum(s for _, s, _ in it), [], 0
    for t, s, p in it:                                    # oldest first: once one stays, every newer one does too
        old = keep_days is not None and t <= now - keep_days * 86400
        if not (everything or old or (max_bytes is not None and total > max_bytes)):
            break
        try:
            p.unlink()
        except FileNotFoundError:
            pass
        gone.append(p)
        total -= s
        freed += s
    _tidy(root, gone)
    return len(gone), freed
