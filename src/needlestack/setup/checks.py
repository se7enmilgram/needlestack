"""Checks several components share (each component keeps its own in <package>/setup_checks.py)."""
from __future__ import annotations

import urllib.parse
import urllib.request
import zoneinfo
from pathlib import Path

from needlestack.setup import SetupCheckFailed


def timezone(value, ctx):
    try:
        zoneinfo.ZoneInfo(value)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        raise SetupCheckFailed(f"{value} isn't an IANA time zone (e.g. Europe/London, America/Chicago)")


def local_timezone(ctx):
    """This machine's zone: /etc/timezone, else the /etc/localtime link."""
    try:
        name = Path("/etc/timezone").read_text().strip()
        if name:
            return name
    except OSError:
        pass
    p = Path("/etc/localtime")
    if p.is_symlink():
        parts = str(p.resolve()).split("zoneinfo/", 1)
        if len(parts) == 2:
            return parts[1]
    return None


def http_url(value, ctx=None):
    u = urllib.parse.urlsplit(value)
    if u.scheme not in ("http", "https") or not u.hostname or any(c.isspace() for c in value):
        raise SetupCheckFailed("that isn't an http(s) URL")


def webhook_url(value, ctx=None):
    """A webhook is checked for shape only: nothing is sent to it."""
    http_url(value)
    return "nothing was sent to it"


def directory(value, ctx=None):
    if value and not Path(value).expanduser().is_dir():
        raise SetupCheckFailed(f"there's no directory {value}")


def health(url, timeout=5):
    """True when a component answers its status."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False
