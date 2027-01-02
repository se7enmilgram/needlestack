"""Setup for the capture side (archive/setup.toml): the audio input menu and a level test."""
from __future__ import annotations

import array
import math
import re
import subprocess
import sys
import tempfile
import wave
import zlib
from pathlib import Path

from needlestack import setup as S
from needlestack.setup import SetupCheckFailed

CARD = re.compile(r"^card (\d+): (\S+) \[(.*?)\], device (\d+): (.*?) \[(.*?)\]")


def audio_devices(arecord_l):
    """`arecord -l` -> [{"device": "plughw:CARD=Device,DEV=0", "card": "Device", "name": ..., "usb": bool}], USB first.
    plughw (not hw) so ALSA converts the rate/format for us; CARD=<id> survives cards being renumbered at boot."""
    out = []
    for line in arecord_l.splitlines():
        m = CARD.match(line.strip())
        if m:
            num, cid, cname, dev, dname, dlong = m.groups()
            out.append({"device": f"plughw:CARD={cid},DEV={dev}", "card": cid, "number": int(num),
                        "name": f"{cname} - {dlong}" if dlong and dlong != cname else cname,
                        "usb": "usb" in f"{cname} {dname} {dlong}".lower()})
    return sorted(out, key=lambda d: (not d["usb"], d["number"]))


