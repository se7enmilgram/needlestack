"""needlestack setup: walk the components this machine runs, asking what each one's setup.toml asks (decision 101).

    needlestack setup                       everything for this machine; earlier answers are the defaults
    needlestack setup catalog relay ...     only these components (added to this machine if they weren't)
    needlestack setup --role turntable      choose the machine's role again (single / turntable / server)
    needlestack setup --status              what runs here, whether it answers, which secrets are set
    needlestack setup --list                every component and its roles

    --yes            keep the current answer to every question
    --answers FILE   answers by id (a TOML or JSON table: key, env name, component:NAME, test:NAME.ID, url:NAME, role)
    --dry-run        change nothing outside the config directory and run nothing heavy (no Olaf build, no level
                     test): print the systemd, pip and build steps instead
    --offline        reach nothing outside this machine: no checks that call out, no fetching Olaf, pip only from
                     --wheels (never PyPI), apt off by default
    --wheels DIR     pip installs from these wheels only (--no-index), for an offline install (docs/minimal.md)
    --olaf-src DIR   a copy of Olaf's git repository to build the identifier's engine from, instead of fetching it
    --config FILE    the needlestack.toml to update (default: NEEDLESTACK_CONFIG, else <config dir>/needlestack.toml)

needlestack.toml is updated in place: only the keys asked about change, comments and hand edits stay. Secrets go to
secrets.env (mode 600) and the config names them (env:NAME). The config directory is NEEDLESTACK_CONF_DIR
(~/.config/needlestack), the data directory NEEDLESTACK_DATA_DIR (~/.local/share/needlestack). --offline, --wheels and
--olaf-src can be given as NEEDLESTACK_SETUP_OFFLINE=1, NEEDLESTACK_WHEELS and NEEDLESTACK_OLAF_SRC."""
from __future__ import annotations

import argparse
import datetime
import getpass
import json
import os
import re
import secrets as _secrets
import subprocess
import sys
import tomllib
import urllib.parse
from pathlib import Path

import tomlkit

import needlestack.contracts as vc
from needlestack import durable, envfile
from needlestack import setup as S

HEADER = ("needlestack.toml, kept by `needlestack setup` (docs/setup.md). Edit freely: setup changes only the keys it\n"
          "asks about. Secrets are in secrets.env, named here as env:NAME.")


# ---------- where things live ----------

class Paths:
    def __init__(self, config=None, env=None):
        env = os.environ if env is None else env
        home = self.home = Path(env.get("HOME") or Path.home())
        self.conf = Path(env.get("NEEDLESTACK_CONF_DIR") or home / ".config/needlestack")
        self.data = Path(env.get("NEEDLESTACK_DATA_DIR") or home / ".local/share/needlestack")
        self.toml = Path(config or env.get("NEEDLESTACK_CONFIG") or self.conf / "needlestack.toml")
        self.secrets = self.conf / "secrets.env"
        self.state = self.conf / "setup.state"
        self.units = self.conf / "units"
        self.python = Path(env.get("NEEDLESTACK_VENV") or sys.prefix) / "bin" / "python"
        self.repo = Path(env["NEEDLESTACK_REPO"]) if env.get("NEEDLESTACK_REPO") else None
        self.offline = env.get("NEEDLESTACK_SETUP_OFFLINE") == "1"
        self.wheels = Path(env["NEEDLESTACK_WHEELS"]) if env.get("NEEDLESTACK_WHEELS") else None   # pip: these only
        self.olaf_src = Path(env["NEEDLESTACK_OLAF_SRC"]) if env.get("NEEDLESTACK_OLAF_SRC") else None
        self.asound = Path(env.get("NEEDLESTACK_ASOUND_CONF") or "/etc/asound.conf")      # decision 108 (tests move it)


def _atomic(path, text, mode=0o600):
    """Written beside, fsynced and renamed into place (needlestack.durable): a power cut leaves the old file or the new."""
    path.parent.mkdir(parents=True, exist_ok=True)
    durable.write_text(path, text, mode=mode)


def pip_index(paths):
    """pip's index options: the wheelhouse only when there is one, and never PyPI offline."""
    if paths.wheels:
        return ["--no-index", "--find-links", str(paths.wheels)]
    return ["--no-index"] if paths.offline else []


def pip_install(paths, *args):
    """pip install, from the wheelhouse only when there is one (an offline install)."""
    return [str(paths.python), "-m", "pip", "install", "-q", *pip_index(paths), *args]


# ---------- questions ----------

class IO:
    """Answers come from --answers (by id), then --yes (the default), then a line of input."""

    def __init__(self, yes=False, answers=None, inp=None, out=None, data=None):
        self.yes, self.answers, self.data = yes, dict(answers or {}), data
        self.inp, self.out = inp or sys.stdin, out or sys.stdout
        self.bold = hasattr(self.out, "isatty") and self.out.isatty()

    def say(self, s):
        self.out.write(f"\n\033[1m{s}\033[0m\n" if self.bold else f"\n{s}\n")

    def note(self, s):
        self.out.write(f"  {s}\n")

    def warn(self, s):
        self.out.write(f"  \033[33m! {s}\033[0m\n" if self.bold else f"  ! {s}\n")

    def _tty(self):
        return hasattr(self.inp, "isatty") and self.inp.isatty()

    def _line(self, prompt, secret=False):
        if secret and self._tty() and self.inp is sys.stdin:
            return getpass.getpass(prompt)
        self.out.write(prompt)
        self.out.flush()
        v = self.inp.readline()
        if not self._tty():
            self.out.write("\n")                       # answers piped in: one prompt per line
        return v.rstrip("\n")

    def given(self, id):
        return id in self.answers

    def raw(self, id):
        return self.answers[id]

    def ask(self, id, prompt, default=""):
        if id in self.answers:
            return _text(self.answers[id])
        if self.yes:
            return default
        v = self._line(f"  {prompt} [{default}]: " if default != "" else f"  {prompt}: ")
        return expand_data(v, self.data) if v != "" else default

    def secret(self, id, prompt):
        if id in self.answers:
            return _text(self.answers[id])
        if self.yes:
            return ""
        return self._line(f"  {prompt}: ", secret=True)

    def yesno(self, id, prompt, default):
        if id in self.answers and isinstance(self.answers[id], bool):
            return self.answers[id]
        a = self.ask(id, f"{prompt} (y/n)", "y" if default else "n")
        return a.strip().lower() in ("y", "yes", "true", "1")


def _text(v):
    if isinstance(v, bool):
        return "y" if v else "n"
    if isinstance(v, list):
        return ", ".join(str(x) for x in v)
    return str(v)


