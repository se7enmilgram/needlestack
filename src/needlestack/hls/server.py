"""hls: the stream packaged as HLS (decision 85).

    python -m needlestack.hls.server --config needlestack.toml [--listen 0.0.0.0:8097]

One job: read the LAN stream (``[hls] upstream``, empty = ``[urls] stream``) and keep a rolling HLS playlist and its
segments in ``[hls] dir``. It supervises ffmpeg (audio copied as it comes, never re-encoded), restarts it with backoff
when it exits, restarts it when the playlist goes stale while it is still running (a hung read), and deletes the
segments a previous run left behind. It serves nothing to the internet: the public component serves ``dir`` at
``/hls/*`` (``[public] hls_dir``, read-only), so public stays the only internet-facing component (decision 77).

Status: green while the playlist is fresh (or when ``[hls] enabled`` is false), yellow while waiting for the stream,
red when ffmpeg can't run or ``dir`` can't be written. Actions: ``reconnect`` (stop ffmpeg now; a new one starts within
a second and new segments follow a few seconds later) and ``restart``."""
from __future__ import annotations

import argparse
import collections
import glob
import os
import shutil
import subprocess
import threading
import time

import needlestack.contracts as vc

LEFTOVER_S = 120          # segments older than this at start belong to a previous run
BACKOFF = (1, 2, 4, 8, 15, 30)
STEADY_S = 60             # a run this long resets the backoff


def upstream(cfg):
    return cfg["hls"]["upstream"] or cfg["urls"]["stream"]


def command(cfg):
    """The ffmpeg argv: copy the audio into HLS segments named by epoch, so a restart never reuses a name a cache
    already holds."""
    h = cfg["hls"]
    d = h["dir"]
    return [h["ffmpeg"], "-hide_banner", "-loglevel", "warning", "-nostdin", "-user_agent", h["user_agent"],
            "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_on_network_error", "1",
            "-reconnect_delay_max", "5", "-rw_timeout", str(int(h["read_timeout_s"] * 1_000_000)),
            "-i", upstream(cfg), "-map", "0:a", "-c:a", "copy",
            "-f", "hls", "-hls_time", str(h["segment_s"]), "-hls_list_size", str(h["list_size"]),
            "-hls_delete_threshold", str(h["delete_threshold"]), "-hls_start_number_source", "epoch",
            "-hls_flags", "delete_segments+independent_segments+program_date_time+temp_file+discont_start+omit_endlist",
            "-hls_segment_filename", os.path.join(d, "seg_%d.ts"), os.path.join(d, h["playlist"])]