def _arecord_l():
    try:
        return subprocess.run(["arecord", "-l"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def inputs(ctx, listing=None):
    """The device menu: capture inputs, USB first. An input configured by hand (an ALSA alias) stays offered."""
    devs = audio_devices(_arecord_l() if listing is None else listing)
    opts = [{"value": d["device"], "label": d["name"] + ("  USB" if d["usb"] else "")} for d in devs]
    cur = ctx.get("capture.device")
    if devs and cur and cur not in {o["value"] for o in opts}:
        opts.append({"value": cur, "label": "the input set now (an ALSA name of yours)"})
    return opts


def level(path):
    """Peak and RMS (dBFS) of a 16-bit WAV, and what they mean for a turntable input."""
    with wave.open(str(path)) as w:
        if w.getsampwidth() != 2:
            raise ValueError("expected 16-bit audio")
        a = array.array("h", w.readframes(w.getnframes()))
    if sys.byteorder == "big":
        a.byteswap()
    if not a:
        return {"peak_db": -120.0, "rms_db": -120.0, "verdict": "silent", "advice": "nothing was recorded"}
    peak = max(abs(x) for x in a) / 32768
    rms = math.sqrt(sum(x * x for x in a) / len(a)) / 32768
    db = lambda v: round(20 * math.log10(v), 1) if v > 0 else -120.0
    p, r = db(peak), db(rms)
    if p > -0.5:
        v, adv = "clipping", "too loud: turn the input gain down (alsamixer, or the interface's knob) and test again"
    elif r < -55:
        v, adv = "silent", "no signal: is a record playing, the right input chosen, the gain up (alsamixer, F4 for capture)?"
    elif r < -35:
        v, adv = "quiet", "very quiet: raise the input gain if you can; quiet passages may be taken for gaps between tracks"
    else:
        v, adv = "ok", "good level"
    return {"peak_db": p, "rms_db": r, "verdict": v, "advice": adv}


def level_test(ctx, seconds=5):
    """Record a few seconds from the chosen input and say what the level means."""
    dev, rate = ctx.get("capture.device"), ctx.get("capture.sample_rate")
    raw = getattr(ctx, "pending", {}).get(dev)         # the shared name isn't in /etc/asound.conf until the end
    if getattr(ctx, "dry", False):
        return f"[dry-run] not recording from {raw or dev}: run setup without --dry-run to test the level"
    if raw:
        ctx.note(f"{dev} is shared once /etc/asound.conf is installed (at the end): testing the card itself")
        dev = raw
    with tempfile.TemporaryDirectory() as d:
        wav = Path(d) / "level.wav"
        ctx.note(f"recording {seconds} seconds from {dev} ...")
        try:
            r = subprocess.run(["arecord", "-q", "-D", dev, "-f", "S16_LE", "-r", str(rate), "-c", "2", "-d",
                                str(seconds), str(wav)], capture_output=True, text=True, timeout=seconds + 15)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise SetupCheckFailed(f"couldn't run arecord ({e})")
        if r.returncode or not wav.exists():
            raise SetupCheckFailed(f"couldn't record from {dev} (busy? try: arecord -D {dev} -d 3 /tmp/t.wav)")
        x = level(wav)
    return f"peak {x['peak_db']} dBFS, average {x['rms_db']} dBFS: {x['advice']}"


def encode_suggest(ctx):
    """Encode for the stream component when it runs here, or may run on another machine of the install; a single
    machine without it has nothing to encode for."""
    return "stream" in ctx.here or ctx.role != "single"


def tap_suggest(ctx):
    """The session tap when sessions runs here, or may run on another machine of the install (it reads the tap over
    the LAN); a single machine without sessions has no reader for it."""
    return "sessions" in ctx.here or ctx.role != "single"


def sessions_ready(ctx):
    """Sessions record from capture's tap: with capture on this machine, the tap must be on."""
    if "capture" not in ctx.here or ctx.get("capture.tap"):
        return None
    return ("not started: capture's session tap is off ([capture] tap = false). Run `needlestack setup capture` and "
            "answer yes to listening sessions")


def side_state(ctx):
    """Where the identifier writes its side state for the recorder: <data>/side.json."""
    return str(ctx.paths.data / "side.json")


SHARED = "turntable"                                      # the shared device's name (and the recorder's default)
ASOUND = "/etc/asound.conf"
RATES = (48000, 44100)                                    # [capture] sample_rate's choices, the one preferred first
FORMATS = ("S16_LE", "S24_3LE", "S24_LE", "S32_LE")       # dsnoop's format: what everything reads, else the card's


def hw_params(text):
    """`arecord --dump-hw-params` -> {"formats": [...], "rates": (lo, hi), "channels": (lo, hi)} (None: not listed).
    ALSA prints one value (48000), a list (S16_LE S24_3LE) or an interval ([44100 48000], open ends as ( and ))."""
    def interval(v):
        m = re.fullmatch(r"([\[(])\s*(\d+)\s+(\d+)\s*([\])])", v)
        if m:
            lo, hi = int(m.group(2)) + (m.group(1) == "("), int(m.group(3)) - (m.group(4) == ")")
            return (lo, hi)
        return (int(v), int(v)) if v.isdigit() else None
    out = {"formats": None, "rates": None, "channels": None}
    for line in text.splitlines():
        k, _, v = line.partition(":")
        k, v = k.strip(), v.strip()
        if k == "FORMAT":
            out["formats"] = v.split()
        elif k == "RATE":
            out["rates"] = interval(v)
        elif k == "CHANNELS":
            out["channels"] = interval(v)
    return out


def _dump_hw_params(hw):
    """What the card itself takes (it opens the card for a moment: busy while something else holds it)."""
    try:
        r = subprocess.run(["arecord", "-D", hw, "--dump-hw-params", "-d", "1", "/dev/null"], capture_output=True,
                           text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stderr + r.stdout


def _within(v, iv):
    return iv is not None and iv[0] <= v <= iv[1]


def card_format(hw, prefer=None, dump=None):
    """-> (format, rate, channels, note): what the dsnoop over `hw` runs at. The rate: `prefer` (the one set now) if
    the card takes it, else 48000, else 44100, else the card's nearest; S16_LE if it takes it; 2 channels if it can.
    When the card can't be asked (busy, no arecord): S16_LE, stereo, `prefer` or 48000, and the note says so."""
    p = hw_params((dump or _dump_hw_params)(hw))
    if not p["rates"]:
        rate = prefer or RATES[0]
        return "S16_LE", rate, 2, (f"couldn't read what {hw} takes (busy? unplugged?): assuming S16_LE stereo at "
                                   f"{rate} Hz. If it's wrong, run `needlestack setup capture` again while nothing uses it")
    rates = p["rates"]
    rate = next((r for r in ((prefer,) if prefer else ()) + RATES if _within(r, rates)), None)
    if rate is None:
        rate = min(max(RATES[0], rates[0]), rates[1])
    fmts = p["formats"] or ["S16_LE"]
    fmt = next((f for f in FORMATS if f in fmts), fmts[0])
    ch = p["channels"] or (2, 2)
    channels = 2 if _within(2, ch) else (ch[0] if ch[0] > 2 else ch[1])
    return fmt, rate, channels, None


def asound_conf(device, rate, name=SHARED, fmt="S16_LE", channels=2):
    """/etc/asound.conf sharing `device` (plughw:CARD=X,DEV=N from the menu): dsnoop over the card at the card's own
    format, rate and channels (dsnoop converts nothing), `plug` on top (which converts for each reader), `name`. The
    ipc_key follows the card and its format, so a stale share of another format is never joined."""
    hw = device.replace("plughw:", "hw:", 1)
    key = 0x4E530000 | (zlib.crc32(f"{hw} {fmt} {rate} {channels}".encode()) & 0xFFFF)
    return f"""# Written by `needlestack setup` (decision 108): the input shared, so capture's encoder, the recorder and a
# listening session can all read it at once. [capture] device = "{name}".
pcm.{name}_snoop {{
    type dsnoop
    ipc_key {key}
    ipc_perm 0666
    slave {{
        pcm "{hw}"
        format {fmt}
        rate {rate}
        channels {channels}
        period_size 1024
        buffer_size 32768
    }}
}}
pcm.{name} {{
    type plug
    slave.pcm "{name}_snoop"
}}
"""


def share(value, ctx, dump=None):
    """A sound card picked from the menu is shared through dsnoop (capture, the recorder and a session read it at
    once), and [capture] device becomes the shared name. [capture] sample_rate follows the card (what it takes: 48000
    or 44100, the one set before if it still takes that). A name typed by hand is taken as it is."""
    if not value.startswith(("plughw:", "hw:")):
        return None
    if ctx is None:
        return None
    cfg = getattr(ctx, "cfg", None)
    prefer = ctx.get("capture.sample_rate") if cfg is None or cfg.has("capture.sample_rate") else None
    fmt, native, channels, warn = card_format(value.replace("plughw:", "hw:", 1), prefer, dump)
    if warn:
        ctx.note(warn)
    rate = native if native in RATES else RATES[0]      # a card at neither: plug converts from its own
    if cfg is not None and cfg.set("capture.sample_rate", rate, keep=True):
        ctx.note(f"[capture] sample_rate = {rate} (what {value} takes)")
    asound = str(ctx.paths.asound)
    text = asound_conf(value, native, fmt=fmt, channels=channels)
    have = Path(asound).read_text() if Path(asound).exists() else None
    if have == text:
        return S.Answer(SHARED, f"{asound} already shares {value} as {SHARED}")
    if have is not None:
        ctx.note(f"{asound} exists now; it would be kept beside it (.before-needlestack-<date>) and replaced by:")
    for line in text.splitlines()[:3]:
        ctx.note(f"  {line}")
    if not ctx.io.yesno("capture.share", f"Share {value} as {SHARED!r} (writes {asound})?", have is None):
        return None                                        # keep the card itself: only one reader at a time
    ctx.system_file("asound.conf", text, asound)
    if isinstance(getattr(ctx, "pending", None), dict):
        ctx.pending[SHARED] = value                    # the level test reads the card until it's installed
    return S.Answer(SHARED, f"[capture] device = {SHARED!r}: {value} shared through dsnoop ({asound} is written with the units)")


def archive_root(value, ctx=None):
    """The archive root must be an existing folder (the share mounted). A folder with no masters/ is made into a new
    archive here, on purpose, once: the keeper and the export never make masters/ themselves (keeper.missing)."""
    from needlestack.archive import keeper as K
    root = Path(value).expanduser()
    if not root.is_dir():
        raise SetupCheckFailed(f"there's no directory {value} (make it, or mount the archive's share, first)")
    if not K.missing(root):
        return None
    if getattr(ctx, "dry", False):
        return f"[dry-run] {value} holds no masters/: a real run makes it a new archive (masters/ and incoming/)"
    K.init(root)
    return f"made a new archive in {value} (masters/ and incoming/)"


def incoming_dir(value, ctx=None):
    """The recorder's incoming folder must be there, and really the archive's (archive/mover.py `unready`)."""
    from needlestack.archive import mover as M
    if not value:
        return None
    why = M.unready(Path(value).expanduser())
    if why:
        raise SetupCheckFailed(why)
    return None