def _show(v):
    if isinstance(v, bool):
        return "y" if v else "n"
    if isinstance(v, list):
        return ", ".join(str(x) for x in v)
    return "" if v is None else str(v)


# ---------- secrets.env ----------

class Secrets:
    """secrets.env, read and written by systemd's EnvironmentFile= rules (needlestack.envfile): a value with a quote,
    a space, $, # or a backslash reads back exactly, and nothing sources it with a shell."""

    def __init__(self, path):
        self.path = path
        self.d = envfile.load(path)
        self.original = dict(self.d)

    def get(self, name):
        return self.d.get(name, "")

    def set(self, name, value):
        if value:
            why = envfile.bad_value(value)
            if why:
                raise ValueError(f"{name}: {why}")
            self.d[name] = value
        else:
            self.d.pop(name, None)

    def save(self):
        if self.d != self.original or not self.path.exists():
            _atomic(self.path, envfile.dumps(self.d), 0o600)
        os.chmod(self.path, 0o600)


# ---------- needlestack.toml, edited in place ----------

class Config:
    def __init__(self, path):
        self.path = path
        self.original = path.read_text() if path.is_file() else ""
        if self.original.strip():
            self.doc = tomlkit.parse(self.original)
        else:
            self.doc = tomlkit.document()
            for line in HEADER.splitlines():
                self.doc.add(tomlkit.comment(line))
        self.full = vc.load_config(self.plain())       # an invalid file stops setup before anything is asked
        self.defaults = vc.load_config({})

    def plain(self):
        return json.loads(json.dumps(self.doc.unwrap()))

    def get(self, key):
        return S.get(self.full, key)

    def default(self, key):
        return S.get(self.defaults, key)

    def has(self, key):
        return S.get(self.plain(), key, missing=_MISSING) is not _MISSING

    def set(self, key, value, keep=False):
        """Write key = value unless it's already that (or it's absent and that is the default, and not `keep`: a
        default answered against a suggestion is written, or the next run would suggest it away)."""
        if self.get(key) == value and (self.has(key) or (value == self.default(key) and not keep)):
            return False
        parts = key.split(".")
        node = self.doc
        for i, part in enumerate(parts[:-1]):
            if part not in node:
                node[part] = tomlkit.table(is_super_table=i < len(parts) - 2)
            node = node[part]
        node[parts[-1]] = value
        tgt = self.full
        for part in parts[:-1]:
            tgt = tgt.setdefault(part, {})
        tgt[parts[-1]] = value
        return True

    def unset(self, key):
        """Remove key from the file (it reads as its default again). -> whether it was there."""
        if not self.has(key):
            return False
        parts = key.split(".")
        node = self.doc
        for part in parts[:-1]:
            node = node[part]
        del node[parts[-1]]
        tgt, dflt = self.full, self.defaults
        for part in parts[:-1]:
            tgt, dflt = tgt[part], (dflt or {}).get(part)
        if isinstance(dflt, dict) and parts[-1] in dflt:
            tgt[parts[-1]] = dflt[parts[-1]]
        else:
            tgt.pop(parts[-1], None)
        return True

    def text(self):
        return tomlkit.dumps(self.doc)

    def validate(self):
        vc.load_config(self.plain())

    def save(self):
        self.validate()
        if self.text() != self.original:
            _atomic(self.path, self.text())
            return True
        return False


_MISSING = object()


class Ctx:
    """What a check, a menu or a test sees."""

    def __init__(self, cfg, secrets, io, paths):
        self.cfg, self.secrets, self.io, self.paths = cfg, secrets, io, paths
        self.offline = paths.offline
        self.dry = False                             # --dry-run: checks and tests build, record and install nothing
        self.component = ""
        self.here = set()
        self.role = "single"
        self.system_files = []                       # (file in the config dir, where it goes): installed with the units
        self.pending = {}                            # a name a queued system file defines -> what to use until then

    def system_file(self, name, text, dest):
        """Queue `text` for `dest` (outside the config dir): written to <conf>/<name> now, installed at the end."""
        f = self.paths.conf / name
        _atomic(f, text)
        self.system_files = [x for x in self.system_files if x[1] != dest] + [(f, dest)]
        return f

    def get(self, key):
        return self.cfg.get(key)

    def secret(self, name):
        return self.secrets.get(name)

    def note(self, s):
        self.io.note(s)


# ---------- asking one question ----------

def _prompt(ask):
    if ask.get("prompt"):
        return ask["prompt"]
    if ask.get("key"):
        try:
            d = S.key_schema(ask["key"]).get("description", "")
        except KeyError:
            d = ""
        return (d.split(". ")[0].rstrip(".") if d else ask["key"])
    return ask["env"]


def _checked(ask, value, ctx):
    """Run the ask's check: (ok, note)."""
    if not ask.get("check"):
        return True, None
    if ask.get("reaches_out") and ctx.offline:
        return True, "not checked (offline)"
    try:
        return True, S.resolve(ask["check"])(value, ctx)
    except S.SetupCheckFailed as e:
        return False, str(e)


def ask_one(ask, cfg, secrets, io, ctx):
    kind = ask["kind"]
    if not (io.yes or io.given(ask["env"] if kind in S.SECRET_KINDS else ask["key"])):
        for line in ask.get("help", []):               # for a person at the prompt: not for an answer already given
            io.note(line)
    if kind == "secret":
        return _ask_secret(ask, cfg, secrets, io, ctx)
    if kind == "secret-list":
        return _ask_secret_list(ask, cfg, secrets, io, ctx)
    if kind == "table-list":
        return _ask_table_list(ask, cfg, io, ctx)
    key = ask["key"]
    sch = S.key_schema(key)
    cur = cfg.get(key)
    default = cur
    suggested = False
    if ask.get("suggest") and cur == cfg.default(key) and not cfg.has(key):      # unanswered: a default written is an answer
        try:
            s = S.resolve(ask["suggest"])(ctx)
            default = cur if s is None or s == "" else s      # a suggested False (no encoder) counts
            suggested = default != cur
        except Exception:
            default = cur
    prompt = _prompt(ask)
    if kind == "bool":
        value = io.yesno(key, prompt, bool(default))
    elif kind == "menu":
        value = _ask_menu(ask, key, prompt, default, io, ctx)
        if value is None:
            return
    else:
        if kind in ("choice", "ordered"):
            allowed = ask.get("choices") or S.enum_of(sch)
            prompt = f"{prompt} ({' / '.join(str(x) for x in allowed)})" if kind == "choice" else \
                f"{prompt} (comma-separated, in order: {', '.join(allowed)})"
        if io.given(key) and isinstance(io.raw(key), list) and kind in ("ordered", "list"):
            raw = io.raw(key)
        else:
            raw = io.ask(key, prompt, _show(default))
        value, why = _parse(kind, raw, sch, ask)
        if why:
            io.warn(f"{why}: keeping {_show(cur) or 'it empty'}")
            return
    bad = key_errors(key, value)
    if bad:
        io.warn(f"not saved: {bad[0]}")
        return
    if value != cur:
        ok, note = _checked(ask, value, ctx)
        if not ok:
            io.warn(f"not saved: {note}")
            return
        if isinstance(note, S.Answer):
            value, note = note.value, note.note
        if note:
            io.note(note)
    cfg.set(key, value, keep=suggested and value == cur)          # the default, said against the suggestion


