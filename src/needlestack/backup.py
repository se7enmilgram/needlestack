"""Backups for the components that keep data (decision 86).

One daily snapshot per component, ``<dest>/<name>-YYYYMMDD/``:

    manifest.json           what's in it, when, which version, sizes
    <label>.sqlite3         each database: SQLite's online backup (a consistent copy while the component runs),
                            integrity-checked before it counts
    <label>/...             each directory (covers, photos): copied; a file unchanged since the previous snapshot is
                            hard-linked to it, so a day costs only what changed

A snapshot is built beside the others as ``.<name>-YYYYMMDD.tmp`` and renamed into place when complete, so a
half-made one never looks real; running again the same day replaces that day's. The newest ``keep`` stay.

The component backs itself up once a day (``due()``, checked every few minutes) and on the ``backup`` action.
Each component writes to its own ``backup_dir``: put it on another disk or a NAS mount on its host. No component
depends on another to keep its backups.

When and how the last one went is kept in its own data directory (``backup-state.json``), never at the
destination, so status answers even when the destination (a NAS) is away: yellow when the last backup failed or is
over two days old.

Restore: stop the component, copy ``<label>.sqlite3`` over its database (and remove any ``-wal``/``-shm`` beside
it), copy the directories back, start it."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import needlestack

DAY_S = 86400
STALE_S = 2 * DAY_S
CHECK_S = 600


def _human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


class Backups:
    def __init__(self, name, dest, keep=7, dbs=(), dirs=(), state=None, clock=time.time, log=print, before=None):
        """dbs = [(label, sqlite path)], dirs = [(label, directory)]; state = the JSON file remembering the last run
        (in the component's own data directory); before() runs first (e.g. flush what's held in memory)."""
        self.name, self.dest, self.keep, self.before = name, Path(dest), keep, before
        self.dbs, self.dirs = list(dbs), list(dirs)
        self.state_path = Path(state) if state else self.dest / f".{name}-backup-state.json"
        self.clock, self.log = clock, log
        self._lock = threading.Lock()
        self.running = False

    # ---------- state ----------
    def state(self):
        try:
            return json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return {}

    def _save(self, **kw):
        s = {**self.state(), **kw}
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_name(self.state_path.name + ".tmp")
        tmp.write_text(json.dumps(s))
        os.replace(tmp, self.state_path)

    def due(self):
        last = self.state().get("last")
        return not last or self.clock() - last >= DAY_S

    def snapshots(self):
        if not self.dest.is_dir():
            return []
        return sorted(p for p in self.dest.glob(f"{self.name}-[0-9]*") if p.is_dir())

    # ---------- making one ----------
    def run(self):
        """One snapshot now -> a sentence saying where and what. Raises on failure (and remembers why)."""
        if not self._lock.acquire(blocking=False):
            from needlestack.component import Refused
            raise Refused("a backup is already running")
        self.running = True
        try:
            out = self._run()
        except Exception as e:
            self._save(error=f"{type(e).__name__}: {e}"[:300], failed_at=self.clock())
            raise
        finally:
            self.running = False
            self._lock.release()
        return out

    def _run(self):
        day = datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y%m%d")
        final = self.dest / f"{self.name}-{day}"
        tmp = self.dest / f".{self.name}-{day}.tmp"
        if self.before:
            self.before()
        prev = next((p for p in reversed(self.snapshots()) if p != final), None)
        self.dest.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        files, total, linked = [], 0, 0
        for label, path in self.dbs:
            if not Path(path).exists():
                continue
            n = self._copy_db(path, tmp / f"{label}.sqlite3")
            files.append({"name": f"{label}.sqlite3", "bytes": n})
            total += n
        for label, d in self.dirs:
            n, count, ln = self._copy_dir(Path(d), tmp / label, prev / label if prev else None)
            files.append({"name": f"{label}/", "bytes": n, "files": count, "linked": ln})
            total += n
            linked += ln
        manifest = {"component": self.name, "version": getattr(needlestack, "__version__", "unknown"),
                    "at": datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
                    "bytes": total, "files": files}
        (tmp / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
        old = self.dest / f".{self.name}-{day}.old"
        if final.exists():
            shutil.rmtree(old, ignore_errors=True)
            final.rename(old)
        tmp.rename(final)
        shutil.rmtree(old, ignore_errors=True)
        for p in self.snapshots()[:-self.keep]:
            shutil.rmtree(p, ignore_errors=True)
        self._save(last=self.clock(), error="", failed_at=None, path=str(final), bytes=total)
        parts = ", ".join(f["name"] + (f" ({f['files']} files)" if "files" in f else "") for f in files) or "nothing yet"
        msg = f"Backed up {self.name} now to {final} ({_human(total)}: {parts})."
        return msg

    @staticmethod
    def _copy_db(src, dst):
        """Online backup into a temp file beside dst, integrity-checked, then renamed."""
        part = dst.with_name(dst.name + ".part")
        s = sqlite3.connect(f"file:{quote(str(src))}?mode=ro", uri=True, timeout=60)
        try:
            d = sqlite3.connect(str(part))
            try:
                s.backup(d)                                  # one step: a consistent snapshot
                ok = d.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                d.close()
        finally:
            s.close()
        if ok != "ok":
            part.unlink(missing_ok=True)
            raise RuntimeError(f"the copy of {Path(src).name} failed its integrity check: {ok}")
        os.replace(part, dst)
        return dst.stat().st_size

    @staticmethod
    def _copy_dir(src, dst, prev):
        total = count = linked = 0
        if not src.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
            return 0, 0, 0
        for root, dirs, names in os.walk(src):
            dirs.sort()
            rel = Path(root).relative_to(src)
            (dst / rel).mkdir(parents=True, exist_ok=True)
            for n in sorted(names):
                if n.endswith((".tmp", ".part")):
                    continue
                f = Path(root) / n
                try:
                    st = f.stat()
                except OSError:
                    continue                                 # gone since the walk listed it
                out = dst / rel / n
                old = prev / rel / n if prev else None
                try:
                    ost = old.stat() if old else None
                except OSError:
                    ost = None
                if ost and ost.st_size == st.st_size and int(ost.st_mtime) == int(st.st_mtime):
                    try:
                        os.link(old, out)
                        linked += 1
                    except OSError:
                        shutil.copy2(f, out)
                else:
                    try:
                        shutil.copy2(f, out)
                    except FileNotFoundError:
                        continue
                total += st.st_size
                count += 1
        return total, count, linked

    # ---------- the component's side ----------
    def loop(self, every_s=CHECK_S):
        """Forever: back up when due."""
        while True:
            try:
                if self.due():
                    self.log(f"{self.name}: {self.run()}")
            except Exception as e:
                self.log(f"{self.name}: backup failed: {type(e).__name__}: {e}")
            time.sleep(every_s)

    def start(self):
        threading.Thread(target=self.loop, daemon=True, name=f"{self.name}-backup").start()
        return self

    def check(self):
        """-> (detail, problem or None): the status line about backups."""
        s = self.state()
        last, err = s.get("last"), s.get("error") or ""
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(last)) if last else "never"
        if self.running:
            return ("last backup", f"{when}; one is running now", "green"), None
        if err:
            return ("last backup", f"{when}; the last try failed: {err}", "yellow"), f"the last backup failed ({err})"
        if not last or self.clock() - last >= STALE_S:
            return ("last backup", when, "yellow"), "no backup in two days"
        return ("last backup", f"{when} -> {s.get('path', self.dest)}", "green"), None

    def run_now(self, wait_s=8.0):
        """The action: start one now; answer with how it went if it finishes within wait_s, else say it's running."""
        out = {}

        def go():
            try:
                out["msg"] = self.run()
            except Exception as e:
                out["err"] = e
        t = threading.Thread(target=go, daemon=True, name=f"{self.name}-backup-now")
        t.start()
        t.join(wait_s)
        if t.is_alive():
            return (f"Backing up {self.name} now; it's still running. The 'last backup' line on its status shows "
                    "the result when it's done (usually within a few minutes).")
        if "err" in out:
            raise out["err"]
        return out["msg"]

    def action(self):
        from needlestack.component import Action
        return Action("backup", "Back up now", run=self.run_now)

    def wrap(self, active):
        """A component's active() with the backup line added: a green turns yellow when backups are behind."""
        def wrapped():
            got = tuple(active())
            state, reason = got[0], got[1]
            det = list(got[2]) if len(got) > 2 else []
            line, problem = self.check()
            det.append(line)
            if problem and state == "green":
                return "yellow", f"{reason}; {problem}", det
            return state, reason, det
        return wrapped


def for_component(name, section, data_dir, dbs=(), dirs=(), log=print, before=None):
    """Backups from a config section with backup_dir / backup_keep (empty dir = <data_dir>/backup)."""
    dest = section.get("backup_dir") or os.path.join(data_dir, "backup")
    return Backups(name, dest, section.get("backup_keep", 7), dbs=dbs, dirs=dirs,
                   state=os.path.join(data_dir, f"{name}-backup-state.json"), log=log, before=before)
