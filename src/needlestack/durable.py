"""Small files that must survive a power cut whole: written beside, fsynced, renamed into place, the directory fsynced.
A crash leaves the old contents or the new, never an empty or half-written file (the high-water files, resume state,
covers). Each write has its own temp name, so two threads writing the same file never share a half-written one."""
from __future__ import annotations

import itertools
import os
import threading
from pathlib import Path

_n = itertools.count()


def write_bytes(path, data, mode=None):
    """With `mode`, the file has it from the moment it exists (a secret is never readable by others, even briefly)."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{next(_n)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666 if mode is None else mode)   # else the umask's mode, as a plain write
    try:
        with os.fdopen(fd, "wb") as f:
            if mode is not None:
                os.fchmod(f.fileno(), mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        dfd = os.open(path.parent, os.O_RDONLY)
    except OSError:                       # a platform that can't open a directory: the rename is as far as it goes
        return
    try:
        os.fsync(dfd)
    except OSError:
        pass
    finally:
        os.close(dfd)


def write_text(path, text, mode=None):
    write_bytes(path, text.encode(), mode)