def key_errors(key, value):
    """What the config schema says about one value."""
    ptr = "/".join(f"properties/{p}" for p in key.split("."))
    return vc.errors(f"config#/{ptr}", value)


def _parse(kind, raw, sch, ask):
    """-> (value, None) or (None, why)."""
    if kind in ("text", "url"):
        v = raw.strip()
        if kind == "url" and v:
            u = urllib.parse.urlsplit(v)
            if not u.scheme or not (u.hostname or u.path):
                return None, f"{v} isn't a URL"
        return v, None
    if kind in ("int", "number"):
        try:
            v = int(raw) if kind == "int" else float(raw)
        except ValueError:
            return None, f"{raw} isn't a number"
        return v, None
    if kind == "choice":
        allowed = ask.get("choices") or S.enum_of(sch)
        for a in allowed:
            if str(a) == str(raw).strip():
                return a, None
        return None, f"{raw} isn't one of {', '.join(str(a) for a in allowed)}"
    if kind in ("ordered", "list"):
        items = raw if isinstance(raw, list) else [x.strip() for x in str(raw).split(",")]
        items = [x for x in dict.fromkeys(i for i in items if i)]
        if kind == "ordered":
            allowed = ask.get("choices") or S.enum_of(sch)
            bad = [x for x in items if x.lower() not in allowed]
            items = [x.lower() for x in items if x.lower() in allowed]
            if bad:
                return None, f"unknown: {', '.join(bad)} (choose from {', '.join(allowed)})"
        if len(items) < sch.get("minItems", 0):
            return None, f"needs at least {sch['minItems']}"
        return items, None
    raise ValueError(kind)


def _ask_menu(ask, key, prompt, default, io, ctx):
    """A numbered menu from the ask's options; with `free`, a typed value too (and plain text when there's no menu)."""
    try:
        opts = [] if ask.get("reaches_out") and ctx.offline else S.resolve(ask["options"])(ctx)
    except Exception as e:
        opts = []
        io.note(f"no menu ({e})")
    free = ask.get("free", False)
    if not opts:
        if free:
            return io.ask(key, prompt, _show(default)).strip()
        io.warn(f"nothing to choose from: keeping {default}. Run `needlestack setup {ctx.component}` again once it's plugged in")
        return None
    for i, o in enumerate(opts, 1):
        io.note(f"{i}) {o['label']}" + (f"  ({o['value']})" if o["label"] != o["value"] else ""))
    cur = next((str(i) for i, o in enumerate(opts, 1) if o["value"] == default), _show(default) if free else "1")
    a = io.ask(key, f"{prompt} (number{' or a name' if free else ''})", cur).strip()
    for o in opts:                                     # an answers file (or a person) may name it
        if a == o["value"]:
            return a
    if a.isdigit() and 1 <= int(a) <= len(opts):
        return opts[int(a) - 1]["value"]
    if free and a and not a.isdigit():
        return a
    io.warn(f"there's no {a}: keeping {default}")
    return None


def _field_kind(f, sch):
    if f.get("kind"):
        return f["kind"]
    if "enum" in sch:
        return "choice"
    return {"array": "list", "boolean": "bool", "integer": "int", "number": "number"}.get(sch.get("type"), "text")


def _summary(item):
    return ", ".join(f"{k} {_show(v)}" for k, v in item.items())


def _ask_item(ask, key, props, required, cfg, io):
    """One table of a table-list, field by field (a field's `when` sees the table's own fields by name)."""
    item = {}
    for f in ask["fields"]:
        name, fsch = f["name"], props[f["name"]]
        if f.get("when") and not S.when(f["when"], lambda k: item.get(k) if k in props else cfg.get(k)):
            continue
        kind, default = _field_kind(f, fsch), fsch.get("default", "")
        prompt = f.get("prompt") or (fsch.get("description", name).split(". ")[0].rstrip(".") or name)
        fid = f"{key}.{name}"
        if kind == "bool":
            v, why = io.yesno(fid, prompt, bool(default)), None
        else:
            if kind == "choice":
                prompt = f"{prompt} ({' / '.join(str(x) for x in fsch['enum'])})"
            raw = io.raw(fid) if io.given(fid) and isinstance(io.raw(fid), list) else io.ask(fid, f"{name}: {prompt}", _show(default))
            v, why = _parse(kind, raw, fsch, f)
        if why:
            io.warn(f"{why}: not added")
            return None
        if name in required and v in ("", None, []):
            io.warn(f"{name} is needed: not added")
            return None
        if name in required or v != default:
            item[name] = v
    return item


def _ask_table_list(ask, cfg, io, ctx):
    """A list of tables (e.g. [[publisher.targets]]): keep, add, remove N, clear."""
    key = ask["key"]
    sch = S.key_schema(key)
    props, required = sch["items"]["properties"], set(sch["items"].get("required", []))
    cur = [dict(t) for t in (cfg.get(key) or [])]

    def checked(item):
        ok, note = _checked(ask, item, ctx)
        if not ok:
            io.warn(f"not added: {note}")
            return False
        if note:
            io.note(note)
        return True

    if io.given(key) and isinstance(io.raw(key), list):    # an answers file: the whole list
        new = [dict(t) for t in io.raw(key)]
        bad = key_errors(key, new)
        if bad:
            io.warn(f"not saved: {bad[0]}")
            return
        if all(checked(t) for t in new if t not in cur):
            cfg.set(key, new)
        return
    io.note(f"{_prompt(ask)}:" + ("" if cur else " none yet"))
    for i, t in enumerate(cur, 1):
        io.note(f"  {i}) {_summary(t)}")
    if not cur and ask.get("suggest"):
        sug = S.resolve(ask["suggest"])(ctx) or []
        if sug:
            for t in sug:
                io.note(f"  suggested: {_summary(t)}")
            if io.yesno(f"{key}:suggested", "Use the suggestion?", True):
                cur = [t for t in sug if checked(t)]
    while True:
        a = io.ask(f"{key}:action", "add, remove N, clear, or Enter when done", "").strip().lower()
        once = io.given(f"{key}:action") or io.yes
        if a == "add":
            item = _ask_item(ask, key, props, required, cfg, io)
            if item and checked(item):
                cur.append(item)
                io.note(f"added: {_summary(item)}")
        elif a == "clear":
            cur = []
            io.note("removed them all")
        elif a.startswith("remove"):
            n = a.removeprefix("remove").strip()
            if n.isdigit() and 1 <= int(n) <= len(cur):
                io.note(f"removed: {_summary(cur.pop(int(n) - 1))}")
            else:
                io.warn(f"there's no {n or 'number given'}")
        elif a:
            io.warn(f"{a}? (add, remove N, clear, or Enter)")
        if not a or once:
            break
    bad = key_errors(key, cur)
    if bad:
        io.warn(f"not saved: {bad[0]}")
        return
    cfg.set(key, cur)


