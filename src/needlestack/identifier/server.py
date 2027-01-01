"""The identifier component: the live loop on an audio source, plus its operations (getState, announce) and status.

    python -m needlestack.identifier.server --config needlestack.toml [--listen 0.0.0.0:8082]

Audio (``[identifier] audio``): ``stream`` reads the local Icecast stream (``urls.stream``);
``device`` reads an ALSA device (``[capture] device``, e.g. a dsnoop tap shared with the encoder and the recorder).
Either way ffmpeg turns it into 16 kHz mono. ``mode = "staging"`` runs a second identifier beside the live one, for comparison: lookups
only, events to ``<data>/staging-events.jsonl`` (decision 68; compare with ``needlestack.identifier.compare``). NEEDLESTACK_ADMIN_TOKEN: storing plays, sending events,
``announce``.
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import needlestack.contracts as vc
from needlestack.procs import Drain, Watchdog

from . import engine as engine_mod
from . import recognizers as recognizers_mod
from .live import CHUNK_BYTES, RATE, Live
from .outbox import JsonlFeed, Outbox
from .printsclient import HttpPrints
from .titles import artist_key, key

CATALOG_TTL_S = 600
MAX_JSON = 64 * 1024
BACKLOG = 50


class CatalogCache:
    """catalog.json from the catalog component, refreshed every CATALOG_TTL_S; the last good copy while it's
    unreachable; None before the first good fetch (the loop then treats every song as owned)."""

    def __init__(self, base, ttl=CATALOG_TTL_S, fetch=None, clock=time.monotonic):
        self.base, self.ttl, self.clock = base.rstrip("/"), ttl, clock
        self.fetch = fetch or self._http
        self.albums, self.at, self.error = None, None, None
        self.lock = threading.Lock()

    def _http(self):
        import urllib.request
        with urllib.request.urlopen(self.base + "/catalog.json", timeout=15) as r:
            return json.load(r)

    def __call__(self):
        with self.lock:
            if self.at is None or self.clock() - self.at >= self.ttl:
                self.at = self.clock()
                try:
                    self.albums, self.error = list(self.fetch().get("albums") or []), None
                except Exception as e:
                    self.error = f"{type(e).__name__}: {e}"[:200]
            return self.albums


def resolve(choice, albums):
    """record_choice -> (record_ref, None) or (None, (status, error))."""
    side = choice.get("side")
    if "ref" in choice:
        return None, (422, "announce takes a catalog record (record_id, or artist + title): add the record first")
    if "record_id" in choice:
        rid = choice["record_id"]
        if albums is None:
            return {"record_id": rid, **({"side": side} if side else {})}, None
        rec = next((a for a in albums if str(a.get("id")) == rid), None)
        if rec is None:
            return None, (404, f"no record {rid} in the catalog")
    else:
        a, t = artist_key(choice["artist"]), key(choice["title"])
        rec = next((r for r in albums or [] if key(r.get("title")) == t and a in key(r.get("artist"))), None)
        if rec is None:
            return None, (404, f"no record {choice['artist']} - {choice['title']} in the catalog: add it first")
    ref = {"record_id": str(rec["id"])}
    for k in ("artist", "title"):
        if rec.get(k):
            ref[k] = rec[k]
    if side:
        ref["side"] = side
    return ref, None


def audio_cmd(cfg):
    ic = cfg["identifier"]
    out = ["-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]
    if ic["audio"] == "device":
        return ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "alsa", "-ar", str(cfg["capture"]["sample_rate"]),
                "-i", cfg["capture"]["device"], *out]
    return ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", cfg["urls"]["stream"], *out]


class AudioLoop:
    """ffmpeg -> 0.5 s chunks -> live.feed, reconnecting after 5 s when the source ends or sends nothing for
    read_timeout_s (ffmpeg is killed). Its stderr is read as it comes, so a chatty ffmpeg never blocks."""

    def __init__(self, live, cmd, log=print, popen=subprocess.Popen, sleep=time.sleep, read_timeout_s=30):
        self.live, self.cmd, self.log, self.popen, self.sleep = live, cmd, log, popen, sleep
        self.read_timeout_s = read_timeout_s
        self.connected, self.last_chunk, self.error, self.proc = False, None, None, None
        self.stopping = False

    def run(self):
        while not self.stopping:
            try:
                self.proc = p = self.popen(self.cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            except OSError as e:
                self.error = f"can't start ffmpeg: {e}"
                self.log(f"identifier: {self.error}")
                self.sleep(30)
                continue
            err, dog = Drain(p.stderr, name="identifier-ffmpeg-stderr"), Watchdog(self.read_timeout_s, p.kill)
            self.connected = True
            while (chunk := p.stdout.read(CHUNK_BYTES)) and len(chunk) == CHUNK_BYTES:
                dog.poke()
                self.last_chunk = time.monotonic()
                self.error = None
                self.live.feed(chunk)
            self.connected = False
            dog.close()
            p.kill()
            p.wait()
            last = err.tail()
            why = f"no audio for {self.read_timeout_s:g} s" if dog.fired else "audio source ended"
            self.error = f"{why}{': ' + last[:160] if last else ''}"
            if not self.stopping:
                self.log(f"identifier: {self.error}; reconnecting in 5 s")
                self.sleep(5)

    def stop(self):
        self.stopping = True
        if self.proc:
            self.proc.kill()


def component(live, audio=None, catalog=None, clock=time.monotonic):
    """green: listening (a play / between records). yellow: the catalog can't be read, events pile up, or the store
    answered with errors recently. red: no audio for 30 s. Staging mode says so in its reason."""
    from needlestack.component import Component

    def active():
        st = live.state()
        mode = "staging: lookups only, nothing stored" if live.mode == "staging" else "live"
        det = [("mode", mode), ("level", f"{st['level_db']:.1f} dBFS"), ("music level", f"{st['music_db']:.1f} dBFS"),
               ("noise floor", f"{st['floor_db']:.1f} dBFS"),
               ("recognizers", ", ".join(r.name for r in live.recognizers) or "none (local only)"),
               ("library", "has labelled plays" if live.fp_ready else "empty: first plays wait to be labelled")]
        waiting = st["outbox"]
        det.append(("events waiting for web-api", waiting, "yellow" if waiting >= BACKLOG else "green"))
        if live.cfg["traces"]:
            sc = live.trace_scan or {}
            det.append(("print traces", f"on: {live.traces_dir()}"))
            at = f"{sc['at'][11:19]} UTC" if sc.get("at") else ""
            if sc.get("running"):
                det.append(("last trace scan", f"running since {at}"))
            elif sc.get("error"):
                det.append(("last trace scan", f"{at}: {sc['error'][:120]}", "yellow"))
            elif sc:
                det.append(("last trace scan", f"{at}: {sc['repaired']} closed, {sc['unreadable']} unreadable, "
                            f"{sc['skipped']} open", "yellow" if sc["unreadable"] else "green"))
        else:
            det.append(("print traces", "off"))
        recent = [m for t, m in live.errors if time.time() - t < 600]
        if recent:
            det.append(("last error", recent[-1][:160], "yellow"))
        if audio is not None and (not audio.connected or (audio.last_chunk and clock() - audio.last_chunk > 30)):
            return "red", f"no audio ({audio.error or 'connecting'})", det
        if catalog is not None and catalog.error:
            return "yellow", f"the catalog can't be read ({catalog.error})", det
        if waiting >= BACKLOG:
            return "yellow", f"{waiting} events waiting for web-api", det
        if recent:
            return "yellow", f"errors in the last 10 minutes: {recent[-1][:120]}", det
        what = f"play {st['play_id']}, track {st['track_index'] + 1}" if st.get("play_id") else \
            ("a play is starting" if st["playing"] else "between records")
        return "green", f"{what} ({'staging' if live.mode == 'staging' else 'listening'})", det
    def scan_traces():
        from needlestack.component import Refused
        if not live.cfg["traces"]:
            raise Refused("print traces are off ([identifier] traces)")
        sc = live.scan_traces(wait=20) or {}
        if sc.get("running"):
            return "Scanning print traces: still running (a slow share); the card shows the result when it's done."
        if sc.get("error"):
            return f"The scan couldn't read {sc['dir']}: {sc['error']}"
        return (f"Scanned {sc['dir']}: {sc['repaired']} cut-short trace(s) closed ({sc['windows']} windows kept), "
                f"{sc['unreadable']} unreadable, {sc['skipped']} still being written.")
    from needlestack.component import Action
    acts = [Action("scan-traces", "Scan print traces", scan_traces)] if live.cfg["traces"] else []
    return Component("identifier", active, actions=acts)


def make_handler(live, token=None, comp=None, catalog=None):
    comp = comp or component(live)

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "needlestack-identifier/0"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body):
            data = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _dispatch(self):
            if comp.answer(self, token):
                return
            path = urlsplit(self.path).path
            n = int(self.headers.get("Content-Length") or 0)
            if path == "/health":
                return self._send(200, {"ok": True})
            if path == "/state":
                if self.command not in ("GET", "HEAD"):
                    return self._send(405, {"error": "use GET"})
                return self._send(200, live.state())
            if path == "/announce":
                if self.command != "POST":
                    return self._send(405, {"error": "use POST"})
                auth = self.headers.get("Authorization") or ""
                if not token or not hmac.compare_digest(auth, f"Bearer {token}"):
                    return self._send(401, {"error": "admin token required"})
                if n > MAX_JSON:
                    return self._send(413, {"error": "body too large"})
                try:
                    body = json.loads(self.rfile.read(n) or b"null")
                except ValueError:
                    return self._send(400, {"error": "body is not JSON"})
                errs = vc.errors("api#/$defs/record_choice", body)
                if errs:
                    return self._send(422, {"error": "request doesn't match the contract", "details": errs[:10]})
                ref, bad = resolve(body, catalog() if catalog else None)
                if bad:
                    return self._send(bad[0], {"error": bad[1]})
                return self._send(200, {"accepted": True, "play_id": live.announce(ref), "record": ref})
            return self._send(404, {"error": "no such operation"})

        do_GET = do_HEAD = do_POST = _dispatch

    return H


def serve(live, listen, token=None, comp=None, catalog=None):
    host, _, port = listen.rpartition(":")
    srv = ThreadingHTTPServer((host or "0.0.0.0", int(port)), make_handler(live, token, comp, catalog))
    srv.daemon_threads = True
    return srv


def http_sender(web_api, token):
    import urllib.request

    def send(ev):
        req = urllib.request.Request(web_api.rstrip("/") + "/events", data=json.dumps(ev).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=10) as r:
            if r.status != 202:
                raise RuntimeError(f"web-api answered {r.status}")
    return send


def build(cfg, token=None, log=None):
    """-> (live, catalog cache) from config (no audio yet)."""
    ic = cfg["identifier"]
    log = log or (lambda *a: print(*a, flush=True))
    data = Path(ic["data"])
    data.mkdir(parents=True, exist_ok=True)
    make, ref = engine_mod.factory(cfg)
    catalog = CatalogCache(cfg["urls"]["catalog"])
    prints = HttpPrints(cfg["urls"]["prints"], token)
    if ic["mode"] == "staging":
        feed = JsonlFeed(data / "staging-events.jsonl", log=log)
    else:
        feed = Outbox(data / "outbox.sqlite3", send=http_sender(cfg["urls"]["web_api"], token) if token else None,
                      max_n=ic["outbox_max"], log=log)
    rz = recognizers_mod.load(ic["recognizers"], cfg)
    live = Live(catalog=catalog, engine=make, engine_ref=ref, feed=feed, prints=prints, recognizers=rz, cfg=ic,
                mode=ic["mode"], side_state=ic["side_state"] or None, data_dir=data, log=log)
    return live, catalog


def main(argv=None):
    ap = argparse.ArgumentParser(description="Needlestack identifier")
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN"))
    a = ap.parse_args(argv)
    cfg = vc.load_config(a.config)
    token = os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None
    if not token and cfg["identifier"]["mode"] == "live":
        print("identifier: no NEEDLESTACK_ADMIN_TOKEN: plays can't be stored and events can't be sent", file=sys.stderr)
    live, catalog = build(cfg, token)
    audio = AudioLoop(live, audio_cmd(cfg), log=live.log)

    def background():
        while True:
            try:
                live.flush()
            except Exception as e:
                live.log(f"identifier: background: {type(e).__name__}: {e}")
            time.sleep(2)
    threading.Thread(target=background, daemon=True, name="flush").start()
    live.scan_traces()             # traces a crash or restart cut short (background: the share may be slow)

    def stop(signum, frame):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    listen = a.listen or cfg["identifier"]["listen"]
    srv = serve(live, listen, token, component(live, audio, catalog), catalog)
    threading.Thread(target=srv.serve_forever, daemon=True, name="http").start()
    live.log(f"identifier on {listen} ({cfg['identifier']['mode']}), audio from "
             f"{cfg['identifier']['audio']}, recognizers: {', '.join(cfg['identifier']['recognizers']) or 'none'}")
    try:
        audio.run()
    finally:
        audio.stop()
        live.suspend()
        live.flush()


if __name__ == "__main__":
    sys.exit(main())
