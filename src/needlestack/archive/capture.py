"""The capture host: the shared input's MP3 encoder (decision 107) and the session tap.

GET /encoded.mp3 (LAN) is the input encoded to MP3 (archive/encoder.py) for the stream component and a few other
readers; `[capture] encode = false` turns it off.

GET /capture.pcm (admin; `[capture] tap = false` turns it off) streams s16le PCM (X-Rate / X-Channels say the format) from the ALSA device the stream encoder
and the archive recorder also read (through `dsnoop`), until the client hangs up. Nothing is stored here, and it is
not Icecast: a listening session never shows up as a listener. One client at a time (409 otherwise).

    python -m needlestack.archive.capture [--config F] [--device turntable] [--listen 0.0.0.0:8084]

Admin token: NEEDLESTACK_ADMIN_TOKEN (none = every request is refused)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import threading
from http.server import ThreadingHTTPServer

from needlestack import httpio

CHUNK = 44100 * 2 * 2 // 4          # 0.25 s of 44.1 kHz stereo s16le


def arecord(device, rate, channels):
    """-> a process whose stdout is raw PCM from `device`."""
    return subprocess.Popen(["arecord", "-q", "-D", device, "-f", "S16_LE", "-r", str(rate), "-c", str(channels),
                             "-t", "raw", "--buffer-time=2000000"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


class Tap:
    def __init__(self, device, rate=44100, channels=2, token=None, source=arecord, log=None, tap=True):
        self.device, self.rate, self.channels, self.token, self.source = device, rate, channels, token, source
        self.tap = tap                                       # [capture] tap: /capture.pcm answers
        self.encoder = None                                  # archive.encoder.Encoder when [capture] encode
        self.log = log or (lambda *a: print(*a, flush=True))
        self.busy = threading.Lock()
        self.client = None              # who has the tap open


def component(tap):
    """Status: green: encoding (and open for a session, or idle); red when the encoder has been down 30 s."""
    from needlestack.component import Component

    def active():
        who = tap.client
        det = [("device", tap.device), ("format", f"s16le {tap.rate} Hz x{tap.channels}")]
        why = f"a session is reading the input ({who})" if who else "idle: no session reading"
        if not tap.tap:
            why = "the session tap is off ([capture] tap = false)"
        det.append(("session tap", "on" if tap.tap else "off ([capture] tap = false)"))
        enc = getattr(tap, "encoder", None)
        if enc is None:
            return "green", why, det + [("encoder", "off ([capture] encode = false)")]
        rows, problem = enc.details()
        if problem:
            return "red", problem, det + rows
        return "green", f"encoding; {why}", det + rows
    return Component("capture", active)


def make_handler(tap: Tap, comp=None):
    comp = comp or component(tap)

    class H(httpio.Handler):
        protocol_version = "HTTP/1.0"                        # its answers are streams: they end when they close
        server_version = "needlestack-capture/0"

        def log_message(self, fmt, *args):
            pass

        def _json(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def do_HEAD(self):
            """Headers only: the encoded stream's, or status's. Never a reader, never the input."""
            if comp.answer(self, tap.token):
                return
            if self.path.split("?")[0] == "/encoded.mp3" and getattr(tap, "encoder", None) is not None:
                httpio.head_only(self, "audio/mpeg")
                return
            self._json(404, {"error": "no such operation"})

        def do_POST(self):
            if not comp.answer(self, tap.token):
                self._json(404, {"error": "no such operation"})

        def do_GET(self):
            if comp.answer(self, tap.token):
                return
            if self.path.split("?")[0] == "/encoded.mp3":
                if getattr(tap, "encoder", None) is None:
                    return self._json(404, {"error": "the encoder is off ([capture] encode = false)"})
                httpio.streaming(self)
                return tap.encoder.serve_reader(self)
            if self.path != "/capture.pcm":
                return self._json(404, {"error": "no such operation"})
            if not tap.tap:
                return self._json(404, {"error": "the session tap is off ([capture] tap = false)"})
            auth = self.headers.get("Authorization") or ""
            if not httpio.bearer_ok(auth, tap.token):
                return self._json(401, {"error": "admin token required"})
            if not tap.busy.acquire(blocking=False):
                return self._json(409, {"error": "a session is already reading the input"})
            p = None
            httpio.streaming(self)
            try:
                p = tap.source(tap.device, tap.rate, tap.channels)
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("X-Format", "s16le")
                self.send_header("X-Rate", str(tap.rate))
                self.send_header("X-Channels", str(tap.channels))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                tap.client = self.client_address[0]
                tap.log(f"capture: session tap open for {tap.client}")
                while True:
                    b = p.stdout.read(CHUNK)
                    if not b:
                        tap.log(f"capture: {tap.device} stopped")
                        break
                    self.wfile.write(b)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass                                   # the session stopped (or the network dropped): the client retries
            finally:
                if p is not None:
                    p.kill()
                    p.wait()
                tap.client = None
                tap.busy.release()
                tap.log("capture: session tap closed")
            self.close_connection = True

    return H


def serve(tap, listen="0.0.0.0:8084"):
    host, _, port = listen.rpartition(":")
    srv = ThreadingHTTPServer((host or "0.0.0.0", int(port)), make_handler(tap))
    srv.daemon_threads = True
    return srv


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m needlestack.archive.capture", description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--device", help="ALSA capture device shared with the recorder (dsnoop); default [capture] device")
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8084"))
    ap.add_argument("--rate", type=int, help="default [capture] sample_rate")
    a = ap.parse_args(argv)
    import needlestack.contracts as vc
    c = vc.load_config(a.config)["capture"]
    device, rate = a.device or c["device"], a.rate or c["sample_rate"]
    token = os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None
    tap = Tap(device, rate, token=token, tap=c["tap"])
    tap.encoder = None
    if c["encode"]:
        from .encoder import Encoder
        tap.encoder = Encoder(device, rate, quality=c["quality"], readers=c["encoded_readers"])
        threading.Thread(target=tap.encoder.loop, daemon=True, name="encoder").start()
    srv = serve(tap, a.listen)
    print(f"capture on {a.listen}, device {device}, encoder {'on' if tap.encoder else 'off'}, "
          f"session tap {'on' if tap.tap else 'off'}, "
          f"admin {'on' if token else 'OFF (no NEEDLESTACK_ADMIN_TOKEN)'}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