def _ask_secret(ask, cfg, secrets, io, ctx):
    env, key = ask["env"], ask.get("key")
    have = secrets.get(env)
    io.note(f"{_prompt(ask)}: {'set (…' + have[-4:] + '); Enter keeps it, none removes it' if have else 'not set'}")
    v = io.secret(env, "Value (not shown)" if not have else "New value")
    ref = env if ask.get("ref") == "name" else f"env:{env}"
    if v == "none":
        secrets.set(env, "")
        if key and not str(cfg.default(key)).startswith("env:"):
            cfg.set(key, cfg.default(key))
        io.note("removed")
        return
    if not v:
        if have and key:
            cfg.set(key, ref)
        return
    if envfile.bad_value(v):
        io.warn(f"not saved: {envfile.bad_value(v)} (a secret is one line)")
        return
    ok, note = _checked(ask, v, ctx)
    if not ok:
        io.warn(f"not saved: {note}")
        return
    secrets.set(env, v)
    if key:
        cfg.set(key, ref)
    io.note(f"saved in secrets.env{': ' + note if note else ''}")


def _ask_secret_list(ask, cfg, secrets, io, ctx):
    prefix, key = ask["env"], ask["key"]
    names = [r[4:] for r in (cfg.get(key) or []) if isinstance(r, str) and r.startswith("env:")]
    kept = [n for n in names if secrets.get(n)]
    io.note(f"{_prompt(ask)}: {len(kept)} set. Enter adds none, clear removes them all.")
    if io.given(prefix) and isinstance(io.raw(prefix), list):
        new = list(io.raw(prefix))
    else:
        new = []
        while True:
            v = io.secret(prefix, "Add one (Enter when done)")
            if not v or io.given(prefix):
                if v:
                    new.append(v)
                break
            new.append(v)
    if "clear" in new:
        for n in kept:
            secrets.set(n, "")
        kept, new = [], new[new.index("clear") + 1:]
        io.note("removed")
    n = 1 + max([int(m.group(1)) for k in kept if (m := re.search(r"_(\d+)$", k))] or [0])
    for v in new:
        if envfile.bad_value(v):
            io.warn(f"not added: {envfile.bad_value(v)} (a secret is one line)")
            continue
        ok, note = _checked(ask, v, ctx)
        if not ok:
            io.warn(f"not added: {note}")
            continue
        name = f"{prefix}{n}"
        secrets.set(name, v)
        kept.append(name)
        n += 1
        io.note(f"added ({name}{'; ' + note if note else ''})")
    cfg.set(key, [f"env:{k}" for k in kept])


# ---------- the machine's components ----------

def listen_host(cfg):
    """Where this machine's units listen: [setup] bind, else every address."""
    return (cfg.get("setup.bind") if cfg is not None else "") or "0.0.0.0"


def local_host(cfg):
    """How this machine's components reach each other: 127.0.0.1, or [setup] bind when it is another address (a
    component listening only on the LAN address doesn't answer on 127.0.0.1)."""
    h = listen_host(cfg)
    return "127.0.0.1" if h == "0.0.0.0" else h


def _here_url(comp, cfg=None):
    """This machine (local_host) and the component's port, with the path of its [urls] default (the stream's
    /stream.mp3)."""
    path = urllib.parse.urlsplit(cfg.default(f"urls.{comp['url']}")).path if cfg is not None else ""
    return f"http://{local_host(cfg)}:{comp['run'].get('url_port', comp['run']['port'])}{path if path != '/' else ''}"


def _local(url, default_url, cfg=None):
    """A Compose default (http://catalog:8081) on a one-machine install: the same port on this machine."""
    u = urllib.parse.urlsplit(default_url)
    h = local_host(cfg)
    return urllib.parse.urlunsplit((u.scheme, f"{h}:{u.port}" if u.port else h, u.path, u.query, ""))


def runs(comp, cfg):
    """Whether the component runs as a service: it has a `run`, and its `run_when` (if any) holds for cfg (capture
    only with [capture] encode or tap)."""
    return bool(comp.get("run")) and (not comp.get("run_when") or S.when(comp["run_when"], cfg.get))


def choose(mans, state, role, named, io, cfg):
    """-> (components on this machine, the ones to walk now)."""
    byname = {c["name"]: c for c in mans}
    here = set(state.get("components") or [])
    before = set(here)
    first = not state.get("components")
    if named:
        unknown = [n for n in named if n not in byname]
        if unknown:
            raise SystemExit(f"unknown component(s): {', '.join(unknown)} (needlestack setup --list)")
        here |= set(named)
        return here, [c for c in mans if c["name"] in named]
    here = {n for n in here if n in byname and role in byname[n]["roles"]}   # a new role: the rest leave
    for c in mans:
        if role not in c["roles"]:
            continue
        if not c.get("optional"):
            here.add(c["name"])
            continue
        on_now = c["name"] in here or (bool(cfg.get(c["enable"])) if c.get("enable") else False)
        default = on_now if not first else (on_now or c.get("default_on", False))
        f = c.get("follows")
        if f and f in here and (first or f not in before):        # the publisher goes with public
            default = True
        if io.yesno(f"component:{c['name']}", f"Run {c['name']} here? {c['summary']}", default):
            here.add(c["name"])
        else:
            here.discard(c["name"])
            if c.get("enable") and cfg.get(c["enable"]):
                cfg.set(c["enable"], False)
    return here, [c for c in mans if c["name"] in here]


def wire(mans, here, walk, role, cfg, io):
    """[urls]: 127.0.0.1 for what runs here; asked for what this machine's components need from elsewhere. The needs
    that depend on an answer (`needs_when`) are asked after their component's questions (wire_when). -> what was asked."""
    wire_here(mans, here, cfg)
    needs = sorted({n for c in walk for n in c.get("needs", [])})
    for n in needs:
        ask_url(n, mans, here, role, cfg, io)
    return set(needs)


