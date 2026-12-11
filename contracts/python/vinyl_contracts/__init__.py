"""vinyl_contracts - the shared, testable contracts between vinyl-core components.

Every component depends on this package (and nothing of each other's code):

    from vinyl_contracts import validate, is_valid, fold_now, EVENT_TYPES

* ``validate(kind, obj)``  raise ``ContractError`` unless ``obj`` matches schema ``kind``
  (``"event"``, ``"now"``, ``"catalog"``; one per file in ``contracts/schemas``).
* ``fold_now(events)``     reference reducer: the live state (``GET /now``) implied by an event
  sequence. web-api's real /now must agree with it - tested in tests/contract.
* ``examples(kind)``       the fixture documents, for consumer tests in each component.
"""
from __future__ import annotations

import json
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[2]          # .../contracts
SCHEMAS = ROOT / "schemas"
EXAMPLES = ROOT / "examples"
BASE = "https://vinyl-core.local/schemas/"


class ContractError(ValueError):
    """An object does not satisfy a contract. ``.errors`` lists every problem."""

    def __init__(self, kind, errors):
        self.kind, self.errors = kind, errors
        super().__init__(f"{kind}: " + "; ".join(errors))


_formats = FormatChecker()


@_formats.checks("date-time", raises=ValueError)
def _date_time(value):          # RFC 3339 with an explicit zone; no extra dependency
    if not isinstance(value, str):
        return True
    if "T" not in value or not (value.endswith("Z") or value[-6] in "+-"):
        raise ValueError("needs a date, 'T', a time and a zone")
    datetime.fromisoformat(value.replace("Z", "+00:00"))
    return True


@lru_cache(maxsize=None)
def _registry():
    reg = Registry()
    for p in SCHEMAS.glob("*.schema.json"):
        reg = reg.with_resource(BASE + p.name, Resource.from_contents(json.loads(p.read_text())))
    return reg


@lru_cache(maxsize=None)
def schema(kind):
    return json.loads((SCHEMAS / f"{kind}.schema.json").read_text())


@lru_cache(maxsize=None)
def _validator(kind):
    s = schema(kind)
    Draft202012Validator.check_schema(s)
    return Draft202012Validator(s, registry=_registry(), format_checker=_formats)


def kinds():
    return sorted(p.name.removesuffix(".schema.json") for p in SCHEMAS.glob("*.schema.json"))


def errors(kind, obj):
    return [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
            for e in sorted(_validator(kind).iter_errors(obj), key=lambda e: list(e.absolute_path))]


def is_valid(kind, obj):
    return not errors(kind, obj)


def validate(kind, obj):
    errs = errors(kind, obj)
    if errs:
        raise ContractError(kind, errs)
    return obj


EVENT_TYPES = tuple(schema("event")["properties"]["type"]["enum"])


def examples(kind, valid=True):
    """{name: document} for the valid (or invalid) fixtures of a schema kind."""
    d = EXAMPLES / kind / ("" if valid else "invalid")
    return {p.stem: json.loads(p.read_text()) for p in sorted(d.glob("*.json"))}


def fold_now(events, start=None):
    """Reference reducer: events (in seq order) -> the GET /now document."""
    now = dict(start or {"v": 1, "seq": 0, "playing": False})
    for ev in events:
        validate("event", ev)
        if ev["seq"] <= now["seq"]:
            raise ContractError("event", [f"seq {ev['seq']} not after {now['seq']}"])
        t, d = ev["type"], ev["data"]
        now["seq"] = ev["seq"]
        if t == "play.started":
            now.update(playing=True, play_id=d["play_id"], since=ev["ts"])
            now.pop("track", None)
        elif t == "track.started" and d["play_id"] == now.get("play_id"):
            now.pop("track", None)
        elif t == "track.identified" and d["play_id"] == now.get("play_id"):
            now["track"] = d["track"]
        elif t == "play.ended" and d["play_id"] == now.get("play_id"):
            now["playing"] = False
            for k in ("play_id", "track", "since"):
                now.pop(k, None)
        elif t == "listeners.changed":
            now["listeners"] = d["count"]
    return validate("now", now)
