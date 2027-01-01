"""Which console parts exist and which are loaded (decision 111). A part is the console UI of one component, kept in
that component's package; the console loads only the parts of components this install has (component.configured).
docs/console.md describes what a part module may define."""
from __future__ import annotations

import importlib

# component name -> its console part, in nav order. A component with no console UI of its own (identifier, relay,
# hls, public, ...) has no part: it shows only as its card on the Components page.
KNOWN = {
    "web-api": "needlestack.webapi.console",
    "catalog": "needlestack.catalog.console",
    "intake": "needlestack.intake.console",
    "sessions": "needlestack.archive.sessions_console",
    "archive": "needlestack.archive.console",
    "prints": "needlestack.prints.console",
}


def load(names):
    """{component name: its part module} for the configured names that have a part, in nav order."""
    return {n: importlib.import_module(m) for n, m in KNOWN.items() if n in names}


def every():
    """Every part, configured or not (for checks over all of them)."""
    return load(KNOWN)


def routes(attr):
    """One table (ACTIONS, GET, POST, DOWNLOADS, VIEWS, ...) over every part: pattern -> entry."""
    return {pat: v for p in every().values() for pat, v in getattr(p, attr, {}).items()}
