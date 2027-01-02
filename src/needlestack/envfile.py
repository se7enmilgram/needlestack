"""KEY=value files (secrets.env, public.env): written so systemd's EnvironmentFile= reads every value back exactly,
and read here by the same rules (systemd.exec(5), "EnvironmentFile="), so the CLI never hands the file to a shell.

How a value is written:
- only letters, digits and _ @ % + = : , . / - : bare (`NAME=value`): every reader agrees on those;
- anything else without a single quote: single-quoted (`NAME='it is $x #1'`), verbatim for systemd, a POSIX shell
  and Docker Compose's env_file alike;
- with a single quote: double-quoted, with \\ before each of \\ " ` $ (`NAME="it's \\$5"`). systemd and a POSIX shell
  read that back exactly. Compose's env_file doesn't quite (it expands ${...} in double quotes and knows other
  escapes), so under Compose avoid single quotes in secrets, or check with `docker compose config`.

A value can't hold a newline, a carriage return or NUL: write() refuses it (no reader agrees on those)."""
from __future__ import annotations

import os
import re
from pathlib import Path

BARE = re.compile(r"[A-Za-z0-9_@%+=:,./-]+")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
BAD = ("\n", "\r", "\0")


def bad_value(v):
    """Why `v` can't be kept in an env file, or None."""
    if any(c in v for c in BAD):
        return "it has a line break (or NUL) in it"
    return None


def quote(v):
    why = bad_value(v)
    if why:
        raise ValueError(why)
    if BARE.fullmatch(v):
        return v
    if "'" not in v:
        return f"'{v}'"
    return '"' + re.sub(r'([\\"`$])', r"\\\1", v) + '"'


def dumps(d):
    """{NAME: value} -> the file's text (empty values are left out)."""
    out = []
    for k, v in d.items():
        if not NAME.fullmatch(k):
            raise ValueError(f"{k!r} isn't an environment variable name")
        if v != "":
            out.append(f"{k}={quote(v)}\n")
    return "".join(out)


def loads(text):
    """The file's text -> {NAME: value}, by systemd's EnvironmentFile= rules: # and ; start a comment line; an
    unquoted value keeps interior whitespace, drops leading and trailing whitespace, and a backslash keeps the next
    character (a backslash-newline continues the line); '...' is verbatim; in "..." a backslash keeps \\ " ` $ and a
    newline is a continuation, before anything else it stays as written."""
    out = {}
    key, val = "", []
    state = "pre_key"
    trail = None                                  # unquoted trailing whitespace starts here (it is dropped)

    def emit():
        k = key.strip()
        v = "".join(val if trail is None else val[:trail])
        if k:
            out[k] = v

    for c in text:
        if state == "pre_key":
            if c in "#;":
                state = "comment"
            elif c not in " \t\r\n":
                state, key = "key", c
        elif state == "key":
            if c == "\n":
                state, key = "pre_key", ""
            elif c == "=":
                state, val, trail = "pre_value", [], None
            else:
                key += c
        elif state == "pre_value":
            if c == "\n":
                emit()
                state, key = "pre_key", ""
            elif c == "'":
                state, trail = "single", None
            elif c == '"':
                state, trail = "double", None
            elif c == "\\":
                state, trail = "value_escape", None
            elif c not in " \t\r":
                state, trail = "value", None
                val.append(c)
        elif state == "value":
            if c == "\n":
                emit()
                state, key = "pre_key", ""
            elif c == "\\":
                state, trail = "value_escape", None
            else:
                if c in " \t\r":
                    if trail is None:
                        trail = len(val)
                else:
                    trail = None
                val.append(c)
        elif state == "value_escape":
            state = "value"
            if c != "\n":
                val.append(c)
        elif state == "single":
            if c == "'":
                state = "pre_value"
            else:
                val.append(c)
        elif state == "double":
            if c == '"':
                state = "pre_value"
            elif c == "\\":
                state = "double_escape"
            else:
                val.append(c)
        elif state == "double_escape":
            state = "double"
            if c in '"\\`$':
                val.append(c)
            elif c != "\n":
                val += ["\\", c]
        elif state == "comment":
            if c == "\n":
                state = "pre_key"
    if state in ("pre_value", "value", "value_escape", "single", "double", "double_escape"):
        emit()
    return out


def load(path):
    p = Path(path)
    return loads(p.read_text()) if p.is_file() else {}


def load_into(environ, path):
    """Put the file's variables in `environ`; one already set there (given on the command line) wins."""
    if not path:
        return
    for k, v in load(path).items():
        environ.setdefault(k, v)


def write(path, d, mode=0o600):
    """Write {NAME: value} to `path` (mode 600 by default) durably: beside, fsynced, renamed into place."""
    from needlestack import durable
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    durable.write_text(path, dumps(d), mode=mode)
    os.chmod(path, mode)
