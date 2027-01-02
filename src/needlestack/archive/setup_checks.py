"""Setup for the capture side (archive/setup.toml): the audio input menu and a level test."""
from __future__ import annotations

import array
import math
import re
import subprocess
import sys
import tempfile
import wave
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
    if getattr(ctx, "dry", False):
        return f"[dry-run] not recording from {dev}: run setup without --dry-run to test the level"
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


def asound_conf(device, rate, name=SHARED):
    """/etc/asound.conf sharing `device` (plughw:CARD=X,DEV=N from the menu): dsnoop over the card, `name` on top."""
    hw = device.replace("plughw:", "hw:", 1)
    return f"""# Written by `needlestack setup` (decision 108): the input shared, so capture's encoder, the recorder and a
# listening session can all read it at once. [capture] device = "{name}".
pcm.{name}_snoop {{
    type dsnoop
    ipc_key 4271
    ipc_perm 0666
    slave {{
        pcm "{hw}"
        format S16_LE
        rate {rate}
        channels 2
        period_size 1024
        buffer_size 32768
    }}
}}
pcm.{name} {{
    type plug
    slave.pcm "{name}_snoop"
}}
"""


def share(value, ctx):
    """A sound card picked from the menu is shared through dsnoop (capture, the recorder and a session read it at
    once), and [capture] device becomes the shared name. A name typed by hand is taken as it is."""
    if not value.startswith(("plughw:", "hw:")):
        return None
    if ctx is None:
        return None
    rate = ctx.get("capture.sample_rate") or 44100
    asound = str(ctx.paths.asound)
    text = asound_conf(value, rate)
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
