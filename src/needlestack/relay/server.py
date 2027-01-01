"""relay: the stream sent on to another Icecast server while the turntable is live (decision 92).

    python -m needlestack.relay.server --config needlestack.toml [--listen 0.0.0.0:8098] [--data /data/relay]

It watches web-api's ``GET /now``: while ``live`` is true (music, until ``[identifier] idle_s`` of quiet) and the
switch is on, ffmpeg copies the LAN stream (``[relay] upstream``, empty = ``[urls] stream``) to ``[relay] target``,
an ``icecast://user@host:port/mount`` URL whose password is ``[relay] password`` (``env:NAME``: it is a secret). The
song in ``now.playing`` is set as the mount's title. On air = the server took audio (ffmpeg reports bytes sent), not
just "ffmpeg is running". A refused connection (the mount is in use: someone else's live set) isn't retried by starting ffmpeg over and over:
every ``retry_s`` it reads the server's ``/status-json.xsl`` (one small request) and starts ffmpeg only once the mount
is free, so the hand-off happens by itself. A server whose status page can't be read gets ffmpeg itself, with the wait
doubling up to ``MAX_WAIT_S``.

The switch is the component's own (``<data>/switch.json``; off until turned on). Actions: ``on`` and ``off``, each
taking effect within a second. Status: green on air, switched off or waiting for a record; yellow while connecting,
refused, or when web-api can't be read; red when it can't run at all (no target, no password, no ffmpeg)."""
from __future__ import annotations

import argparse
import base64
import collections
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import needlestack.contracts as vc

MAX_WAIT_S = 300          # longest wait between ffmpeg attempts when the server's status page can't tell us
WHY = {"409": "the mount is in use (another source is on it)", "401": "wrong user or password",
       "403": "the server refused this source", "404": "the server has no such mount"}


def target(t, env=None):
    """'icecast://user@host:port/mount' (or env:NAME holding it) -> {host, port, user, mount}; ValueError when it
    isn't one."""
    if (t or "").startswith("env:"):
        name, t = t[4:], (os.environ if env is None else env).get(t[4:], "")
        if not t:
            raise ValueError(f"[relay] target is env:{name}, which isn't set")
    u = urllib.parse.urlsplit(t or "")
    if u.scheme != "icecast" or not u.hostname or not u.path.strip("/"):
        raise ValueError("[relay] target must be icecast://user@host:port/mount")
    if u.password:
        raise ValueError("[relay] target must not carry the password: use [relay] password (env:NAME)")
    return {"host": u.hostname, "port": u.port or 8000, "user": urllib.parse.unquote(u.username or "source"),
            "mount": "/" + u.path.lstrip("/")}


def why(text):
    """ffmpeg's error text -> a reason a person can act on."""
    for code, w in WHY.items():
        if re.search(rf"\b{code}\b", text or ""):
            return w
    lines = [x for x in (text or "").splitlines() if x.strip()]
    return lines[-1][:200] if lines else ""


def upstream(cfg):
    return cfg["relay"]["upstream"] or cfg["urls"]["stream"]


def command(cfg, password):
    """ffmpeg's argv. The password goes in icecast's own -password option, not the URL: ffmpeg prints the output URL
    in its errors (and those are kept for the status). ffmpeg has no way to take it other than argv; ffmpeg joins
    it into an http URL, so it is percent-encoded here."""
    r, t, q = cfg["relay"], target(cfg["relay"]["target"]), urllib.parse.quote
    url = f"icecast://{q(t['user'], safe='')}@{t['host']}:{t['port']}{t['mount']}"
    codec = (["-c:a", "libvorbis", "-b:a", "128k", "-f", "ogg", "-content_type", "application/ogg"] if r["format"] == "ogg"
             else ["-c:a", "copy", "-f", "mp3", "-content_type", "audio/mpeg"])
    return [r["ffmpeg"], "-hide_banner", "-loglevel", "error", "-nostdin", "-progress", "pipe:1", "-stats_period", "1",
            "-user_agent", r["user_agent"], "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
            "-i", upstream(cfg), "-vn", *codec, *(["-legacy_icecast", "1"] if r["legacy"] else []),
            "-ice_name", r["name"], "-password", q(password, safe=""), url]


