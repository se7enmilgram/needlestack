"""Where a publish goes. A target holds files under ``path``/``subdir``:

- ``DirTarget`` writes them (each file atomically: a reader never sees half of one). Nothing more to do.
- ``GitTarget`` writes them into a work tree, then commits what changed and pushes ``branch`` to ``remote`` (never
  forced), then to each of ``mirrors`` (best effort: a mirror never fails a publish). A push that failed is retried on
  the next publish even if nothing new changed (the work tree is ahead). The work tree's remotes, identity and keys
  are the install's business; nothing secret is in config.

``finish(message)`` -> a short text of what happened; it raises when the publish didn't reach the target."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path


def _safe(rel):
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts or not p.parts:
        raise ValueError(f"not a bundle path: {rel}")
    return p


class DirTarget:
    kind = "dir"

    def __init__(self, path, subdir=""):
        self.path = Path(path)
        self.root = self.path / subdir if subdir else self.path
        self.name = f"dir {self.root}"
        self.changed = []

    def read(self, rel):
        try:
            return (self.root / _safe(rel)).read_bytes()
        except OSError:
            return None

    def has(self, rel):
        return (self.root / _safe(rel)).is_file()

    def mtime(self, rel):
        try:
            return (self.root / _safe(rel)).stat().st_mtime
        except OSError:
            return None

    def write(self, rel, data):
        """-> True if the file changed."""
        f = self.root / _safe(rel)
        if self.read(rel) == data:
            return False
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f".{f.name}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, f)
        self.changed.append(str(rel))
        return True

    def finish(self, message):
        n, self.changed = len(self.changed), []
        return f"{n} file(s) written" if n else "no changes"


class GitTarget(DirTarget):
    kind = "git"

    def __init__(self, path, subdir="", remote="origin", branch="main", mirrors=(), run=subprocess.run, timeout=120):
        super().__init__(path, subdir)
        self.remote, self.branch, self.mirrors, self._run, self.timeout = remote, branch, list(mirrors), run, timeout
        self.subdir = subdir or "."
        self.name = f"git {self.remote}/{self.branch}" + (f" ({subdir})" if subdir else "")
        self.mirror_error = None

    def git(self, *args, timeout=None):
        r = self._run(["git", "-C", str(self.path), *args], capture_output=True, text=True,
                      timeout=timeout or self.timeout)
        if r.returncode != 0:
            raise RuntimeError(f"git {args[0]}: {(r.stderr or r.stdout).strip()[:300]}")
        return r.stdout

    def _ahead(self):
        out = self.git("rev-list", "--count", f"{self.remote}/{self.branch}..HEAD")
        return int(out.strip() or 0)

    def finish(self, message):
        self.changed = []
        self.git("add", "--", self.subdir)
        committed = False
        if self.git("status", "--porcelain", "--", self.subdir).strip():
            self.git("commit", "-q", "-m", message)
            committed = True
        if not committed and not self._ahead():
            return "no changes"
        self.git("push", "-q", self.remote, f"HEAD:{self.branch}")
        self.mirror_error = None
        for m in self.mirrors:
            try:
                self.git("push", "-q", m, f"HEAD:{self.branch}", timeout=60)
            except Exception as e:  # noqa: BLE001 - a mirror never fails a publish
                self.mirror_error = f"{m}: {e}"[:300]
        return ("committed and pushed" if committed else "pushed what was waiting") + \
            (f" (mirror failed: {self.mirror_error})" if self.mirror_error else "")


def make(t):
    """A [[publisher.targets]] entry -> a target."""
    if t["kind"] == "dir":
        return DirTarget(t["path"], t.get("subdir", ""))
    if t["kind"] == "git":
        return GitTarget(t["path"], t.get("subdir", ""), t.get("remote", "origin"), t.get("branch", "main"),
                         t.get("mirrors", []))
    raise ValueError(f"unknown target kind {t['kind']}")
