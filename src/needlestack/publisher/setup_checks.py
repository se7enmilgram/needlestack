"""Setup for the publisher (publisher/setup.toml): its targets and where to purge."""
from __future__ import annotations

import subprocess
from pathlib import Path

from needlestack.setup import SetupCheckFailed


def _git(path, *args):
    r = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, timeout=15)
    return r.returncode, r.stdout.strip()


def target(t, ctx):
    """A dir target needs a directory it can make; a git target a work tree with the remotes it names. Nothing is
    pushed or fetched."""
    path = Path(t["path"]).expanduser()
    if t["kind"] == "dir":
        if path.is_dir():
            return f"{path} exists"
        if not path.parent.is_dir():
            raise SetupCheckFailed(f"neither {path} nor {path.parent} exists")
        return f"{path} will be made on the first publish"
    try:
        code, out = _git(path, "rev-parse", "--is-inside-work-tree")
    except (OSError, subprocess.TimeoutExpired) as e:
        raise SetupCheckFailed(f"can't run git ({e})")
    if code or out != "true":
        raise SetupCheckFailed(f"{path} isn't a git work tree (clone the site's repo there first)")
    for remote in [t.get("remote", "origin"), *t.get("mirrors", [])]:
        if _git(path, "remote", "get-url", remote)[0]:
            raise SetupCheckFailed(f"{path} has no remote {remote}")
    return f"commits to {t.get('branch', 'main')} and pushes to {t.get('remote', 'origin')} (never forced)"


def suggest_targets(ctx):
    """With public's site_dir set, publishing into it is the served model."""
    site = ctx.get("public.site_dir")
    return [{"kind": "dir", "path": site}] if site else []


def suggest_purge(ctx):
    return "http://127.0.0.1:8095" if "public" in ctx.here else None
