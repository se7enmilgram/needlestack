"""The archive component keeps the archive itself (decision 104): the keeper (file takes, keep each side's best take,
prune spares) and then the music library export, in a thread of the component instead of a timer beside it.

Every `[archive] keep_every_min` it asks the keeper's gate (keeper.signature: incoming/, the take index's version,
the pins) and runs when something changed, or `keep_at_least_min` passed since the last run (pruning, catalog
changes). A change made through the component (pin, unpin, delete, file, unfile) or the "Keep now" action wakes it
at once, after a few seconds so a burst of clicks is one run. A run holds `.keeper.lock`, so it never crosses the
component's own changes or a keeper started by hand. `[archive] library` empty = no export; `on_change` = a shell
command run after an export that changed files (a music server's rescan). `keep_every_min = 0`: the component
doesn't keep (a keeper run elsewhere does)."""
from __future__ import annotations

import os
import threading
import time
import traceback
from pathlib import Path

from needlestack.archive import export as E
from needlestack.archive import keeper as K

DEBOUNCE_S = 5.0
GATE = ".keeper-gate.json"                     # in the archive root: survives the component moving machines


class Keeping:
    def __init__(self, cfg, keep=None, export=None, gate=None, settle=None, clock=time.time, log=print):
        a = cfg["archive"]
        self.root, self.index = Path(a["root"]), (a.get("index") or "").strip()
        self.catalog = cfg["urls"]["catalog"].rstrip("/") + "/catalog.json"
        self.every_min, self.at_least_min = a["keep_every_min"], a["keep_at_least_min"]
        self.library, self.on_change, self.grace_days = (a["library"] or "").strip(), (a["on_change"] or "").strip(), a["grace_days"]
        self.max_removals_pct = a["library_max_removals_pct"]
        self.keep, self.export, self.gate, self.settle = keep or K.keep, export or E.export, gate or K.gate, settle or K.settle
        self.clock, self.log = clock, log
        self.wake, self._why, self._mu = threading.Event(), None, threading.Lock()
        self.running = None                    # what a run in progress is for
        self.last = {"keep": None, "export": None}

    @property
    def on(self):
        return self.every_min > 0

    def soon(self, why):
        """Run now (after DEBOUNCE_S), whatever the gate says."""
        if not self.on:
            return False
        with self._mu:
            self._why = self._why or why
        self.wake.set()
        return True

    def _take_why(self):
        with self._mu:
            why, self._why = self._why, None
        self.wake.clear()
        return why

    def once(self, why=None):
        """One tick: ask the gate (always, so it records what this run saw), run when it or `why` says so. An archive
        root that isn't there (keeper.missing: a share not mounted) is a failed keep, with nothing written to it."""
        gone = K.missing(self.root)
        if gone:
            if (self.last["keep"] or {}).get("error") != f"ArchiveMissing: {gone}"[:300]:
                self.log(f"archive keep: {gone}")
            self.last["keep"] = {"at": self.clock(), "why": why or "checked", "took_s": 0.0, "ok": False,
                                 "error": f"ArchiveMissing: {gone}"[:300]}
            return False
        go, gate_why = self.gate(self.root, self.index or None, self.root / GATE, every=self.at_least_min * 60,
                                 now=self.clock())
        if not (go or why):
            return False
        why = why or gate_why
        self.running = why
        try:
            self._step("keep", why, lambda: self.keep(self.root, self.index or None, self.catalog, self.grace_days,
                                                      log=self.log))
            if self.library:
                self._step("export", why, lambda: self.export(self.root, self.catalog, self.library,
                                                              self.on_change or None, log=self.log,
                                                              max_removals_pct=self.max_removals_pct))
        finally:
            self.running = None
        try:                                   # what the run itself moved isn't news: the next tick starts from here
            self.settle(self.root, self.index or None, self.root / GATE)
        except Exception:
            pass
        return True

    def _step(self, what, why, fn):
        t0 = self.clock()
        try:
            report = fn()
            self.last[what] = {"at": t0, "why": why, "took_s": self.clock() - t0, "ok": True, "report": report}
        except Exception as e:                 # the share or the catalog is down, say: say so, next tick tries again
            self.log(f"archive {what}: {type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}")
            self.last[what] = {"at": t0, "why": why, "took_s": self.clock() - t0, "ok": False,
                               "error": f"{type(e).__name__}: {e}"[:300]}

    def loop(self, sleep=time.sleep):
        if not self.on:
            return
        try:                                   # background work: below the requests the component answers
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
        except (AttributeError, OSError):
            pass
        first = True
        while True:
            if not first:                      # the first tick is at start: what arrived while it was down
                self.wake.wait(self.every_min * 60)
                if self.wake.is_set():
                    sleep(DEBOUNCE_S)
            first = False
            try:
                self.once(self._take_why())
            except Exception as e:             # the gate itself failed (the root unreadable): next tick
                self.log(f"archive keeper: {type(e).__name__}: {e}")

    # ---------- status ----------
    def details(self, tz=None):
        """(rows, worst colour or None, a problem line or None) for the component's status."""
        if not self.on:
            return [("keeper", "not run here ([archive] keep_every_min = 0)")], None, None
        rows = [("keeper", f"checks every {self.every_min:g} min, runs at least every {self.at_least_min:g} min"
                           + (f"; the library export follows ({self.library})" if self.library else "; no library export"))]
        if self.running:
            rows.append(("keeping now", self.running))
        bad = []
        for what in ("keep", "export") if self.library else ("keep",):
            r = self.last[what]
            label = "last keep" if what == "keep" else "last export"
            if r is None:
                rows.append((label, "not since the component started"))
                continue
            when = _when(r["at"], tz)
            rep = r.get("report") if isinstance(r.get("report"), dict) else {}
            if not r["ok"]:
                rows.append((label, f"{when} ({r['why']}): failed: {r['error']}", "yellow"))
                cut = 300 if r["error"].startswith("ArchiveMissing") else 80      # its why is the point
                bad.append(f"the last {'keeper run' if what == 'keep' else 'library export'} failed ({r['error'][:cut]})")
                continue
            line, colour = f"{when} ({r['why']}), {r['took_s']:.0f} s: {_summary(what, r['report'])}", None
            if rep.get("failed"):
                colour = "yellow"
                bad.append(f"the last library export couldn't write {rep['failed']} file(s) (e.g. {rep['failures'][0]})")
            if rep.get("held"):
                line, colour = line + f"; removals held: {rep['held_why']}", "yellow"
                bad.append(f"the last library export held back {rep['held']} removal(s): {rep['held_why'][:160]}")
            rows.append((label, line, colour) if colour else (label, line))
        return rows, ("yellow" if bad else None), ("; ".join(bad) or None)


def _when(t, tz=None):
    import datetime as dt
    return dt.datetime.fromtimestamp(t, tz).strftime("%Y-%m-%d %H:%M")


def _summary(what, r):
    if not isinstance(r, dict):
        return "done"
    if what == "keep":
        bits = [(r.get("attributed"), "filed"), (r.get("pruned"), "pruned"), (r.get("spliced"), "spliced"),
                (r.get("overlong"), "too long"), (r.get("waiting"), "waiting")]
        return ", ".join(f"{n} {w}" for n, w in bits if n) or "nothing to change"
    bits = [(r.get("written"), "written"), (r.get("failed"), "failed"), (r.get("removed"), "removed"),
            (r.get("covers"), "covers")]
    return ", ".join(f"{n} {w}" for n, w in bits if n) or "library unchanged"