USERINFO = re.compile(r"(://[^/@\s:]*):[^@\s/]*@")


def scrub(line, password):
    """A line of ffmpeg's output with no credential left in it: any URL's user:password@ loses the password, and the
    password itself (as given and percent-encoded) is blanked wherever it appears."""
    line = USERINFO.sub(r"\1:***@", line)
    for p in {password, urllib.parse.quote(password or "", safe="")} if password else ():
        line = line.replace(p, "***")
    return line


def http_now(web_api, opener=urllib.request.urlopen, timeout=5):
    def fetch():
        with opener(f"{web_api.rstrip('/')}/now", timeout=timeout) as r:
            return json.load(r)
    return fetch


def song(playing):
    """now.playing -> the mount's title ('Artist - Title'), or None."""
    if not playing or not playing.get("title"):
        return None
    return f'{playing["artist"]} - {playing["title"]}' if playing.get("artist") else playing["title"]


class Relay:
    def __init__(self, cfg, data_dir, now_fetch, password=None, popen=subprocess.Popen, clock=time.time,
                 opener=urllib.request.urlopen, log=print, which=shutil.which):
        self.cfg, self.r = cfg, cfg["relay"]
        self.now_fetch, self.password, self.popen, self.clock = now_fetch, password, popen, clock
        self.opener, self.log, self.which = opener, log, which
        self.switch_file = Path(data_dir) / "switch.json"
        self.on = self._load_switch()
        self.live = False               # web-api: the turntable is live
        self.title = None               # what's playing (None = nothing identified)
        self.proc = None
        self.on_air = False
        self.pushed = None              # the title the mount has
        self.title_error = None
        self.fails = 0
        self.retry_at = 0.0
        self.last = ("idle", "", clock())   # (what, why, since)
        self.now_error = None
        self.blind = False              # the server's status page couldn't be read: back off ffmpeg attempts
        self.stderr = collections.deque(maxlen=20)
        self._lock = threading.Lock()
        try:
            self.t = target(self.r["target"])
        except ValueError as e:
            self.t, self.target_error = None, str(e)
        else:
            self.target_error = None

    # ---------- the switch ----------
    def _load_switch(self):
        try:
            return bool(json.loads(self.switch_file.read_text())["on"])
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def set_switch(self, on):
        from needlestack.component import Refused
        if self.ready():
            raise Refused(self.ready())
        if on == self.on:
            raise Refused(f"the relay is already {'on' if on else 'off'}")
        self.switch_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.switch_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"on": on, "at": int(self.clock())}))
        os.replace(tmp, self.switch_file)
        self.on = on
        self.log(f"relay: switched {'on' if on else 'off'}")
        if on:
            return ("Relay on now: it goes on air within a few seconds if a record is playing, otherwise when the next "
                    "one starts.")
        return "Relay off now: it leaves the mount within a second."

    def ready(self):
        """-> None, or why it can't run at all (red)."""
        if not self.r["enabled"]:
            return None
        if self.target_error:
            return self.target_error
        if not self.password:
            return "no password: set [relay] password (env:NAME) and that variable"
        f = self.r["ffmpeg"]
        if not (os.path.sep in f and os.access(f, os.X_OK)) and not self.which(f):
            return f"ffmpeg not found ({f}): use the image's hls target or set [relay] ffmpeg"
        return None

    # ---------- the loop ----------
    def step(self):
        try:
            now = self.now_fetch()
            self.now_error = None
            self.live, self.title = bool(now.get("live")), song(now.get("playing"))
        except Exception as e:                               # keep what it's doing: a web-api restart isn't silence
            self.now_error = f"{type(e).__name__}: {e}"[:200]
        self._reap()
        want = self.r["enabled"] and self.on and self.live and not self.ready()
        if want and self.proc is None and self.clock() >= self.retry_at and self.mount_free():
            self.start()
        elif not want and self.proc is not None:
            self.stop("switched off" if not self.on else "the turntable went quiet")
        if self.on_air and self.title and self.title != self.pushed:
            self.push_title(self.title)

    def run(self, every_s=1.0, stop=None):
        stop = stop or threading.Event()
        while not stop.is_set():
            try:
                self.step()
            except Exception as e:                           # never let one bad step end the relay
                self.log(scrub(f"relay: {type(e).__name__}: {e}", self.password))
            stop.wait(every_s)
        self.stop("stopping")

    def mount_free(self):
        """Before (re)starting ffmpeg after a refusal: is anyone on our mount? A cheap status read instead of an
        ffmpeg that opens the stream only to be turned away. Can't tell = try ffmpeg (backed off in _reap)."""
        if self.fails == 0:
            return True
        m = self.mounts()
        if m is None:
            self.blind = True
            return True
        self.blind = False
        if self.t["mount"] in m:
            self.retry_at = self.clock() + self.r["retry_s"]
            self.last = ("waiting", WHY["409"], self.last[2] if self.last[0] == "waiting" else self.clock())
            return False
        return True

    def start(self):
        self.stderr.clear()
        p = self.popen(command(self.cfg, self.password), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE)
        with self._lock:
            self.proc, self.on_air, self.pushed = p, False, None
        self.last = ("connecting", "", self.clock())
        if self.fails == 0:
            self.log(f"relay: connecting to {self.where()}")
        for pipe, fn in ((getattr(p, "stdout", None), self._progress), (getattr(p, "stderr", None), self._err)):
            if pipe is not None:
                threading.Thread(target=fn, args=(p, pipe), daemon=True).start()
        return p

    def _progress(self, p, pipe):
        for raw in pipe:
            m = re.match(rb"total_size=(\d+)", raw)
            if m and int(m.group(1)) > 0 and p is self.proc and not self.on_air:
                self.went_on_air(p)

    def went_on_air(self, p):
        with self._lock:
            if p is not self.proc:
                return
            self.on_air = True
        self.log(f"relay: on air at {self.where()}" + (f" after {self.fails} refused attempt(s)" if self.fails else ""))
        self.fails = 0
        self.last = ("on air", "", self.clock())

    def _err(self, p, pipe):
        for raw in pipe:
            line = scrub(raw.decode("utf-8", "replace").rstrip(), self.password)
            if line:
                self.stderr.append(line)

    def _reap(self):
        p = self.proc
        if p is None or p.poll() is None:
            return
        reason = why("\n".join(self.stderr)) or f"ffmpeg exited {p.poll()}"
        with self._lock:
            self.proc, self.on_air = None, False
        self.fails += 1
        wait = self.r["retry_s"] if not self.blind else min(MAX_WAIT_S, self.r["retry_s"] * 2 ** (self.fails - 1))
        self.retry_at = self.clock() + wait
        if self.fails == 1 or self.fails % 20 == 0:
            self.log(f"relay: {self.where()} refused or dropped ({reason}); waiting for the mount to be free "
                     f"(attempt {self.fails})")
        self.last = ("refused", reason, self.clock())

    def stop(self, reason):
        with self._lock:
            p, self.proc, self.on_air, self.pushed = self.proc, None, False, None
        if p is not None:
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
            self.log(f"relay: off the mount ({reason})")
        self.fails, self.retry_at = 0, 0.0
        self.last = ("off" if reason == "switched off" else "idle", reason, self.clock())

    def push_title(self, title):
        t = self.t
        q = urllib.parse.urlencode({"mount": t["mount"], "mode": "updinfo", "song": title})
        req = urllib.request.Request(f"http://{t['host']}:{t['port']}/admin/metadata?{q}")
        auth = base64.b64encode(f"{t['user']}:{self.password}".encode()).decode()
        req.add_header("Authorization", "Basic " + auth)
        self.pushed = title                                  # once per song, whatever happens: never hammer it
        try:
            with self.opener(req, timeout=8) as r:
                body = r.read()
            self.title_error = None if (b"successful" in body.lower() or not body) else "the server didn't take it"
        except Exception as e:
            self.title_error = f"{type(e).__name__}: {e}"[:200]
        if self.title_error:
            self.log(f"relay: title not set ({self.title_error})")

    # ---------- status ----------
    def where(self):
        return f"{self.t['host']}:{self.t['port']}{self.t['mount']}" if self.t else "(no target)"

    def mounts(self):
        """Who is on the server's mounts now ({mount: listeners}), for the precedence detail. None = can't tell."""
        try:
            with self.opener(f"http://{self.t['host']}:{self.t['port']}/status-json.xsl", timeout=3) as r:
                src = json.load(r).get("icestats", {}).get("source") or []
        except Exception:
            return None
        src = src if isinstance(src, list) else [src]
        return {"/" + s.get("listenurl", "").split("/", 3)[-1]: s.get("listeners", 0) for s in src}

    def active(self):
        r = self.r
        what, reason, since = self.last
        ago = int(self.clock() - since)
        det = [("target", self.where()), ("switch", "on" if self.on else "off"), ("upstream", upstream(self.cfg)),
               ("turntable", "live" if self.live else "quiet"), ("last", f"{what}{': ' + reason if reason else ''}, {ago}s ago")]
        if self.pushed:
            det.append(("title on the mount", self.pushed, "yellow" if self.title_error else "green"))
        if not r["enabled"]:
            return "green", "off ([relay] enabled = false)", det
        bad = self.ready()
        if bad:
            return "red", bad, det
        if r["precedence"] and self.t:
            m = self.mounts()
            if m is not None:
                p = "/" + r["precedence"].lstrip("/")
                det.append(("precedence", f"{p}: " + (f"live, {m[p]} listening (takes precedence)" if p in m else "nobody on it")))
        if self.now_error:
            return "yellow", f"can't read web-api /now ({self.now_error}): carrying on as it was", det
        if self.on_air:
            return "green", f"on air at {self.where()}" + (f": {self.pushed}" if self.pushed else ""), det
        if not self.on:
            return "green", "switched off", det
        if self.proc is not None:
            return "yellow", f"connecting to {self.where()}", det
        if what in ("refused", "waiting") and self.live:
            how = (f"checking the server every {r['retry_s']}s, on air once the mount is free" if not self.blind
                   else f"trying again (waits up to {MAX_WAIT_S // 60} min) while the turntable is live")
            return "yellow", f"{reason}; {how}", det
        return "green", "on: goes on air when a record plays", det