class Packager:
    def __init__(self, cfg, popen=subprocess.Popen, clock=time.time, sleep=time.sleep, log=print, which=shutil.which):
        self.cfg, self.h = cfg, cfg["hls"]
        self.popen, self.clock, self.sleep, self.log, self.which = popen, clock, sleep, log, which
        self.proc = None
        self.started_at = None          # this ffmpeg's start
        self.restarts = 0
        self.last_exit = None           # (code, at, last stderr line)
        self.error = None               # a reason it can't run at all
        self.stderr = collections.deque(maxlen=20)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._quick = False             # the last stop was asked for (reconnect): no backoff

    # ---------- files ----------
    @property
    def playlist(self):
        return os.path.join(self.h["dir"], self.h["playlist"])

    def playlist_age(self):
        try:
            return max(0.0, self.clock() - os.path.getmtime(self.playlist))
        except OSError:
            return None

    def segments(self):
        return sorted(glob.glob(os.path.join(self.h["dir"], "seg_*.ts")))

    def clean(self):
        """Before a run: drop a previous run's leftovers (old segments, half-written temp files). Returns how many."""
        now, n = self.clock(), 0
        for f in self.segments() + glob.glob(os.path.join(self.h["dir"], "*.tmp")):
            try:
                if f.endswith(".tmp") or now - os.path.getmtime(f) > LEFTOVER_S:
                    os.remove(f)
                    n += 1
            except OSError:
                pass
        return n

    def ready(self):
        """-> None, or why ffmpeg can't run (red)."""
        if not (os.path.sep in self.h["ffmpeg"] and os.access(self.h["ffmpeg"], os.X_OK)) and not self.which(self.h["ffmpeg"]):
            return f"ffmpeg not found ({self.h['ffmpeg']}): use the image's hls target or set [hls] ffmpeg"
        try:
            os.makedirs(self.h["dir"], exist_ok=True)
        except OSError as e:
            return f"can't create {self.h['dir']}: {e.strerror or e}"
        if not os.access(self.h["dir"], os.W_OK):
            return f"{self.h['dir']} isn't writable"
        return None

    # ---------- the ffmpeg it supervises ----------
    def start(self):
        self.clean()
        p = self.popen(command(self.cfg), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        with self._lock:
            self.proc, self.started_at = p, self.clock()
        if getattr(p, "stderr", None) is not None:
            threading.Thread(target=self._read_stderr, args=(p,), daemon=True).start()
        self.log(f"hls: ffmpeg started ({upstream(self.cfg)} -> {self.playlist})")
        return p

    def _read_stderr(self, p):
        for raw in p.stderr:
            line = raw.decode("utf-8", "replace").rstrip()
            if line:
                self.stderr.append(line)
                self.log(f"hls: ffmpeg: {line}")

    def reconnect(self):
        """Stop the running ffmpeg; run() starts the next one at once."""
        with self._lock:
            p = self.proc
        if p is None or p.poll() is not None:
            from needlestack.component import Refused
            raise Refused("ffmpeg isn't running: it starts again by itself")
        p.terminate()
        self._quick = True
        return "Reconnecting now: ffmpeg stopped, a new one starts within a second, new segments a few seconds later."

    def watch(self, p):
        """Wait for this ffmpeg; kill it if the playlist stays stale while it runs (a read hung past its timeout)."""
        stale = self.h["stale_s"]
        while not self._stop.is_set():
            try:
                return p.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
            ran = self.clock() - self.started_at
            age = self.playlist_age()
            if ran > stale * 3 and (age is None or age > stale * 3):
                self.log(f"hls: no new segment for {stale * 3}s: restarting ffmpeg")
                p.kill()
        p.terminate()
        return p.wait()

    def run(self):
        """Forever (until stop()): start ffmpeg, wait, back off, again."""
        tries = 0
        while not self._stop.is_set():
            self.error = self.ready()
            if self.error:
                self.log(f"hls: {self.error}")
                self.sleep(30)
                continue
            self._quick = False
            try:
                p = self.start()
            except OSError as e:
                self.error = f"ffmpeg can't start: {e}"
                self.sleep(30)
                continue
            code = self.watch(p)
            ran = self.clock() - self.started_at
            with self._lock:
                self.proc = None
                self.last_exit = (code, self.clock(), self.stderr[-1] if self.stderr else "")
            if self._stop.is_set():
                return
            self.restarts += 1
            tries = 0 if ran >= STEADY_S or self._quick else tries + 1
            wait = 0 if self._quick else BACKOFF[min(tries, len(BACKOFF)) - 1] if tries else 1
            self.log(f"hls: ffmpeg exited {code} after {int(ran)}s; again in {wait}s")
            self.sleep(wait)

    def stop(self):
        self._stop.set()
        with self._lock:
            p = self.proc
        if p is not None and p.poll() is None:
            p.terminate()

    # ---------- status ----------
    def active(self):
        h = self.h
        age = self.playlist_age()
        det = [("upstream", upstream(self.cfg)), ("dir", h["dir"]), ("segments", len(self.segments())),
               ("playlist age", "none" if age is None else f"{int(age)}s",
                "green" if age is not None and age <= h["stale_s"] else "yellow"),
               ("ffmpeg restarts", self.restarts)]
        if self.last_exit:
            det.append(("last exit", f"{self.last_exit[0]}: {self.last_exit[2] or 'no message'}"[:200]))
        if not h["enabled"]:
            return "green", "off ([hls] enabled = false)", det
        if self.error:
            return "red", self.error, det
        running = self.proc is not None and self.proc.poll() is None
        if age is not None and age <= h["stale_s"]:
            return "green", f"packaging: playlist {int(age)}s old, {len(self.segments())} segments", det
        if running:
            return "yellow", f"waiting for the stream at {upstream(self.cfg)}", det
        last = f" (last: {self.last_exit[2]})" if self.last_exit and self.last_exit[2] else ""
        return "yellow", f"ffmpeg not running: starting again{last}"[:300], det


def component(pk):
    from needlestack.component import Action, Component
    acts = [Action("reconnect", "Reconnect to the stream now", pk.reconnect,
                   confirm="Reconnect now? Players may stall for a few seconds.")] if pk.h["enabled"] else []
    return Component("hls", pk.active, actions=acts)


def main():
    ap = argparse.ArgumentParser(description="Needlestack hls: the stream as HLS segments for the public component")
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8097"),
                    help="component status and actions only (LAN)")
    a = ap.parse_args()
    cfg = vc.load_config(a.config)
    pk = Packager(cfg, log=lambda m: print(m, flush=True))
    from needlestack.component import serve
    srv = serve(component(pk), a.listen, os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None)
    print(f"hls: status on {a.listen}; {'packaging ' + upstream(cfg) + ' into ' + cfg['hls']['dir'] if cfg['hls']['enabled'] else 'off'}",
          flush=True)
    if cfg["hls"]["enabled"]:
        threading.Thread(target=pk.run, daemon=True).start()
    srv.serve_forever()


if __name__ == "__main__":
    main()