def wire_here(mans, here, cfg):
    """[urls] for the components on this machine that run (127.0.0.1); one here that runs no service (run_when) has
    none: nothing could answer at it."""
    for c in mans:
        if c["name"] in here and c.get("url") and c.get("run"):
            if runs(c, cfg):
                cfg.set(f"urls.{c['url']}", _here_url(c, cfg))
            else:
                cfg.unset(f"urls.{c['url']}")


def needs_of(comp, cfg):
    """A component's [urls] needs: always, and those its answers call for (needs_when)."""
    return list(comp.get("needs", [])) + [n for n, expr in (comp.get("needs_when") or {}).items() if S.when(expr, cfg.get)]


def wire_when(comp, asked, mans, here, role, cfg, io):
    """The needs that depend on comp's answers (the identifier's stream, only with identifier.audio = stream)."""
    for n in needs_of(comp, cfg):
        if n not in asked:
            asked.add(n)
            ask_url(n, mans, here, role, cfg, io)


def ask_url(n, mans, here, role, cfg, io):
    """Where [urls] n is, unless a component on this machine provides it."""
    p = next((c for c in mans if c.get("url") == n), None)
    if p and p["name"] in here:
        return
    key, cur = f"urls.{n}", cfg.get(f"urls.{n}")
    compose = cur == cfg.default(key)              # still the Compose name (http://catalog:8081): no use elsewhere
    if role == "single" or (role == "turntable" and p is None):    # a need nobody here provides: this machine
        default = _local(cur, cur, cfg) if compose else cur
    else:
        default = "" if compose else cur
    who = f"the {p['name']} component" if p else _url_label(key, n)
    example = _example(cfg.default(key), p)
    v = io.ask(f"url:{n}", f"Where is {who}? (e.g. {example})", default).strip()
    u = urllib.parse.urlsplit(v)
    if u.scheme in ("http", "https") and u.hostname:
        cfg.set(key, v)
    elif not v:
        io.warn(f"not set: [urls] {n} stays {cur}, which only works inside Compose. Run setup again to set it")
    else:
        io.warn(f"{v} isn't an http(s) URL: keeping {cur}")


def _url_label(key, name):
    """'The MP3 stream: the Icecast mount...' -> 'the MP3 stream'."""
    d = S.key_schema(key).get("description", "").split(":")[0].split(" (")[0].rstrip(".")
    return (d[:1].lower() + d[1:]) if d else name


def _example(default_url, provider):
    """The Compose default with its host named for the machine that would run it."""
    u = urllib.parse.urlsplit(default_url)
    turntable_only = provider is not None and "server" not in provider["roles"]
    host = "turntable.lan" if provider is None or turntable_only else "server.lan"
    return urllib.parse.urlunsplit((u.scheme, f"{host}:{u.port}" if u.port else host, u.path, "", ""))


ADMIN_TOKEN = "NEEDLESTACK_ADMIN_TOKEN"
TOKEN_LABELS = {ADMIN_TOKEN: "admin token", "NEEDLESTACK_PUBLIC_TOKEN": "public token"}


def shared_names(mans, here):
    """The admin token, then the tokens shared by components on this machine (public's, which web-api checks)."""
    return [ADMIN_TOKEN] + sorted({n for c in mans if c["name"] in here for n in c.get("shared_secrets", [])} - {ADMIN_TOKEN})


def shared_token(name, role, secrets, io):
    """One token for the whole install: a second machine takes the first one's (components check each other's
    requests with it)."""
    if secrets.get(name):
        return
    label = TOKEN_LABELS.get(name, name)
    if role != "single":
        io.say(f"The {label}")
        io.note("Every machine of this install uses the same one. If another machine is set up already, paste its")
        io.note(f"{name} (its secrets.env; `needlestack setup --status` shows a fingerprint to compare).")
        v = io.secret(name, "Token (Enter = make one here, then copy it to the others)").strip()
        if v and envfile.bad_value(v):
            io.warn(f"not saved: {envfile.bad_value(v)}; making one here instead")
        elif v:
            secrets.set(name, v)
            io.note(f"saved (fingerprint {token_fingerprint(v)})")
            return
    secrets.set(name, _secrets.token_hex(24))
    io.note(f"made {'an' if label[0] in 'aeiou' else 'a'} {label} (secrets.env, fingerprint {token_fingerprint(secrets.get(name))})"
            + ("; copy its line to this install's other machines" if role != "single" else ""))


def token_fingerprint(token):
    """Enough to compare two machines' tokens by eye, nothing that helps guess one."""
    import hashlib
    return hashlib.sha256(token.encode()).hexdigest()[:8]


def place_data(comp, cfg, paths):
    """A component's /data/... defaults (the Compose layout) follow this install's data directory."""
    sec = comp.get("section")
    if not sec:
        return
    try:
        props = S.key_schema(sec).get("properties", {})
    except KeyError:
        return
    for k, sch in props.items():
        d = sch.get("default")
        key = f"{sec}.{k}"
        if isinstance(d, str) and d.startswith("/data/") and cfg.get(key) == d:
            cfg.set(key, str(paths.data / d[len("/data/"):]))
    for key in comp.get("places", []):                 # a Compose mount of its own (/hls): <data>/hls
        d = cfg.default(key)
        if isinstance(d, str) and cfg.get(key) == d:
            cfg.set(key, str(paths.data / Path(d).name))


def link(mans, here, cfg, io):
    """Keys one component on this machine takes from another's (public.hls_dir = hls.dir)."""
    owner = {c["section"]: c["name"] for c in mans if c.get("section")}
    for c in mans:
        if c["name"] not in here:
            continue
        for key, src in (c.get("links") or {}).items():
            if owner.get(key.split(".")[0]) in here and cfg.set(key, cfg.get(src)):
                io.note(f"{key} = {cfg.get(src)} (the same as {src})")


def console_components(mans, here, role, cfg):
    """[console] components: what runs on this machine (at its status port), and on an install of several machines
    the components elsewhere that [urls] has an address for (asked by setup, or set by hand). Not the console itself,
    and not a stream elsewhere at another path than the component's (an Icecast mount isn't a component)."""
    out = {c["name"]: f"http://{local_host(cfg)}:{c['run'].get('url_port', c['run']['port'])}"
           for c in mans if c["name"] in here and runs(c, cfg) and c["name"] != "console"}
    if role == "single":
        return dict(sorted(out.items()))
    for c in mans:
        n = c.get("url")
        if not n or not c.get("run") or c["name"] in here or c["name"] in out:
            continue
        url, default = cfg.get(f"urls.{n}"), cfg.default(f"urls.{n}")
        u = urllib.parse.urlsplit(url or "")
        if not url or url == default or not u.hostname or (n == "stream" and u.path != urllib.parse.urlsplit(default).path):
            continue
        out[c["name"]] = urllib.parse.urlunsplit((u.scheme, u.netloc, "", "", ""))
    return dict(sorted(out.items()))