def component(relay):
    from needlestack.component import Action, Component
    acts = [Action("on", "Turn the relay on now", lambda: relay.set_switch(True),
                   confirm="Turn the relay on? While a record plays, the stream goes to " + relay.where() + "."),
            Action("off", "Turn the relay off now", lambda: relay.set_switch(False))] if relay.r["enabled"] else []
    return Component("relay", relay.active, actions=acts)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Needlestack relay: the stream to another Icecast server while live")
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8098"),
                    help="component status and actions only (LAN)")
    ap.add_argument("--data", default=os.environ.get("NEEDLESTACK_RELAY_DATA", "/data/relay"))
    a = ap.parse_args(argv)
    cfg = vc.load_config(a.config)
    pw = cfg["relay"]["password"]
    pw = os.environ.get(pw[4:], "") if pw.startswith("env:") else pw
    relay = Relay(cfg, a.data, http_now(cfg["urls"]["web_api"]), password=pw or None,
                  log=lambda m: print(m, flush=True))
    from needlestack.component import serve
    srv = serve(component(relay), a.listen, os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None)
    on = cfg["relay"]["enabled"]
    print(f"relay: status on {a.listen}; " + (f"{upstream(cfg)} -> {relay.where()} while live, switch "
                                              f"{'on' if relay.on else 'off'}" if on else "off"), flush=True)
    if on:
        threading.Thread(target=relay.run, daemon=True).start()
    srv.serve_forever()


if __name__ == "__main__":
    main()
