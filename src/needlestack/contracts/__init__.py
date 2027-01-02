"""needlestack.contracts - the shared, testable contracts between needlestack components.

Components depend on this package and on nothing of each other's code.

Validation has two modes (docs/testing.md#modes):

* ``strict``   - for what a component SENDS or SERVES: closed objects, closed enums.
* ``tolerant`` - for what a component RECEIVES: unknown fields are ignored, enums marked
  ``x-open-enum`` accept new values, and an event of an unknown type passes the envelope check
  with its data unchecked. This is what lets a minor version add fields/types without breaking
  older consumers.
"""
from __future__ import annotations

import copy
import json
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

# The repository's top-level contracts/ (schemas, examples, OpenAPI) ships inside the package: `data` is a symlink to
# it in a clone, and the build copies the files through it, so a wheel and a clone read the same paths.
CONTRACTS = Path(__file__).resolve().parent / "data"
SCHEMAS = CONTRACTS / "schemas"
EXAMPLES = CONTRACTS / "examples"
OPENAPI = CONTRACTS / "api" / "openapi.json"
BASE = "https://se7enmilgram.github.io/needlestack/schemas/"
MODES = ("strict", "tolerant")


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


def _relax(node):
    """Strict schema -> tolerant schema (see module docstring)."""
    if isinstance(node, list):
        return [_relax(n) for n in node]
    if not isinstance(node, dict):
        return node
    out = {}
    for k, v in node.items():
        if k == "additionalProperties" and v is False:
            continue
        if k == "propertyNames" and isinstance(v, dict) and "enum" in v:   # a closed set of names: the same
            continue
        out[k] = _relax(v)
    if out.pop("x-open-enum", False) and "enum" in out:
        types = sorted({type(e).__name__ for e in out.pop("enum")})
        out["type"] = {"str": "string", "int": "integer"}.get(types[0], "string") if len(types) == 1 else ["string", "integer"]
    return out


def _load(name):
    return json.loads((SCHEMAS / f"{name}.schema.json").read_text())


@lru_cache(maxsize=None)
def schema(kind, mode="strict"):
    s = _load(kind)
    return _relax(s) if mode == "tolerant" else s


@lru_cache(maxsize=None)
def _registry(mode):
    reg = Registry()
    for p in SCHEMAS.glob("*.schema.json"):
        kind = p.name.removesuffix(".schema.json")
        reg = reg.with_resource(BASE + p.name, Resource.from_contents(schema(kind, mode)))
    return reg


@lru_cache(maxsize=None)
def _validator(ref, mode):
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    s = {"$ref": ref}
    return Draft202012Validator(s, registry=_registry(mode), format_checker=_formats)


def _ref(kind):
    """'event' -> its schema URI; 'api#/$defs/x' or 'event#/$defs/track' -> a sub-schema URI."""
    name, _, frag = kind.partition("#")
    return BASE + f"{name}.schema.json" + (f"#{frag}" if frag else "")


def kinds():
    """Top-level document kinds (schemas that describe a whole document)."""
    return sorted(p.name.removesuffix(".schema.json") for p in SCHEMAS.glob("*.schema.json")
                  if "type" in _load(p.name.removesuffix(".schema.json")))


def all_schema_files():
    return sorted(p.name.removesuffix(".schema.json") for p in SCHEMAS.glob("*.schema.json"))


def errors(kind, obj, mode="strict"):
    v = _validator(_ref(kind), mode)
    return [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
            for e in sorted(v.iter_errors(obj), key=lambda e: [str(p) for p in e.absolute_path])]


def is_valid(kind, obj, mode="strict"):
    return not errors(kind, obj, mode)


def validate(kind, obj, mode="strict"):
    errs = errors(kind, obj, mode)
    if errs:
        raise ContractError(kind, errs)
    return obj


EVENT_TYPES = tuple(schema("event")["properties"]["type"]["enum"])


def receive_event(ev):
    """Consumer entry point: tolerant validation. Returns the event, or None if its type is
    unknown to this version (the consumer must skip it, not fail)."""
    validate("event", ev, "tolerant")
    return ev if ev["type"] in EVENT_TYPES else None


