"""Setup for the console (console/setup.toml): the login passphrase."""
from __future__ import annotations

from needlestack.setup import SetupCheckFailed

MIN_PASSPHRASE = 12     # checked where a passphrase is set (setup), never at login: one set earlier keeps working


def passphrase(value, ctx=None):
    """A new login passphrase: 12 characters or more (a few words is plenty). The login's back-off allows five tries
    a minute from one address; the length is what keeps guessing hopeless."""
    if len(value.strip()) < MIN_PASSPHRASE:
        raise SetupCheckFailed(f"that's {len(value.strip())} characters: use {MIN_PASSPHRASE} or more "
                               "(a few words is plenty)")
