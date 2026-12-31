"""The recorder component (decision 105): records every side losslessly and ships the takes to the archive.

One process on the turntable machine: the recorder (archive/recorder.py: the `[capture] device` input, following the
identifier's side state `[identifier] side_state`, one FLAC + manifest per take into `[recorder] spool`) and, when
`[recorder] incoming` is set, the mover (archive/mover.py: finished takes from the spool to the archive's incoming
folder, manifests last) in a thread below it in CPU priority. Leave `incoming` empty when something else ships the
spool (rsync with a write-only key, say).

Status: red when the input can't be read (the process exits and its unit starts it again) or the side state isn't
set; yellow while takes wait in the spool because incoming can't be reached, or the spool is over half full.

    python -m needlestack.archive.recording [--config F] [--listen 0.0.0.0:8091]"""
from __future__ import annotations

import argparse
import os
import threading
import time
from pathlib import Path

import needlestack.contracts as vc

from . import mover as M
from . import recorder as R


class Shipping:
    """The mover's loop, keeping what status shows."""

    def __init__(self, spool, dest, every=15.0, step=M.step, fill=M.fill, clock=time.time, log=print):
        self.spool, self.dest, self.every = Path(spool), Path(dest), every
        self.step, self.fill, self.clock, self.log = step, fill, clock, log
        self.down = None                     # the error while incoming is unreachable
        self.down_since = None
        self.shipped_at, self.shipped = None, 0

    def once(self):
        try:
            r = self.step(self.spool, self.dest, self.log)
        except OSError as e:
            if self.down is None:
                self.log(f"mover: can't ship to {self.dest} ({e}); takes wait in {self.spool}")
                self.down_since = self.clock()
            self.down = str(e)
            return None
        if self.down is not None:
            self.log(f"mover: {self.dest} reachable again")
        self.down = self.down_since = None
        if r["audio"] or r["manifests"]:
            self.shipped_at, self.shipped = self.clock(), self.shipped + r["manifests"]
            self.log(f"mover: shipped {r['audio']} audio file(s), {r['manifests']} manifest(s)")
        return r

    def loop(self, sleep=time.sleep):
        try:
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
        except (AttributeError, OSError):
            pass
        while True:
            try:
                self.once()
            except Exception as e:           # a bug, not the share: say so, keep going
                self.log(f"mover: {type(e).__name__}: {e}")
            sleep(self.every)


def spool_usage(spool):
    """(takes waiting = manifests + takes still being written, files, bytes) in the spool."""
    files = [p for p in Path(spool).iterdir() if p.is_file()] if Path(spool).is_dir() else []
    return (sum(1 for p in files if p.name.endswith(".json") and p.name.startswith("take-")), len(files),
            sum(p.stat().st_size for p in files))


def component(rec, ship, side_state, fill=M.fill, clock=time.time):
    from needlestack.component import Component, restart_action

    def active():
        det = [("input", f"{rec.device} at {rec.rate} Hz"), ("side state", str(side_state)),
               ("spool", str(rec.spool))]
        problems, colour = [], "green"
        c = rec.cur
        if c is not None:
            det.append(("recording", f"take {c['take']}, {c['bytes'] / rec.bps / 60:.0f} min so far"))
        else:
            det.append(("recording", "no (waiting for a side)"))
        last = rec.last
        if last:
            det.append(("last take", f"take {last['take']}: {last['what']} ({_ago(clock() - last['at'])} ago)"))
        try:
            waiting, nfiles, nbytes = spool_usage(rec.spool)
            f = fill(rec.spool)
            det.append(("in the spool", f"{nfiles} file(s), {nbytes / 1e6:.0f} MB ({f:.0%} full)", "yellow" if f > 0.5 else None))
            if f > 0.5:
                problems.append(f"the spool is {f:.0%} full")
        except OSError as e:
            return "red", f"can't use the spool {rec.spool}: {e.strerror or e}", det
        if ship is None:
            det.append(("shipping", "not by this component ([recorder] incoming is empty)"))
        else:
            det.append(("ships to", str(ship.dest)))
            if ship.down is not None:
                det.append(("shipping", f"can't reach it since {_ago(clock() - ship.down_since)} ago: {ship.down}", "yellow"))
                problems.append(f"takes wait in the spool: {ship.dest} can't be reached")
            elif ship.shipped_at:
                det.append(("last shipped", f"{_ago(clock() - ship.shipped_at)} ago ({ship.shipped} take(s) since start)"))
        if problems:
            colour = "yellow"
        why = (f"recording take {c['take']}" if c is not None else "waiting for a side")
        return colour, why + ("; " + "; ".join(problems) if problems else ""), det
    return Component("recorder", active, actions=[restart_action(
        "Restart the recorder? A side being recorded now is lost from the archive (its plays and prints are not).")])


def _ago(s):
    s = max(0, int(s))
    return f"{s // 3600} h {s % 3600 // 60} min" if s >= 3600 else f"{s // 60} min" if s >= 60 else f"{s} s"


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m needlestack.archive.recording", description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8091"))
    a = ap.parse_args(argv)
    cfg = vc.load_config(a.config)
    rc, cap = cfg["recorder"], cfg["capture"]
    side_state = (cfg["identifier"].get("side_state") or "").strip()
    log = lambda s: print(s, flush=True)                                           # noqa: E731
    from needlestack.component import Component, serve
    token = os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None
    if not side_state:                       # red, not a restart loop: nothing to follow until it is set
        why = ("[identifier] side_state is empty: the recorder follows the identifier's side state file "
               "(set it, then restart the identifier and the recorder)")
        log(f"recorder: {why}")
        serve(Component("recorder", lambda: ("red", why)), a.listen, token).serve_forever()
        return
    rec = R.Recorder(rc["spool"], rate=cap["sample_rate"], pre_s=rc["pre_s"], post_s=rc["post_s"], max_s=rc["max_s"],
                     chunk_s=rc["chunk_s"], validate=lambda m: vc.validate("archive", m), log=log)
    rec.device = cap["device"]
    ship = None
    if (rc["incoming"] or "").strip():
        ship = Shipping(rc["spool"], rc["incoming"].strip(), every=rc["move_every_s"], log=log)
        threading.Thread(target=ship.loop, daemon=True, name="mover").start()
    srv = serve(component(rec, ship, side_state), a.listen, token)
    threading.Thread(target=srv.serve_forever, daemon=True, name="status").start()
    log(f"recorder on {a.listen}: {cap['device']} -> {rc['spool']}" + (f" -> {ship.dest}" if ship else "")
        + f", following {side_state}")
    R.capture(rec, cap["device"], lambda: R.read_state(side_state))           # until the input fails: then exit


if __name__ == "__main__":
    main()