# ---------- running them ----------

def _arg(a, comp, cfg, paths):
    def sub(m):
        name = m.group(1)
        if name == "data":
            return str(paths.data)
        if name == "port":
            return str(comp["run"]["port"])
        if name.startswith("cfg:"):
            return str(cfg.get(name[4:]))
        raise ValueError(f"{comp['name']}: unknown placeholder {{{name}}}")
    v = re.sub(r"\{([a-z_:.]+)\}", sub, a)
    return f'"{v}"' if any(c.isspace() for c in v) else v


HOME_DIRS = ("/home", "/root", "/run/user")


def write_paths(comp, cfg, paths):
    """What the unit may write under ProtectSystem=strict: the data directory and the paths its manifest's
    run.writes keys name (a file's directory: SQLite writes its -wal beside it); with run.own_env (public) only the
    latter. None = its writes aren't all in config (no run.writes): the unit gets ProtectSystem=full."""
    run = comp["run"]
    if "writes" not in run:
        return None
    vals = []
    for key in run["writes"]:
        if "[]." in key:
            lst, field = key.split("[].")
            vals += [t.get(field) for t in (cfg.get(lst) or []) if isinstance(t, dict)]
        else:
            vals.append(cfg.get(key))
    out = [] if "own_env" in run else [paths.data]
    for v in vals:
        if not isinstance(v, str) or not v.strip() or "://" in v:
            continue                                   # unset (its default is under the data dir) or not a path
        p = Path("/") / Path(v.strip()).expanduser()   # a unit runs in /: a relative path is under it
        out.append(p.parent if p.suffix else p)
    seen = []
    for p in sorted({Path(os.path.normpath(p)) for p in out}, key=lambda p: (len(p.parts), str(p))):
        if not any(p == q or q in p.parents for q in seen):
            seen.append(p)
    return seen


def _under_home(p, paths):
    return any(p == Path(h) or Path(h) in p.parents for h in (*HOME_DIRS, str(paths.home)))


def env_file(comp, paths):
    """The secrets file a unit reads: its own (<name>.env) with run.own_env, else secrets.env."""
    return paths.conf / f"{comp['name']}.env" if "own_env" in comp["run"] else paths.secrets


def write_own_env(mans, here, secrets, paths):
    """<name>.env (mode 600) for each component here with run.own_env: only those secrets, from secrets.env."""
    for c in mans:
        own = (c.get("run") or {}).get("own_env")
        if own is not None and c["name"] in here:
            _atomic(env_file(c, paths), envfile.dumps({n: secrets.get(n) for n in own if secrets.get(n)}), 0o600)


def hardening(comp, cfg, paths):
    """systemd sandboxing that doesn't break the component: no new privileges, a private /tmp, other users'
    processes hidden (ProtectProc=invisible: an ffmpeg's arguments), the system read-only but for what it writes
    (strict when run.writes says what that is, else full), home read-only when nothing it writes is there, and the
    audio group for the sound card (never PrivateDevices). With run.own_env (public): home read-only anyway (its
    writes stay writable inside it), and secrets.env out of reach."""
    rw = write_paths(comp, cfg, paths)
    own = "own_env" in comp["run"]
    out = ["NoNewPrivileges=yes", "PrivateTmp=yes", "ProtectProc=invisible"]
    q = lambda p: f'"-{p}"' if any(c.isspace() for c in str(p)) else f"-{p}"    # noqa: E731 ("-": may be missing)
    if rw is None:
        out.append("ProtectSystem=full")
    else:
        out += ["ProtectSystem=strict"] + (["ReadWritePaths=" + " ".join(q(p) for p in rw)] if rw else [])
        if own or not any(_under_home(p, paths) for p in rw):
            out.append("ProtectHome=read-only")
    if own:
        out.append(f"InaccessiblePaths={q(paths.secrets)}")
    if comp["run"].get("audio"):
        out.append("SupplementaryGroups=audio")
    return out


def unit_text(comp, cfg, paths, here, user):
    run = comp["run"]
    host = listen_host(cfg)
    args = [_arg(a, comp, cfg, paths) for a in run.get("args", [])]
    args = [a.replace("0.0.0.0:", f"{host}:") for a in args]        # public's --status-listen
    if run.get("listen_arg", True):
        args = ["--listen", f"{host}:{run['port']}"] + args
    after = ["network-online.target"] + [n if "." in n else f"needlestack-{n}.service" for n in run.get("after", [])
                                         if "." in n or n in here]
    return "\n".join([
        "[Unit]",
        f"Description=Needlestack {comp['name']}: {comp['summary']}",
        f"After={' '.join(after)}",
        "Wants=network-online.target",
        "",
        "[Service]",
        f"User={user}",
        f"EnvironmentFile={env_file(comp, paths)}",
        f"Environment=NEEDLESTACK_CONFIG={paths.toml}",
        f"ExecStart={paths.python} -m {run['module']}{''.join(' ' + a for a in args)}",
        f"SyslogIdentifier=needlestack-{comp['name']}",
        *([f"Nice={run['nice']}"] if "nice" in run else []),
        *(["CPUSchedulingPolicy=fifo", f"CPUSchedulingPriority={run['realtime']}"] if "realtime" in run else []),
        *hardening(comp, cfg, paths),
        "Restart=on-failure",
        "RestartSec=5",
        "",
        "[Install]",
        "WantedBy=multi-user.target",
        ""])


def _root_cmd(cmd, dry, io):
    if dry:
        io.note(f"[dry-run] sudo {' '.join(cmd)}")
        return 0
    full = cmd if os.geteuid() == 0 else ["sudo", *cmd]
    return subprocess.run(full).returncode


def waiting(comps, ctx):
    """{name: what's left} for the components that can't start yet (their manifest's `ready`)."""
    out = {}
    for c in comps:
        if runs(c, ctx.cfg) and c.get("ready"):
            why = S.resolve(c["ready"])(ctx)
            if why:
                out[c["name"]] = why
    return out