def examples(kind, valid=True):
    """{name: document} for the valid (or invalid) fixtures of a schema kind or API operation dir."""
    d = EXAMPLES / kind / ("" if valid else "invalid")
    return {p.stem: json.loads(p.read_text()) for p in sorted(d.glob("*.json"))}


# ---------- config ----------

def _defaults(s):
    if s.get("type") == "object" and "properties" in s:
        return {k: _defaults(v) for k, v in s["properties"].items() if "default" in v}
    return copy.deepcopy(s.get("default"))


def _merge(base, over):
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def load_config(obj_or_path=None):
    """needlestack.toml (path, or an already-parsed dict, or None) -> full config with every default filled, plus
    ``_given``: the config as written (no defaults), for what the operator chose explicitly (which components this
    install has: component.configured)."""
    if obj_or_path is None:
        raw = {}
    elif isinstance(obj_or_path, dict):
        raw = obj_or_path
    else:
        import tomllib
        raw = tomllib.loads(Path(obj_or_path).read_text())
    validate("config", raw)
    cfg = _merge(_defaults(schema("config")), raw)
    validate("config", cfg)
    bad = set(cfg["exposure"]["public_operations"]) - {o["id"] for o in operations() if o["access"] == "public"}
    if bad:
        raise ContractError("config", [f"exposure.public_operations: not public operations: {sorted(bad)}"])
    cfg["_given"] = raw
    from needlestack import httpio                     # the DNS rebinding guard: names this install uses
    named = list(cfg["urls"].values()) + list((cfg.get("console") or {}).get("components", {}).values())
    httpio.set_allowed_hosts(cfg["http"]["allowed_hosts"] + [_hostname(u) for u in named])
    return cfg


def _hostname(url):
    from urllib.parse import urlsplit
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


# ---------- API ----------

def _schema_kind(ref):
    """'../schemas/api.schema.json#/$defs/x' -> 'api#/$defs/x'."""
    path, _, frag = ref.partition("#")
    kind = Path(path).name.removesuffix(".schema.json")
    return kind + (f"#{frag}" if frag else "")


@lru_cache(maxsize=None)
def openapi():
    return json.loads(OPENAPI.read_text())


def operations():
    """Flat list of API operations with the schema kinds of their JSON bodies."""
    out = []
    for path, item in openapi()["paths"].items():
        for method, o in item.items():
            req = o.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema", {}).get("$ref")
            ok = [(c, r) for c, r in o["responses"].items() if c.startswith("2")]
            resp = None
            for _, r in ok:
                resp = r.get("content", {}).get("application/json", {}).get("schema", {}).get("$ref") or resp
            out.append({"id": o["operationId"], "method": method.upper(), "path": path,
                        "component": o["x-component"], "access": o["x-access"],
                        "request": _schema_kind(req) if req else None,
                        "response": _schema_kind(resp) if resp else None,
                        "status": [c for c, _ in ok], "errors": sorted(c for c in o["responses"] if c[0] in "45"),
                        "security": o.get("security")})
    return out


# ---------- reference reducer ----------

def empty_now():
    return {"v": 1, "seq": 0, "live": False, "playing": None, "listeners": 0, "where": [], "party": False,
            "party_id": None, "party_manual": False, "requests_mode": "auto", "party_ends": None, "requests": []}


def _sort_requests(reqs):
    return sorted(reqs, key=lambda r: (-r["votes"], r["at"]))


def _at(raw):
    return datetime.fromisoformat(raw["ts"].replace("Z", "+00:00")).timestamp()


