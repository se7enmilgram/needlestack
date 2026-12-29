"""The archive's HTTP face (decision 74): what the archive holds for a record, and the few changes made by hand.

    python -m needlestack.archive.server --config needlestack.toml [--listen 0.0.0.0:8089]

Read straight from the files the keeper keeps: `masters/<record>/<side>/take-*.json` (one manifest per take, `kept` =
best | fill | spare) and `incoming/` (takes still waiting for their record). Nothing is cached, so it is never stale.

By hand:
  - pinTake: this take is the side's master. Written as `pin.json` beside the takes; the keeper ranks a pinned take
    first on its next run (the gate notices the pin, so that is within minutes) and the library export follows.
  - unpinTake: the keeper chooses again.
  - deleteTake: a spare, now rather than after the grace period. Never the master, a fill, or a pinned take.
Changes take the keeper's lock (`.keeper.lock` in the archive root) without waiting: while a keeper run holds it the
answer is 409, try again in a minute. Reads never take it.

Every operation but listTakes needs NEEDLESTACK_ADMIN_TOKEN."""
from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import needlestack.contracts as vc

from .keeper import Busy, lock, read_pin, safe

TAKE = re.compile(r"[A-Za-z0-9_-]{1,64}")
ORDER = {"best": 0, "fill": 1, "spare": 2, None: 3}


def _iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def err(code, msg):
    return code, {"error": msg}


class ArchiveService:
    def __init__(self, cfg, clock=time.time):
        a = cfg["archive"]
        self.root, self.grace_days, self.clock = Path(a["root"]), a["grace_days"], clock

    # ---------- reading ----------
    def _manifests(self, d):
        for p in sorted(d.glob("take-*.json")):
            try:
                yield p, json.loads(p.read_text())
            except (OSError, ValueError):
                continue                                  # half-written by the keeper: next time

    def _summary(self, p, m, pin):
        audio, lv, trim = m["audio"], m.get("levels") or {}, m.get("trim")
        f = p.with_name(audio["file"])
        size = audio.get("bytes")
        if size is None:
            try:
                size = f.stat().st_size
            except OSError:
                size = None
        songs = list(dict.fromkeys(x["title"] for x in m.get("marks") or [] if x.get("title")))[:20]
        out = {"take": m["take"], "kept": m.get("kept"), "recorded": _iso(m["recorded"]["start"]), "seconds": audio["seconds"],
               "pinned": pin == m["take"], "songs": songs}
        if trim:
            out["music_s"] = round(trim["end_s"] - trim["start_s"], 1)
        for k, src in (("clipped", "clipped"), ("peak_db", "peak_db"), ("floor_db", "floor_db")):
            if lv.get(src) is not None:
                out[k] = lv[src]
        if m.get("quality") is not None:
            out["quality"] = m["quality"]
        if size is not None:
            out["bytes"] = size
        if m.get("kept") == "spare" and pin != m["take"]:
            out["prune_after"] = _iso(m["recorded"]["end"] + self.grace_days * 86400)
        return out

    def listTakes(self, record_id=None, **_):
        """A record's takes, side by side: the master first, then fills, then spares (newest first)."""
        if not record_id:
            return err(422, "say which record: ?record_id=")
        d = self.root / "masters" / safe(record_id)
        sides = []
        for sd in sorted(x for x in (d.iterdir() if d.is_dir() else []) if x.is_dir() and not x.name.startswith(("@", "."))):
            pin = read_pin(sd)
            takes, side = [], None
            for p, m in self._manifests(sd):
                if m.get("record_id") != record_id:
                    continue                              # another record whose id makes the same folder name
                side = side or m.get("side")
                takes.append(self._summary(p, m, pin))
            if takes:
                takes.sort(key=lambda t: (ORDER.get(t["kept"], 3), t["recorded"]))      # by role, oldest first within
                sides.append({"side": side, "takes": takes, **({"pinned": pin} if pin and any(t["take"] == pin for t in takes) else {})})
        waiting = sum(1 for _, m in self._manifests(self.root / "incoming") if m.get("record_id") == record_id)
        return 200, {"record_id": record_id, "sides": sides, "waiting": waiting, "grace_days": self.grace_days}

    def _find(self, take):
        if not TAKE.fullmatch(take or ""):
            return None
        for p in (self.root / "masters").glob(f"*/*/take-{take}.json"):
            try:
                return p, json.loads(p.read_text())
            except (OSError, ValueError):
                return None
        return None

    def _changed(self, p, m, **extra):
        return {"take": m["take"], "record_id": m["record_id"], "side": m["side"], **extra}

    # ---------- changes ----------
    def pinTake(self, take, **_):
        """This take is its side's master (the keeper makes it so on its next run)."""
        try:
            with lock(self.root, wait=False):
                hit = self._find(take)
                if hit is None:
                    return err(404, f"no take {take} among the masters (a take waiting for its record can't be chosen yet)")
                p, m = hit
                pin = p.parent / "pin.json"
                tmp = pin.with_suffix(".tmp")
                tmp.write_text(json.dumps({"take": m["take"], "at": _iso(self.clock())}))
                os.replace(tmp, pin)
                return 200, self._changed(p, m, pinned=True, kept=m.get("kept"))
        except Busy:
            return err(409, "the archive keeper is running: try again in a minute")

    def unpinTake(self, take, **_):
        """The keeper chooses the side's master again."""
        try:
            with lock(self.root, wait=False):
                hit = self._find(take)
                if hit is None:
                    return err(404, f"no take {take} among the masters")
                p, m = hit
                if read_pin(p.parent) != m["take"]:
                    return err(409, f"take {take} isn't the one chosen by hand")
                (p.parent / "pin.json").unlink(missing_ok=True)
                return 200, self._changed(p, m, pinned=False, kept=m.get("kept"))
        except Busy:
            return err(409, "the archive keeper is running: try again in a minute")

    def deleteTake(self, take, **_):
        """A spare, deleted now (audio and manifest). The master, a fill and a pinned take are never deleted here."""
        try:
            with lock(self.root, wait=False):
                hit = self._find(take)
                if hit is None:
                    return err(404, f"no take {take} among the masters")
                p, m = hit
                if m.get("kept") != "spare" or read_pin(p.parent) == m["take"]:
                    why = "the side's master" if m.get("kept") == "best" else "kept for songs the master lacks" \
                        if m.get("kept") == "fill" else "chosen by hand" if read_pin(p.parent) == m["take"] else "not ranked yet"
                    return err(409, f"take {take} is {why}: only spares are deleted")
                f = p.with_name(m["audio"]["file"])
                size = m["audio"].get("bytes") or (f.stat().st_size if f.exists() else 0)
                f.unlink(missing_ok=True)
                p.unlink()
                return 200, self._changed(p, m, deleted=True, bytes=size)
        except Busy:
            return err(409, "the archive keeper is running: try again in a minute")

    # ---------- status ----------
    def counts(self):
        if not self.root.is_dir():
            raise FileNotFoundError(2, "no such directory", str(self.root))
        masters = self.root / "masters"
        recs = [d for d in (masters.iterdir() if masters.is_dir() else []) if d.is_dir() and not d.name.startswith(("@", "."))]
        takes = sum(1 for d in recs for _ in d.glob("*/take-*.json"))
        waiting = overlong = 0
        for _, m in self._manifests(self.root / "incoming"):
            waiting += 1
            overlong += bool(m.get("overlong"))
        return len(recs), takes, waiting, overlong