def install_units(mans, here, walk, dropped, cfg, paths, io, dry, wait=None, before=()):
    """Write and install each unit; enable and (re)start the ones that are ready. One that isn't (wait) is stopped if
    an earlier run started it, so it never crash-loops."""
    import pwd
    user = pwd.getpwuid(os.getuid()).pw_name
    wait = wait or {}
    paths.units.mkdir(parents=True, exist_ok=True)
    names = []
    held = []
    idle = []
    for c in walk:
        if not c.get("run"):
            continue
        name = f"needlestack-{c['name']}.service"
        f = paths.units / name
        if not runs(c, cfg):                           # its run_when is false: no service (one installed before goes)
            io.note(f"{c['name']}: no service ({c['run_when']} is false)")
            if f.exists():
                idle.append(name)
                if not dry:
                    f.unlink()
            continue
        f.write_text(unit_text(c, cfg, paths, here, user))
        if dry:
            io.note(f"[dry-run] would install {f}")
        else:
            _root_cmd(["install", "-m", "644", str(f), f"/etc/systemd/system/{name}"], dry, io)
        if c["name"] in wait:
            if c["name"] in before:
                held.append(name)
        else:
            names.append(name)
    for n in dropped:
        _root_cmd(["systemctl", "disable", "--now", f"needlestack-{n}.service"], dry, io)
    for n in idle:
        _root_cmd(["systemctl", "disable", "--now", n], dry, io)
        _root_cmd(["rm", "-f", f"/etc/systemd/system/{n}"], dry, io)
    if names or held or idle:
        _root_cmd(["systemctl", "daemon-reload"], dry, io)
    for n in held:
        _root_cmd(["systemctl", "disable", "--now", n], dry, io)
    if names:
        _root_cmd(["systemctl", "enable", "--now", *names], dry, io)
        _root_cmd(["systemctl", "restart", *names], dry, io)


def install_system_files(files, io, dry, today=None):
    """Each queued file to its place: one there already is kept beside it first (<dest>.before-needlestack-<date>)."""
    today = today or datetime.date.today().isoformat()
    for src, dest in files:
        if Path(dest).exists() and Path(dest).read_bytes() != Path(src).read_bytes():
            _root_cmd(["cp", "-p", str(dest), f"{dest}.before-needlestack-{today}"], dry, io)
        _root_cmd(["install", "-m", "644", str(src), str(dest)], dry, io)


def extras_for(mans, here, cfg):
    """The pip extras of the components here, with those only some answers need (shazam when it's a recognizer)."""
    out = set()
    for c in mans:
        if c["name"] in here:
            out |= set(c.get("extras", []))
            out |= {e for e, expr in (c.get("extras_when") or {}).items() if S.when(expr, cfg.get)}
    return sorted(out)


def extra_requirements(extras, paths):
    """The distributions (names only) the pip extras need, from the repo's pyproject.toml or the installed metadata."""
    reqs = {}
    if paths.repo and (paths.repo / "pyproject.toml").is_file():
        opt = tomllib.loads((paths.repo / "pyproject.toml").read_text())["project"].get("optional-dependencies", {})
        reqs = {e: opt.get(e, []) for e in extras}
    else:
        import importlib.metadata as md
        try:
            req = md.requires("needlestack") or []
        except md.PackageNotFoundError:
            req = []
        for e in extras:
            reqs[e] = [r.split(";")[0] for r in req if re.search(rf"extra\s*==\s*['\"]{re.escape(e)}['\"]", r)]
    return sorted({re.match(r"[A-Za-z0-9_.-]+", r.strip()).group(0) for rs in reqs.values() for r in rs if r.strip()})


def not_installed(names):
    """The distributions of `names` this Python doesn't have (versions aren't compared)."""
    import importlib.metadata as md
    out = []
    for n in names:
        try:
            md.distribution(n)
        except md.PackageNotFoundError:
            out.append(n)
    return out


def offline_extras_missing(mans, here, paths, cfg=None):
    """Offline with no wheelhouse pip can't install anything: what the extras here need and this Python lacks."""
    if not paths.offline or paths.wheels:
        return []
    extras = extras_for(mans, here, cfg) if cfg is not None else \
        sorted({e for c in mans if c["name"] in here for e in c.get("extras", [])})
    return not_installed(extra_requirements(extras, paths))


def install_extras(mans, here, paths, io, dry, cfg=None):
    extras = extras_for(mans, here, cfg) if cfg is not None else \
        sorted({e for c in mans if c["name"] in here for e in c.get("extras", [])})
    if not extras:
        return
    if paths.offline and not paths.wheels:             # nothing to install from: only say what's missing
        miss = not_installed(extra_requirements(extras, paths))
        if miss:
            io.warn(f"offline with no wheelhouse: {', '.join(miss)} (extras {', '.join(extras)}) can't be installed. "
                    "Run setup again with --wheels DIR (docs/minimal.md)")
        else:
            io.note(f"extras {', '.join(extras)}: already installed (offline, nothing fetched)")
        return
    spec = f"{paths.repo}[{','.join(extras)}]" if paths.repo else None
    if not spec:
        io.note(f"needs the extras {', '.join(extras)}: pip install 'needlestack[{','.join(extras)}]'")
        return
    cmd = pip_install(paths, "-e", spec)
    if dry:
        io.note(f"[dry-run] {' '.join(cmd[:-1])} '{spec}'")
        return
    io.note(f"installing extras: {', '.join(extras)}" + (f" (from {paths.wheels})" if paths.wheels else ""))
    subprocess.run(cmd, check=False)


def missing_commands(walk, which=None):
    import shutil
    which = which or shutil.which
    out = {}
    for c in walk:
        for cmd, pkg in (c.get("commands") or {}).items():
            if not which(cmd):
                out[cmd] = pkg
    return out


# ---------- status ----------

def status(mans, state, cfg, secrets, paths, io, probe=None):
    from needlestack.setup.checks import health
    probe = probe or health
    here = set(state.get("components") or [])
    io.say(f"This machine: {state.get('role', 'not set up yet')}")
    io.note(f"config: {paths.toml}")
    ok = True
    for c in mans:
        if c["name"] not in here:
            continue
        line = c["name"]
        if c.get("run") and not runs(c, cfg):
            line += f": no service ({c['run_when']} is false)"
        elif c.get("run"):
            port = c["run"].get("url_port", c["run"]["port"])
            up = probe(f"http://{local_host(cfg)}:{port}/component/status")
            ok = ok and up
            line += f": {'up' if up else 'not answering'} (:{port})"
        sec = [a for a in c.get("ask", []) if a["kind"] == "secret" and (not a.get("when") or S.when(a["when"], cfg.get))]
        if sec:
            line += "; " + ", ".join(f"{a['env']} {'set' if secrets.get(a['env']) else 'not set'}" for a in sec)
        io.note(line)
    for name in shared_names(mans, here):
        tok = secrets.get(name)
        io.note(f"{TOKEN_LABELS.get(name, name)}: {'set, fingerprint ' + token_fingerprint(tok) if tok else 'not set'}"
                " (secrets.env; the same on every machine)")
    return 0 if ok else 1


