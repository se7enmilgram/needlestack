"""Component setup manifests (decision 101, docs/setup.md).

Each component's package ships a ``setup.toml``: what `needlestack setup` asks about it, when, which checks prove an
answer, and how it runs. Types, defaults, choices and help text stay in config.schema.json. This module finds and
validates the manifests and holds what they share; the wizard is ``needlestack.setup.wizard``.
"""
from __future__ import annotations

import ast
import importlib
import tomllib
from pathlib import Path

import needlestack.contracts as vc

ROLES = ("single", "turntable", "server")
ROLE_HELP = {"single": "everything on this machine",
             "turntable": "the machine with the turntable's audio input (capture, fingerprints, identifier, recorder, panel)",
             "server": "the rest (web API, catalog, page, archive, outputs); the turntable machine is set up separately"}
# The order the wizard walks components in: what others need first. A component not listed comes last, by name.
ORDER = ("site", "web-api", "catalog", "prints", "capture", "stream", "identifier", "recorder", "archive", "sessions", "public", "publisher",
         "hls", "relay", "outputs", "ha", "mqtt", "intake", "panel", "console")
SECRET_KINDS = ("secret", "secret-list")


class SetupCheckFailed(Exception):
    """A check refused an answer: the reason is shown and the old value kept."""


class Answer:
    """A check's result that replaces the answer (e.g. a sound card -> the shared device made for it), with a note."""

    def __init__(self, value, note=None):
        self.value, self.note = value, note


def _root():
    import needlestack
    return Path(needlestack.__file__).resolve().parent


def manifest_files(root=None):
    return sorted((root or _root()).glob("*/setup.toml"))


def manifests(root=None):
    """Every component manifest, validated, in ORDER. Each gets `package` (where its setup.toml is)."""
    out = []
    for p in manifest_files(root):
        doc = tomllib.loads(p.read_text())
        vc.validate("setup", doc)
        for c in doc["component"]:
            out.append(dict(c, package=p.parent.name))
    names = [c["name"] for c in out]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise ValueError(f"components described twice: {dupes}")
    rank = {n: i for i, n in enumerate(ORDER)}
    return sorted(out, key=lambda c: (rank.get(c["name"], len(ORDER)), c["name"]))


def resolve(ref):
    """'needlestack.x.y:fn' -> the function."""
    mod, _, fn = ref.partition(":")
    return getattr(importlib.import_module(mod), fn)


# ---------- the config schema ----------

def key_schema(key):
    """The config schema of section.name[.more] (KeyError when there is none)."""
    node = vc.schema("config")
    for part in key.split("."):
        node = node["properties"][part]
    return node


def get(cfg, key, missing=None):
    node = cfg
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return missing
        node = node[part]
    return node


def enum_of(sch):
    """Allowed values from a schema node: its enum, or its items' enum (arrays)."""
    if "enum" in sch:
        return list(sch["enum"])
    items = sch.get("items") or {}
    return list(items.get("enum", []))


# ---------- `when`: a small, safe expression over config keys ----------

_ALLOWED = (ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.Compare, ast.Eq, ast.NotEq,
            ast.In, ast.NotIn, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Constant, ast.Name, ast.Attribute, ast.Load,
            ast.List, ast.Tuple)


def parse_when(expr):
    tree = ast.parse(expr, mode="eval")
    for n in ast.walk(tree):
        if not isinstance(n, _ALLOWED):
            raise ValueError(f"when: {type(n).__name__} isn't allowed in {expr!r}")
    return tree


def _dotted(n):
    if isinstance(n, ast.Name):
        return n.id
    if isinstance(n, ast.Attribute):
        return f"{_dotted(n.value)}.{n.attr}"
    raise ValueError("not a key")


def when(expr, lookup):
    """Evaluate `expr`; names are config keys read with lookup(key)."""
    ops = {ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b, ast.In: lambda a, b: a in (b or ()),
           ast.NotIn: lambda a, b: a not in (b or ()), ast.Lt: lambda a, b: a < b, ast.LtE: lambda a, b: a <= b,
           ast.Gt: lambda a, b: a > b, ast.GtE: lambda a, b: a >= b}

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, (ast.Name, ast.Attribute)):
            return lookup(_dotted(n))
        if isinstance(n, (ast.List, ast.Tuple)):
            return [ev(x) for x in n.elts]
        if isinstance(n, ast.UnaryOp):
            return not ev(n.operand)
        if isinstance(n, ast.BoolOp):
            vals = (ev(x) for x in n.values)
            return all(vals) if isinstance(n.op, ast.And) else any(vals)
        if isinstance(n, ast.Compare):
            left = ev(n.left)
            for op, right in zip(n.ops, n.comparators):
                r = ev(right)
                if not ops[type(op)](left, r):
                    return False
                left = r
            return True
        raise ValueError(type(n).__name__)
    return bool(ev(parse_when(expr)))


def when_keys(expr):
    """The config keys `expr` reads."""
    keys = {_dotted(n) for n in ast.walk(parse_when(expr)) if isinstance(n, (ast.Name, ast.Attribute))}
    return sorted(k for k in keys if not any(o.startswith(k + ".") for o in keys))
