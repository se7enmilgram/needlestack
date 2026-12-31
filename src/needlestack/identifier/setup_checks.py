"""Setup for the identifier (identifier/setup.toml)."""
from __future__ import annotations

from pathlib import Path

from needlestack.setup import SetupCheckFailed


def olaf_dir(value, ctx):
    """Olaf is built outside Needlestack (AGPL-3.0): the directory must hold its library and the cffi module."""
    if not value:
        return "no Olaf yet: the identifier can't make prints until it's set (docs/identifier.md)"
    d = Path(value).expanduser()
    if not d.is_dir():
        raise SetupCheckFailed(f"there's no directory {value}")
    if not (list(d.glob("libolaf*")) or list(d.glob("olaf_cffi*"))):
        raise SetupCheckFailed(f"{value} has neither libolaf nor olaf_cffi: build Olaf there first (docs/identifier.md)")
    commit = d / "COMMIT"
    return f"Olaf {commit.read_text().strip()[:12]}" if commit.is_file() else "Olaf found (no COMMIT file names its version)"