def fold_now(events, start=None):
    """Reference reducer: events (in seq order) -> the GET /now document.

    Besides what's playing, it keeps where the play is (play_at, track: index/at/method) and when the last play went
    quiet (silent_since), so a screen can start from GET /now and follow the feed from its seq with nothing replayed.

    Consumer semantics: events are received tolerantly; unknown types are skipped (but still
    advance seq)."""
    now = copy.deepcopy(start) if start else empty_now()
    reqs = {r["id"]: dict(r) for r in now["requests"]}
    for raw in events:
        validate("event", raw, "tolerant")
        if raw["seq"] <= now["seq"]:
            raise ContractError("event", [f"seq {raw['seq']} not after {now['seq']}"])
        now["seq"] = raw["seq"]
        ev = receive_event(raw)
        if ev is None:
            continue
        t, d, at = ev["type"], ev["data"], _at(raw)
        if t == "stream.changed":
            now["live"] = d["live"]
            if not d["live"]:
                now["playing"] = None
                for k in ("play_id", "play_at", "track", "silent_since"):
                    now.pop(k, None)
        elif t == "play.started":
            now["play_id"], now["playing"], now["play_at"] = d["play_id"], None, at
            now["track"] = {"index": 0, "at": at}
            now.pop("silent_since", None)
        elif t == "track.started" and d["play_id"] == now.get("play_id"):
            now["playing"], now["track"] = None, {"index": d["index"], "at": at}
            now.pop("silent_since", None)
        elif t == "track.identified" and d["play_id"] == now.get("play_id"):
            if now["live"]:
                now["playing"] = {k: v for k, v in d["track"].items()}
            if (now.get("track") or {}).get("index") != d["index"]:
                now["track"] = {"index": d["index"], "at": at}
            now["track"]["method"] = d["method"]
            if d.get("recognizer"):
                now["track"]["recognizer"] = d["recognizer"]
        elif t == "play.ended" and d["play_id"] == now.get("play_id"):
            start = now.pop("play_at", None)
            now["playing"], now["silent_since"] = None, min(start + d["duration_s"], at) if start is not None else at
            now.pop("play_id")
            now.pop("track", None)
        elif t == "listeners.changed":
            now["listeners"], now["where"] = d["count"], list(d.get("where", []))
        elif t == "party.changed":
            now.update(party=d["active"], requests_mode=d["mode"], party_manual=d.get("manual", False),
                       party_id=d.get("party_id") if d["active"] else None,
                       party_ends=d.get("ends") if d["active"] else None)
            if "prep" in d:
                now["prep"] = d["prep"]
            if not d["active"]:
                reqs.clear()
        elif t == "request.added":
            reqs[d["id"]] = dict(d)
            if (now.get("on_deck") or {}).get("id") == d["id"]:     # back in the queue
                now["on_deck"] = None
        elif t == "request.on_deck":
            reqs.pop(d["id"], None)
            now["on_deck"] = {k: d[k] for k in ("id", "artist", "title", "record_id", "cover", "at") if k in d}
        elif t == "request.voted" and d["id"] in reqs:
            reqs[d["id"]]["votes"] = d["votes"]
        elif t == "request.closed":
            reqs.pop(d["id"], None)
            if (now.get("on_deck") or {}).get("id") == d["id"]:
                now["on_deck"] = None
        now["requests"] = _sort_requests(reqs.values()) if now["party"] else []
    return validate("now", now)


# ---------- rules JSON Schema can't express ----------

def semantic_errors(kind, doc):
    """Cross-field rules for shared documents (used by tests and tools/conformance.py)."""
    errs = []
    if kind == "catalog":
        if doc["count"] != len(doc["albums"]):
            errs.append(f"count {doc['count']} != {len(doc['albums'])} albums")
        ids = [a["id"] for a in doc["albums"]]
        errs += [f"duplicate id {i}" for i in sorted({i for i in ids if ids.count(i) > 1})]
        for a in doc["albums"]:
            ns = [t["n"] for t in a["tracks"]]
            if len(ns) != len(set(ns)):
                errs.append(f"{a['id']}: duplicate track positions")
    elif kind == "plays":
        for rid, r in doc["records"].items():
            if r["heard"] and max(r["heard"]) >= r["ntracks"]:
                errs.append(f"{rid}: heard index {max(r['heard'])} >= ntracks {r['ntracks']}")
    return errs
