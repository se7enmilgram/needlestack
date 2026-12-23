"""The serial line to the panel: one JSON object per line (contracts/schemas/panel_frame.schema.json).

ESP32 boards wire DTR/RTS to reset (EN) and boot (IO0) through two transistors: RTS without DTR resets the chip. The
link leaves both lines as the OS raises them on open (both asserted = neither pin moves), so restarting the host
doesn't restart the panel. Clearing them one at a time - pyserial's dtr=False then rts=False - is a reset."""
from __future__ import annotations

import glob
import json
import time

MAX_LINE = 1536
# USB-serial bridges seen on panel boards: CH340/CH341 (1a86), CP210x (10c4), FTDI (0403), native USB CDC (303a)
KNOWN = ("1a86", "10c4", "0403", "303a", "CH34", "CP210", "FT232", "Espressif")


def find_port():
    """The first USB serial device that looks like a panel board, or None."""
    for p in sorted(glob.glob("/dev/serial/by-id/*")):
        if any(k.lower() in p.lower() for k in KNOWN):
            return p
    for pat in ("/dev/ttyUSB*", "/dev/ttyACM*", "/dev/cu.usbserial-*", "/dev/cu.usbmodem*"):
        hits = sorted(glob.glob(pat))
        if hits:
            return hits[0]
    return None


def encode(frame):
    line = json.dumps(frame, separators=(",", ":"), ensure_ascii=True).encode() + b"\n"
    if len(line) > MAX_LINE:
        raise ValueError(f"panel frame too long ({len(line)} bytes): {frame.get('t')}")
    return line


class Lines:
    """Splits received bytes into frames; drops non-JSON lines (boot chatter from the chip) and overlong ones."""

    def __init__(self):
        self.buf = b""

    def feed(self, data):
        self.buf += data
        out = []
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            i = line.find(b'{"t"')                # a frame can follow boot chatter on the same line
            line = line[i:].strip() if i >= 0 else b""
            if line.startswith(b"{") and len(line) <= MAX_LINE:
                try:
                    f = json.loads(line)
                except ValueError:
                    continue
                if isinstance(f, dict) and isinstance(f.get("t"), str):
                    out.append(f)
        if len(self.buf) > 4 * MAX_LINE:
            self.buf = b""
        return out


class Link:
    def __init__(self, port="auto", baud=460800, opener=None):
        self.port, self.baud, self._opener = port, baud, opener
        self.ser, self.lines, self.name = None, Lines(), None

    @property
    def up(self):
        return self.ser is not None

    def open(self):
        name = find_port() if self.port == "auto" else self.port
        if not name:
            return False
        try:
            if self._opener:
                self.ser = self._opener(name, self.baud)
            else:
                import serial
                s = serial.Serial()
                s.port, s.baudrate, s.timeout, s.write_timeout = name, self.baud, 0, 2
                s.open()                          # DTR and RTS stay asserted together: no reset
                self.ser = s
        except Exception:
            self.ser = None
            return False
        self.name, self.lines = name, Lines()
        return True

    def close(self):
        try:
            if self.ser:
                self.ser.close()
        finally:
            self.ser = None

    def reset(self):
        """Reboot the board through the USB-serial chip's auto-reset circuit (DTR off, RTS pulsed): EN goes low for
        0.1 s, the ESP32 restarts and says ready again. -> False when there's no board to reset."""
        if not self.ser:
            return False
        try:
            self.ser.dtr = False
            self.ser.rts = True
            time.sleep(0.1)
            self.ser.rts = False
            return True
        except Exception:
            self.close()
            return False

    def send(self, frame):
        if not self.ser:
            return False
        try:
            self.ser.write(encode(frame))
            return True
        except (OSError, Exception) as e:   # unplugged: serial.SerialException is an OSError subclass
            if isinstance(e, ValueError):
                raise
            self.close()
            return False

    def read(self):
        if not self.ser:
            return []
        try:
            n = getattr(self.ser, "in_waiting", 0)
            data = self.ser.read(n or 1) if n or not hasattr(self.ser, "in_waiting") else b""
        except Exception:
            self.close()
            return []
        return self.lines.feed(data) if data else []


def wait_ready(link, timeout=3.0, clock=time.monotonic, sleep=time.sleep):
    link.send({"t": "hello", "v": 1})
    end = clock() + timeout
    while clock() < end:
        for f in link.read():
            if f["t"] == "ready":
                return f
        sleep(0.05)
    return None