# ---------- HTTP ----------

def routes():
    out = []
    for op in vc.operations():
        if op["component"] != "archive":
            continue
        rx = re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>[^/]+)", re.escape(op["path"]))
        out.append((op["method"], re.compile(f"^{rx}$"), op))
    return out


def component(svc, every_s=60.0, clock=time.monotonic):
    """Status: the archive root readable (red when not: the share is down), with its records, takes and waiting takes;
    yellow while a take the keeper found too long for its side waits for someone to look at it."""
    from needlestack.component import Component
    seen = {"at": None, "v": None}

    def active():
        if seen["at"] is None or clock() - seen["at"] >= every_s:
            try:
                seen["v"] = svc.counts()
            except OSError as e:
                seen["v"] = e
            seen["at"] = clock()
        v = seen["v"]
        if isinstance(v, OSError):
            return "red", f"can't read the archive at {svc.root}: {v.strerror or v}", [("archive", str(svc.root), "red")]
        recs, takes, waiting, overlong = v
        det = [("archive", str(svc.root)), ("records", recs), ("takes", takes),
               ("waiting for their record", waiting - overlong), ("too long for their side", overlong, "yellow" if overlong else None)]
        why = f"{recs} records, {takes} takes" + (f", {waiting - overlong} waiting" if waiting - overlong else "")
        if overlong:
            return "yellow", why + f"; {overlong} take(s) too long for their side, not filed (a set? a skip?)", det
        return "green", why, det
    return Component("archive", active)


def make_handler(svc, token=None, comp=None):
    from http.server import BaseHTTPRequestHandler
    from urllib.parse import parse_qs, unquote, urlsplit
    table = routes()
    comp = comp or component(svc)

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "needlestack-archive/0"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body):
            raw = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)

        def _dispatch(self):
            if comp.answer(self, token):
                return
            u = urlsplit(self.path)
            allowed = []
            for method, rx, op in table:
                m = rx.match(u.path)
                if not m:
                    continue
                allowed.append(method)
                if method == self.command or (method == "GET" and self.command == "HEAD"):
                    return self._run(op, {k: unquote(v) for k, v in m.groupdict().items()}, parse_qs(u.query))
            if allowed:
                return self._send(405, {"error": f"use {', '.join(sorted(set(allowed)))}"})
            return self._send(404, {"error": "no such operation"})

        def _run(self, op, kw, query):
            if op["access"] == "admin":
                auth = self.headers.get("Authorization") or ""
                if not token or not hmac.compare_digest(auth, f"Bearer {token}"):
                    return self._send(401, {"error": "admin token required"})
            if op["id"] == "listTakes":
                kw["record_id"] = (query.get("record_id") or [""])[-1][:300]
            try:
                code, out = getattr(svc, op["id"])(**kw)
            except Exception as e:                        # never leak a traceback; log it
                print(f"{op['id']}: {type(e).__name__}: {e}", flush=True)
                code, out = err(500, "internal error")
            self._send(code, out)

        do_GET = do_HEAD = do_POST = do_DELETE = do_PUT = do_PATCH = _dispatch

    return H


def serve(svc, listen="0.0.0.0:8089", token=None, comp=None):
    from http.server import ThreadingHTTPServer
    host, _, port = listen.rpartition(":")
    srv = ThreadingHTTPServer((host or "0.0.0.0", int(port)), make_handler(svc, token, comp))
    srv.daemon_threads = True
    return srv


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m needlestack.archive.server", description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8089"))
    a = ap.parse_args(argv)
    cfg = vc.load_config(a.config)
    token = os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None
    svc = ArchiveService(cfg)
    srv = serve(svc, a.listen, token)
    print(f"archive on {a.listen}, root {svc.root}, admin {'on' if token else 'OFF (no NEEDLESTACK_ADMIN_TOKEN): reads only'}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
