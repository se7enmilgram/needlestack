"""Small files that must survive a power cut whole: written beside, fsynced, renamed into place, the directory fsynced.
A crash leaves the old contents or the new, never an empty or half-written file (the high-water files)."""
from __future__ import annotations

import os
from pathlib import Path


def write_text(path, text):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    try:
        fd = os.open(path.parent, os.O_RDONLY)
    except OSError:                       # a platform that can't open a directory: the rename is as far as it goes
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)
