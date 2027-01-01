"""Capture's encoder (decision 107): the shared input as MP3, for the stream component and a few other LAN readers.

arecord reads `[capture] device` (the dsnoop share: the recorder and a session read it too) and ffmpeg encodes it with
LAME at `[capture] quality` (0 = VBR V0, the top of VBR, what darkice's `quality = 1.0` made). Its output goes to a
fan-out hub (stream/fanout.py): `GET /encoded.mp3` on capture serves it to at most `encoded_readers` readers, each
dropped if it falls behind. If either process dies it starts again, waiting 1 s, doubling up to 30 s (back to 1 s
after a minute of running)."""
from __future__ import annotations

import subprocess
import threading
import time

from needlestack.stream.fanout import Hub

CHUNK = 4096
MAX_WAIT_S = 30


def commands(device, rate, channels=2, quality=0):
    rec = ["arecord", "-q", "-D", device, "-f", "S16_LE", "-r", str(rate), "-c", str(channels), "-t", "raw",
           "--buffer-time=500000"]
    enc = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "s16le", "-ar", str(rate), "-ac", str(channels),
           "-i", "-", "-c:a", "libmp3lame", "-q:a", str(quality), "-f", "mp3", "-flush_packets", "1", "-"]
    return rec, enc


class Encoder:
    def __init__(self, device, rate=44100, channels=2, quality=0, readers=4, popen=subprocess.Popen, clock=time.time,
                 log=None):
        self.device, self.rate, self.channels, self.quality = device, rate, channels, quality
        self.hub = Hub(burst_s=1.0, max_lag_s=10.0, max_readers=readers, rate_guess_bps=32_000)
        self.popen, self.clock = popen, clock
        self.log = log or (lambda m: print(m, flush=True))
        self.running_since, self.down_since, self.error = None, clock(), "not started yet"
        self.restarts = 0
        self.stop = threading.Event()

    def run_once(self):
        """One arecord | ffmpeg run, until it ends. -> seconds it ran."""
        rec_cmd, enc_cmd = commands(self.device, self.rate, self.channels, self.quality)
        rec = enc = None
        t0 = self.clock()
        try:
            rec = self.popen(rec_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            enc = self.popen(enc_cmd, stdin=rec.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            rec.stdout.close()                                   # ffmpeg holds it now: arecord sees SIGPIPE if ffmpeg dies
            got = False
            while not self.stop.is_set():
                b = enc.stdout.read1(CHUNK) if hasattr(enc.stdout, "read1") else enc.stdout.read(CHUNK)
                if not b:
                    break
                if not got:
                    got, self.running_since, self.down_since, self.error = True, self.clock(), None, None
                    self.log(f"capture: encoding {self.device} to MP3 (LAME -q:a {self.quality})")
                self.hub.publish(b)
            why = None
        except OSError as e:
            why = f"{type(e).__name__}: {e}"
        finally:
            for p in (enc, rec):
                if p is not None:
                    try:
                        p.kill()
                        p.wait(5)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
        why = why or _tail(enc) or _tail(rec) or "the encoder stopped"      # read once both are gone: never blocks
        if not self.stop.is_set():
            if self.down_since is None:
                self.down_since = self.clock()
                self.log(f"capture: encoder stopped: {why}")
            self.error, self.running_since = why[:300], None
        return self.clock() - t0

    def loop(self, sleep=None):
        sleep = sleep or self.stop.wait
        wait = 1
        while not self.stop.is_set():
            ran = self.run_once()
            if self.stop.is_set():
                return
            self.restarts += 1
            wait = 1 if ran > 60 else min(wait * 2, MAX_WAIT_S)
            sleep(wait)

    def details(self):
        """(rows, problem or None) for capture's status."""
        rs = self.hub.list()
        rows = [("encoder", f"MP3, LAME -q:a {self.quality} (VBR)")]
        if self.down_since is None:
            rows += [("encoding since", time.strftime("%Y-%m-%d %H:%M", time.localtime(self.running_since))),
                     ("encoded rate", f"{self.hub.rate_bps() * 8 / 1000:.0f} kbit/s")]
        rows += [("encoded readers", f"{len(rs)}: " + ", ".join(r["agent"] or "?" for r in rs) if rs else "0"),
                 ("encoder restarts", self.restarts)]
        if self.down_since is not None and self.clock() - self.down_since > 30:
            rows.append(("encoder", f"not running for {int(self.clock() - self.down_since)} s: {self.error}", "red"))
            return rows, f"the encoder isn't running: {self.error}"
        return rows, None

    def serve_reader(self, h):
        """GET /encoded.mp3: the encoded stream to one reader, until it hangs up or falls behind."""
        from needlestack.stream.fanout import Dropped, Full
        try:
            r = self.hub.add(h.headers.get("User-Agent") or "", h.client_address[0] in ("127.0.0.1", "::1"))
        except Full as e:
            return h._json(503, {"error": str(e)})
        try:
            h.send_response(200)
            h.send_header("Content-Type", "audio/mpeg")
            h.send_header("Cache-Control", "no-store")
            h.send_header("Connection", "close")
            h.end_headers()
            h.close_connection = True
            while True:
                b = r.get(timeout=30)
                if b is not None:
                    h.wfile.write(b)
        except (OSError, Dropped):
            pass
        finally:
            self.hub.remove(r)


def _tail(p):
    try:
        return (p.stderr.read() or b"").decode(errors="replace").strip()[-200:] if p and p.stderr else ""
    except (OSError, ValueError):
        return ""