# ---------- main ----------

def expand_data(v, data):
    """`{data}` in an answer (text, or inside a list or a table, at any depth) is this install's data directory."""
    if data is None:
        return v
    if isinstance(v, str):
        return v.replace("{data}", str(data))
    if isinstance(v, list):
        return [expand_data(x, data) for x in v]
    if isinstance(v, dict):
        return {k: expand_data(x, data) for k, x in v.items()}
    return v


def _load_answers(path, data=None):
    """Answers by id. `{data}` in an answer is this install's data directory (identifier.olaf_dir = "{data}/olaf"),
    in nested tables and lists too."""
    if not path:
        return {}
    text = Path(path).read_text()
    return expand_data(json.loads(text) if path.endswith(".json") else tomllib.loads(text), data)


def parser():
    ap = argparse.ArgumentParser(prog="needlestack setup", description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("\n\n", 1)[1])
    ap.add_argument("components", nargs="*")
    ap.add_argument("--role", choices=S.ROLES)
    ap.add_argument("--yes", "-y", action="store_true")
    ap.add_argument("--answers")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--wheels")
    ap.add_argument("--olaf-src")
    ap.add_argument("--config")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--list", action="store_true")
    return ap


def main(argv=None, inp=None, out=None, env=None):
    a = parser().parse_args(argv)
    paths = Paths(a.config, env)
    io = IO(a.yes, _load_answers(a.answers, paths.data), inp, out, data=paths.data)
    paths.offline = paths.offline or a.offline
    if a.wheels:
        paths.wheels = Path(a.wheels).expanduser().resolve()
    if a.olaf_src:
        paths.olaf_src = Path(a.olaf_src).expanduser().resolve()
    mans = S.manifests()
    if a.list:
        for c in mans:
            io.note(f"{c['name']:<11} {'/'.join(c['roles']):<24} {'optional' if c.get('optional') else '':<9} {c['summary']}")
        return 0
    named = list(dict.fromkeys(a.components))
    state = json.loads(paths.state.read_text()) if paths.state.is_file() and paths.state.stat().st_size else {}
    try:
        cfg = Config(paths.toml)
    except vc.ContractError as e:
        io.warn(f"{paths.toml} isn't valid, so nothing was changed: fix it first")
        for line in e.errors:
            io.note(line)
        return 2
    secrets = Secrets(paths.secrets)
    if a.status:
        return status(mans, state, cfg, secrets, paths, io)

    if state:
        io.note(f"using your earlier answers ({paths.toml})")
    role = a.role or state.get("role")
    if not role:
        io.say("This machine's role")
        for r in S.ROLES:
            io.note(f"{r}: {S.ROLE_HELP[r]}")
        role = io.ask("role", "Role", "single")
        if role not in S.ROLES:
            io.warn(f"{role} isn't a role: using single")
            role = "single"
    before = set(state.get("components") or [])
    if not named:
        io.say("Components on this machine")
    here, walk = choose(mans, state, role, named, io, cfg)
    dropped = sorted(n for n in before - here if any(c["name"] == n and c.get("run") for c in mans))
    miss = offline_extras_missing(mans, here, paths)
    if miss:                                           # before the questions: pip has nothing to install them from
        io.warn(f"offline with no wheelhouse, and this machine's components need {', '.join(miss)}, which isn't "
                "installed: give setup one (--wheels DIR, docs/minimal.md). Nothing was changed")
        return 2

    ctx = Ctx(cfg, secrets, io, paths)
    ctx.here, ctx.role, ctx.dry = here, role, a.dry_run
    asked = wire(mans, here, walk, role, cfg, io)
    miss = missing_commands([c for c in mans if c["name"] in here])
    if miss:                                           # before the questions: a check may need them (Olaf's build)
        pkgs = sorted(set(miss.values()))
        io.warn(f"not installed: {', '.join(sorted(miss))}")
        if paths.offline:
            io.note("offline: apt can install them only from its cache or a local mirror (docs/minimal.md)")
        if io.yesno("apt", f"Install {' '.join(pkgs)} with apt?", not paths.offline):
            _root_cmd(["apt-get", "install", "-y", "-q", *pkgs], a.dry_run, io)
    for c in walk:
        ctx.component = c["name"]
        io.say(f"{c['name']}: {c['summary']}")
        for line in c.get("notes", []):
            io.note(line)
        place_data(c, cfg, paths)
        if c.get("enable"):
            cfg.set(c["enable"], True)
        for ask in c.get("ask", []):
            if ask.get("when") and not S.when(ask["when"], cfg.get):
                continue
            ask_one(ask, cfg, secrets, io, ctx)
        for t in c.get("test", []):
            if io.yes and not io.given(f"test:{c['name']}.{t['id']}"):
                continue                               # --yes keeps answers; it doesn't run tests
            if io.yesno(f"test:{c['name']}.{t['id']}", t["prompt"], t.get("default", True)):
                try:
                    io.note(S.resolve(t["run"])(ctx) or "done")
                except S.SetupCheckFailed as e:
                    io.warn(str(e))
        wire_when(c, asked, mans, here, role, cfg, io)

    wire_here(mans, here, cfg)                         # the answers may have changed what runs (capture's run_when)
    link(mans, here, cfg, io)
    if "console" in here and cfg.set("console.components", console_components(mans, here, role, cfg)):
        io.note(f"the console shows: {', '.join(cfg.get('console.components')) or 'nothing else'}")
    for name in shared_names(mans, here):
        shared_token(name, role, secrets, io)
    try:
        cfg.validate()
    except vc.ContractError as e:
        io.warn("these answers don't make a valid config, so nothing was written:")
        for line in e.errors:
            io.note(line)
        return 2
    io.say("Saving")
    io.note(f"config: {paths.toml}{' (updated)' if cfg.save() else ' (unchanged)'}")
    secrets.save()
    write_own_env(mans, here, secrets, paths)
    state = {**state, "role": role, "components": sorted(here),
             "updated": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
    _atomic(paths.state, json.dumps(state, indent=1, sort_keys=True) + "\n")
    install_extras(mans, here, paths, io, a.dry_run, cfg)
    install_system_files(ctx.system_files, io, a.dry_run)
    units = [c for c in mans if c["name"] in here] if not named else walk
    wait = waiting(units, ctx)
    install_units(mans, here, units, dropped, cfg, paths, io, a.dry_run, wait, before)
    io.say("Done" if not wait else "Done, but not everything runs yet")
    for n, why in wait.items():
        io.warn(f"{n} {why}")
    io.note("Later: needlestack setup NAME (one component), --status, --list. Docs: docs/setup.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
