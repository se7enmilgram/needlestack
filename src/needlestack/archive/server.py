"""The archive's HTTP face (decision 74): what the archive holds for a record, and the few changes made by hand.

    python -m needlestack.archive.server --config needlestack.toml [--listen 0.0.0.0:8089]

Read straight from the files the keeper keeps: `masters/<record>/<side>/take-*.json` (one manifest per take, `kept` =
best | fill | spare) and `incoming/` (takes still waiting for their record). Nothing is cached, so it is never stale.

By hand:
  - pinTake: this take is the side's master. Written as `pin.json` beside the takes; the keeper ranks a pinned take
    first on its next run (the gate notices the pin, so that is within minutes) and the library export follows.
  - unpinTake: the keeper chooses again.
  - deleteTake: a spare, now rather than after the grace period, or an unfiled take. Never the master, a fill, or a
    pinned take.
  - unfileTake (decision 88): any filed take - the master too - isn't that record (a session of 45s filed as one
    side): its play is set aside in the fingerprint store (its prints stop counting for that record; the keeper
    won't file it again), then it moves back to incoming now, its pin gone, marked `unfiled` with the record it
    isn't. `then` = review (decide later on the console), session (copy it to Sessions) or delete (now).
Unfiled takes (decision 81): `incoming/` holds takes the keeper hasn't filed under a side - too long for it, set
aside by hand, waiting for their record, or never named. listIncoming says which and why; getTakeAudio plays any
take (byte ranges, so a player can seek); saveTakeSession moves one to a listening session (`[sessions] dir`:
lossless session.flac + MP3 with chapters from the songs heard + cue sheet, then the take leaves the archive);
fileTake files one under the side it was labelled with however long it is (a pin the keeper honours).
Changes take the keeper's lock (`.keeper.lock` in the archive root) without waiting: while a keeper run holds it the
answer is 409, try again in a minute. Reads never take it.

Deleting never deletes at once (decision 98): a take's files go to the archive's trash (`.deleted.<name>` beside
them, see trash.py), emptied on a timer (`[archive] trash_days`, `trash_max_gb`, `trash_every_min`) or by the
component's "Empty the trash" action. Every change is logged (journald): the operation, the take, who asked, the answer.

Every operation but listTakes needs NEEDLESTACK_ADMIN_TOKEN."""
from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import needlestack.contracts as vc

from . import trash as T
from .keeper import KEEPABLE, Busy, lock, music_s, read_pin, safe

TAKE = re.compile(r"[A-Za-z0-9_-]{1,64}")
ORDER = {"best": 0, "fill": 1, "spare": 2, None: 3}


def _iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def err(code, msg):
    return code, {"error": msg}


class ArchiveService:
    def __init__(self, cfg, clock=time.time, encode=None, reject=None):
        """reject(play id, reason) -> (ok, why): sets a play aside in the fingerprint store (unfileTake needs it)."""
        from zoneinfo import ZoneInfo
        a = cfg["archive"]
        self.root, self.grace_days, self.clock = Path(a["root"]), a["grace_days"], clock
        self.sessions = Path(cfg["sessions"]["dir"])
        self.tz = ZoneInfo(cfg["site"]["timezone"])
        self.encode = encode or encode_session
        self.saving = {}                                  # take -> session id, while a copy runs
        self.reject = reject
        self.index_url = (a.get("index") or "").strip()
        self._index = (0.0, {})
        self.trash_days, self.trash_max_gb, self.trash_every_min = a["trash_days"], a["trash_max_gb"], a["trash_every_min"]
        self.keeping = None                               # archive.keeping.Keeping, when this component keeps

    # ---------- reading ----------
    def _manifests(self, d):
        for p in sorted(d.glob("take-*.json")):
            try:
                yield p, json.loads(p.read_text())
            except (OSError, ValueError):
                continue                                  # half-written by the keeper: next time

    def _summary(self, p, m, pin):
        audio, lv, trim = m["audio"], m.get("levels") or {}, m.get("trim")
        f = p.with_name(audio["file"])
        size = audio.get("bytes")
        if size is None:
            try:
                size = f.stat().st_size
            except OSError:
                size = None
        songs = list(dict.fromkeys(x["title"] for x in m.get("marks") or [] if x.get("title")))[:20]
        out = {"take": m["take"], "kept": m.get("kept"), "recorded": _iso(m["recorded"]["start"]), "seconds": audio["seconds"],
               "pinned": pin == m["take"], "songs": songs}
        if trim:
            out["music_s"] = round(trim["end_s"] - trim["start_s"], 1)
        for k, src in (("clipped", "clipped"), ("peak_db", "peak_db"), ("floor_db", "floor_db")):
            if lv.get(src) is not None:
                out[k] = lv[src]
        if m.get("quality") is not None:
            out["quality"] = m["quality"]
        if size is not None:
            out["bytes"] = size
        if m.get("kept") == "spare" and pin != m["take"]:
            out["prune_after"] = _iso(m["recorded"]["end"] + self.grace_days * 86400)
        return out

    def listTakes(self, record_id=None, **_):
        """A record's takes, side by side: the master first, then fills, then spares (newest first)."""
        if not record_id:
            return err(422, "say which record: ?record_id=")
        d = self.root / "masters" / safe(record_id)
        sides = []
        for sd in sorted(x for x in (d.iterdir() if d.is_dir() else []) if x.is_dir() and not x.name.startswith(("@", "."))):
            pin = read_pin(sd)
            takes, side = [], None
            for p, m in self._manifests(sd):
                if m.get("record_id") != record_id:
                    continue                              # another record whose id makes the same folder name
                side = side or m.get("side")
                takes.append(self._summary(p, m, pin))
            if takes:
                takes.sort(key=lambda t: (ORDER.get(t["kept"], 3), t["recorded"]))      # by role, oldest first within
                sides.append({"side": side, "takes": takes, **({"pinned": pin} if pin and any(t["take"] == pin for t in takes) else {})})
        waiting = sum(1 for _, m in self._manifests(self.root / "incoming") if m.get("record_id") == record_id)
        return 200, {"record_id": record_id, "sides": sides, "waiting": waiting, "grace_days": self.grace_days}

    def _find(self, take, incoming=False):
        if not TAKE.fullmatch(take or ""):
            return None
        where = [self.root / "incoming" / f"take-{take}.json"] if incoming else []
        for p in where + list((self.root / "masters").glob(f"*/*/take-{take}.json")):
            if not p.exists():
                continue
            try:
                return p, json.loads(p.read_text())
            except (OSError, ValueError):
                return None
        return None

    def _changed(self, p, m, **extra):
        if self.keeping is not None:          # decision 104: the change lands now, not at the next tick
            self.keeping.soon(f"take {m['take']} changed by hand")
        return {"take": m["take"], "record_id": m.get("record_id"), "side": m.get("side"), **extra}

    # ---------- unfiled takes (decision 81) ----------
    def _copies(self):
        """Takes a session already holds a copy of (session.json `source_take`)."""
        out = set()
        for j in self.sessions.glob("*/session.json") if self.sessions.is_dir() else []:
            try:
                t = json.loads(j.read_text()).get("source_take")
            except (OSError, ValueError):
                continue
            if t:
                out.add(str(t))
        return out

    @staticmethod
    def why(m):
        if m.get("short"):
            return "incomplete"
        if m.get("overlong"):
            return "overlong"
        st = m.get("status")
        if st == "set_aside":
            return "set_aside"
        if st == "unknown":
            return "unidentified"
        return "waiting"

    INDEX_S = 15.0                                        # how long a fetched take index is reused

    def take_index(self):
        """The fingerprint store's take index ({take: info}), fetched at most every INDEX_S; {} when not set or not
        reachable (Unfiled then shows only what the keeper has done)."""
        import urllib.request
        at, idx = self._index
        if not self.index_url or self.clock() - at < self.INDEX_S:
            return idx
        try:
            with urllib.request.urlopen(self.index_url, timeout=3) as r:
                idx = json.loads(r.read()).get("takes") or {}
        except (OSError, ValueError):
            idx = {}
        self._index = (self.clock(), idx)
        return idx

    @staticmethod
    def coming(m, info, here):
        """What the keeper's next run does with an unfiled take, by the take index -> {"what", ...} | None."""
        st = info.get("status")
        if st == "joined" and info.get("into") in here:
            return {"what": "join", "into": info["into"]}
        if st == "rejected":
            return {"what": "delete"}
        if st in KEEPABLE and info.get("record_id") and info.get("side") and not m.get("overlong") and not m.get("short"):
            return {"what": "file", "record_id": info["record_id"], "side": info["side"]}
        return None

    def listIncoming(self, **_):
        """Takes in incoming/ the keeper hasn't filed, newest first, with why. Takes still recording (chunks not all
        in) and noise about to be deleted are left out."""
        copies, out = self._copies(), []
        index = self.take_index()
        listed = list(self._manifests(self.root / "incoming"))
        here = {m["take"] for _, m in listed} | {m["take"] for _, m in self._manifests_all()}
        for p, m in listed:
            if m["audio"].get("chunks") or m.get("status") in ("recording", "rejected"):
                continue
            f = p.with_name(m["audio"]["file"])
            if not f.exists():
                continue
            t = {"take": m["take"], "why": self.why(m), "recorded": _iso(m["recorded"]["start"]),
                 "ended": _iso(m["recorded"]["end"]),
                 "marks": [{"t": round(x["t"], 1), "title": x["title"], **({"artist": x["artist"]} if x.get("artist") else {})}
                           for x in m.get("marks") or [] if x.get("title")][:60],
                 "seconds": m["audio"]["seconds"], "status": m.get("status") or "pending",
                 "record_id": m.get("record_id"), "side": m.get("side"),
                 "songs": list(dict.fromkeys(x["title"] for x in m.get("marks") or [] if x.get("title")))[:30],
                 "only_copy": m["take"] not in copies}
            if m.get("trim"):
                t["music_s"] = round(music_s(m), 1)
            if m.get("overlong"):
                t["overlong"] = m["overlong"]
            if m.get("short"):
                t["short"] = m["short"]
            if m.get("unfiled"):
                t["unfiled"] = m["unfiled"]
            c = self.coming(m, index.get(m["take"]) or {}, here) if m["take"] in index else None
            if c:
                t["coming"] = c
            size = m["audio"].get("bytes")
            t["bytes"] = size if size is not None else f.stat().st_size
            if m["take"] in self.saving:
                t["saving"] = True
            out.append(t)
        out.sort(key=lambda t: t["recorded"], reverse=True)
        return 200, {"takes": out}

    def _manifests_all(self):
        masters = self.root / "masters"
        for d in sorted(masters.glob("*/*")) if masters.is_dir() else []:
            yield from self._manifests(d)

    def take_file(self, take):
        """-> the take's FLAC path (filed or not), or None."""
        hit = self._find(take, incoming=True)
        if hit is None:
            return None
        f = hit[0].with_name(hit[1]["audio"]["file"])
        return f if f.exists() and not hit[1]["audio"].get("chunks") else None

    def getTakeAudio(self, take, **_):
        return (200, self.take_file(take)) if self.take_file(take) else err(404, f"no recording of take {take}")

    def fileTake(self, take, **_):
        """File an unfiled take under the side it was labelled with, however long or incomplete, now: it moves into
        that side's folder with a pin there (so the keeper keeps it, and ranks it first on its next run)."""
        try:
            with lock(self.root, wait=False):
                hit = self._find(take, incoming=True)
                if hit is None or hit[0].parent != self.root / "incoming":
                    return err(404, f"no unfiled take {take}")
                p, m = hit
                if m.get("status") == "set_aside":
                    return err(409, f"take {take}'s play is set aside: bring the play back first")
                if not (m.get("record_id") and m.get("side")):
                    return err(409, f"take {take} isn't labelled with a record side yet: name it in Review")
                d = self.root / "masters" / safe(m["record_id"]) / safe(m["side"])
                d.mkdir(parents=True, exist_ok=True)
                tmp = d / "pin.tmp"
                tmp.write_text(json.dumps({"take": m["take"], "at": _iso(self.clock())}))
                os.replace(tmp, d / "pin.json")
                f = p.with_name(m["audio"]["file"])
                if f.exists():
                    os.replace(f, d / f.name)
                m.update(kept=None, overlong=None, short=None)
                tmp = d / (p.name + ".tmp")
                tmp.write_text(json.dumps(m, indent=1))
                os.replace(tmp, d / p.name)
                p.unlink(missing_ok=True)
                return 200, self._changed(d / p.name, m, pinned=True, kept=None)
        except Busy:
            return err(409, "the archive keeper is running: try again in a minute")

    def saveTakeSession(self, take, body=None, **_):
        """Copy an unfiled take to a listening session in the background, then remove it from the archive."""
        import threading
        try:
            with lock(self.root, wait=False):
                p = self.root / "incoming" / f"take-{take}.json"
                if not TAKE.fullmatch(take or "") or not p.exists():
                    return err(404, f"no unfiled take {take}")
                m = json.loads(p.read_text())
                if m["audio"].get("chunks"):
                    return err(409, f"take {take} is still being recorded")
                if take in self.saving:
                    return err(409, f"take {take} is already being saved as session {self.saving[take]}")
                sid = datetime.fromtimestamp(m["recorded"]["start"], self.tz).strftime("%Y%m%d-%H%M%S")
                while (self.sessions / sid).exists():
                    sid = datetime.fromtimestamp(datetime.strptime(sid, "%Y%m%d-%H%M%S").replace(tzinfo=self.tz).timestamp() + 1,
                                                 self.tz).strftime("%Y%m%d-%H%M%S")
                (self.sessions / sid).mkdir(parents=True)
                self.saving[take] = sid
        except Busy:
            return err(409, "the archive keeper is running: try again in a minute")
        title = (body or {}).get("title") or f"Recording {datetime.fromtimestamp(m['recorded']['start'], self.tz):%Y-%m-%d %H:%M}"
        threading.Thread(target=self._save_session, args=(take, sid, m, title), daemon=True).start()
        return 202, {"take": take, "session": sid}

    def _save_session(self, take, sid, m, title):
        d, src = self.sessions / sid, self.root / "incoming" / m["audio"]["file"]
        try:
            chs = take_chapters(m, title)
            self.encode(src, d, title, chs)
            if (d / "session.flac").stat().st_size != src.stat().st_size:
                raise OSError("the copy's size differs from the take's")
            doc = {"v": 1, "id": sid, "title": title, "status": "done", "started": _iso(m["recorded"]["start"]),
                   "stopped": _iso(m["recorded"]["end"]), "audio_s": m["audio"]["seconds"], "segments": [], "parts": [],
                   "connected": False, "dropouts": 0, "stopped_by": "you", "chapters": chs,
                   "bytes": (d / "session.mp3").stat().st_size, "source_take": str(take)}
            tmp = d / "session.json.tmp"
            tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1))
            os.replace(tmp, d / "session.json")
            with lock(self.root):                             # the copy is complete: the take leaves the archive
                pj = self.root / "incoming" / f"take-{take}.json"
                if pj.exists():
                    T.trash(src, self.clock())
                    T.trash(pj, self.clock())
            print(f"saveTakeSession: take {take} -> session {sid}", flush=True)
        except Exception as e:                                # the take stays; the half-made session goes
            print(f"saveTakeSession: take {take}: {type(e).__name__}: {e}", flush=True)
            import shutil
            shutil.rmtree(d, ignore_errors=True)
        finally:
            self.saving.pop(take, None)

    # ---------- changes ----------
    def pinTake(self, take, **_):
        """This take is its side's master (the keeper makes it so on its next run)."""
        try:
            with lock(self.root, wait=False):
                hit = self._find(take)
                if hit is None:
                    return err(404, f"no take {take} among the masters (a take waiting for its record can't be chosen yet)")
                p, m = hit
                pin = p.parent / "pin.json"
                tmp = pin.with_suffix(".tmp")
                tmp.write_text(json.dumps({"take": m["take"], "at": _iso(self.clock())}))
                os.replace(tmp, pin)
                return 200, self._changed(p, m, pinned=True, kept=m.get("kept"))
        except Busy:
            return err(409, "the archive keeper is running: try again in a minute")

    def unpinTake(self, take, **_):
        """The keeper chooses the side's master again."""
        try:
            with lock(self.root, wait=False):
                hit = self._find(take)
                if hit is None:
                    return err(404, f"no take {take} among the masters")
                p, m = hit
                if read_pin(p.parent) != m["take"]:
                    return err(409, f"take {take} isn't the one chosen by hand")
                (p.parent / "pin.json").unlink(missing_ok=True)
                return 200, self._changed(p, m, pinned=False, kept=m.get("kept"))
        except Busy:
            return err(409, "the archive keeper is running: try again in a minute")

    def deleteTake(self, take, **_):
        """A spare or an unfiled take, deleted now (audio and manifest). The master, a fill and a pinned take are never
        deleted here, nor a take still recording or being saved as a session."""
        try:
            with lock(self.root, wait=False):
                hit = self._find(take, incoming=True)
                if hit is None:
                    return err(404, f"no take {take}")
                p, m = hit
                unfiled = p.parent == self.root / "incoming"
                if unfiled and (m["audio"].get("chunks") or take in self.saving):
                    return err(409, f"take {take} is {'being saved as a session' if take in self.saving else 'still being recorded'}")
                if not unfiled and (m.get("kept") != "spare" or read_pin(p.parent) == m["take"]):
                    why = "the side's master" if m.get("kept") == "best" else "kept for songs the master lacks" \
                        if m.get("kept") == "fill" else "chosen by hand" if read_pin(p.parent) == m["take"] else "not ranked yet"
                    return err(409, f"take {take} is {why}: only spares are deleted")
                f = p.with_name(m["audio"]["file"])
                size = m["audio"].get("bytes") or (f.stat().st_size if f.exists() else 0)
                now = self.clock()
                T.trash(f, now)
                T.trash(p, now)
                print(f"deleteTake: take {take} ({'unfiled' if unfiled else 'spare'}, {size / 1e6:.0f} MB) -> trash", flush=True)
                return 200, self._changed(p, m, deleted=True, trashed=True, bytes=size)
        except Busy:
            return err(409, "the archive keeper is running: try again in a minute")

    def unfileTake(self, take, body=None, **_):
        """A filed take - any role, the master too - isn't that record: set its play aside, move it back to incoming
        now, then (then = session | delete) keep it as a session or delete it."""
        body = body or {}
        then = body.get("then", "review")
        hit = self._find(take)
        if hit is None:
            return err(404, f"no filed take {take} (an unfiled one is decided on the console's Review page)")
        p, m = hit
        if self.reject is None:
            return err(503, "the archive can't reach the fingerprint store (no admin token): the play can't be set aside")
        was = {"record_id": m.get("record_id"), "side": m.get("side"), "at": _iso(self.clock())}
        try:
            ok, why = self.reject(m["take"], f"not {was['record_id']} side {was['side']}: unfiled by hand")
        except Exception as e:
            return err(503, f"the fingerprint store didn't answer ({type(e).__name__}: {e}): nothing changed")
        if not ok:
            return err(502, f"the fingerprint store refused to set play {m['take']} aside ({why}): nothing changed")
        try:
            with lock(self.root, wait=False):
                hit = self._find(take)
                if hit is None:
                    return err(404, f"take {take} moved meanwhile")
                p, m = hit
                d, inc = p.parent, self.root / "incoming"
                if read_pin(d) == m["take"]:
                    (d / "pin.json").unlink(missing_ok=True)
                inc.mkdir(parents=True, exist_ok=True)
                f = p.with_name(m["audio"]["file"])
                if f.exists():
                    os.replace(f, inc / f.name)
                m.update(kept=None, status="set_aside", unfiled=was, overlong=None, short=None)
                tmp = inc / (p.name + ".tmp")
                tmp.write_text(json.dumps(m, indent=1))
                os.replace(tmp, inc / p.name)
                p.unlink(missing_ok=True)
                try:
                    d.rmdir() if not any(d.iterdir()) else None
                except OSError:
                    pass
        except Busy:
            return err(409, f"play {take} is set aside, but the archive keeper is running: it moves the recording back "
                            "on that run (within 5 minutes); keep or delete it on the Review page then")
        out = {**self._changed(inc / p.name, m, kept=None, pinned=False), "record_id": was["record_id"], "side": was["side"],
               "unfiled": True, "then": then}
        if then == "delete":
            code, res = self.deleteTake(take)
            if code != 200:
                return code, res
            out.update(deleted=True, bytes=res.get("bytes", 0))
        elif then == "session":
            code, res = self.saveTakeSession(take, {"title": body["title"]} if body.get("title") else {})
            if code != 202:
                return code, res
            out["session"] = res["session"]
        return 200, out

    # ---------- trash (decision 98) ----------
    def trash_usage(self):
        return T.usage(self.root)

    def purge_trash(self, everything=False):
        """Delete for good what is past the trash's limits (everything=True: all of it). -> (files, bytes)."""
        with lock(self.root):
            n, b = T.purge(self.root, self.trash_days, self.trash_max_gb * 1e9, self.clock(), everything=everything)
        if n:
            why = "emptied by hand" if everything else f"older than {self.trash_days:g} days or over {self.trash_max_gb:g} GB"
            print(f"trash: {n} file(s), {b / 1e6:.0f} MB deleted for good ({why})", flush=True)
        return n, b

    # ---------- status ----------
    def counts(self):
        if not self.root.is_dir():
            raise FileNotFoundError(2, "no such directory", str(self.root))
        masters = self.root / "masters"
        recs = [d for d in (masters.iterdir() if masters.is_dir() else []) if d.is_dir() and not d.name.startswith(("@", "."))]
        takes = sum(1 for d in recs for _ in d.glob("*/take-*.json"))
        waiting = overlong = 0
        for _, m in self._manifests(self.root / "incoming"):
            waiting += 1
            overlong += bool(m.get("overlong"))
        return len(recs), takes, waiting, overlong


def take_chapters(m, title):
    """Chapters from the songs heard in a take (manifest marks: seconds after the identifier's take start), each at
    its first mention; the first one starts at 0. None heard: one chapter, the title."""
    rec = m.get("recorded") or {}
    off = (rec["take_start"] - rec["start"]) if rec.get("take_start") is not None else 0.0
    total, seen, chs = m["audio"]["seconds"], set(), []
    for x in sorted(m.get("marks") or [], key=lambda x: x.get("t") or 0):
        k = (x.get("artist") or "", x.get("title") or "")
        if not k[1] or k in seen:
            continue
        seen.add(k)
        at = 0.0 if not chs else round(min(max(0.0, x["t"] + off), total), 2)
        chs.append({"start_s": at, "how": "heard", "play_id": None, "index": len(chs), "title": k[1],
                    **({"artist": k[0]} if k[0] else {})})
    chs = chs or [{"start_s": 0.0, "how": "start", "play_id": None, "index": 0, "title": title}]
    for a, b in zip(chs, chs[1:] + [None]):
        a["end_s"] = b["start_s"] if b else total
    return chs


def encode_session(src, d, title, chs):
    """session.flac (a copy), session.mp3 (320k, ID3 chapters), session.cue in folder d."""
    import shutil
    import subprocess
    from .sessions import cue_sheet, ffmetadata
    shutil.copyfile(src, d / "session.flac")
    meta = d / ".meta.txt"
    meta.write_text(ffmetadata(title, chs))
    try:
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(d / "session.flac"), "-f", "ffmetadata",
                        "-i", str(meta), "-map", "0:a", "-map_metadata", "1", "-map_chapters", "1", "-c:a", "libmp3lame",
                        "-b:a", "320k", "-id3v2_version", "3", "-write_xing", "1", str(d / "session.mp3")], check=True)
    finally:
        meta.unlink(missing_ok=True)
    (d / "session.cue").write_text(cue_sheet(title, "session.mp3", chs))


# ---------- HTTP ----------

def routes():
    out = []
    for op in vc.operations():
        if op["component"] != "archive":
            continue
        rx = re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>[^/]+)", re.escape(op["path"]))
        out.append((op["method"], re.compile(f"^{rx}$"), op))
    return out


def component(svc, every_s=60.0, clock=time.monotonic):
    """Status: the archive root readable (red when not: the share is down), with its records, takes and waiting takes;
    yellow while a take the keeper found too long for its side waits for someone to look at it."""
    from needlestack.component import Action, Component
    seen = {"at": None, "v": None, "trash": (0, 0, None)}

    def active():
        if seen["at"] is None or clock() - seen["at"] >= every_s:
            try:
                seen["v"], seen["trash"] = svc.counts(), svc.trash_usage()
            except OSError as e:
                seen["v"] = e
            seen["at"] = clock()
        v = seen["v"]
        if isinstance(v, OSError):
            return "red", f"can't read the archive at {svc.root}: {v.strerror or v}", [("archive", str(svc.root), "red")]
        recs, takes, waiting, overlong = v
        tn, tb, _ = seen["trash"]
        det = [("archive", str(svc.root)), ("records", recs), ("takes", takes),
               ("waiting for their record", waiting - overlong), ("too long for their side", overlong, "yellow" if overlong else None),
               ("trash", f"{tn} file(s), {tb / 1e9:.1f} GB"),
               ("trash kept", f"{svc.trash_days:g} days, at most {svc.trash_max_gb:g} GB (checked every {svc.trash_every_min:g} min)")]
        why = f"{recs} records, {takes} takes" + (f", {waiting - overlong} waiting" if waiting - overlong else "")
        problems = []
        if svc.keeping is not None:
            rows, colour, problem = svc.keeping.details(svc.tz)
            det += rows
            if problem:
                problems.append(problem)
        if overlong:
            problems.insert(0, f"{overlong} take(s) too long for their side, not filed (a set? a skip?)")
        if problems:
            return "yellow", why + "; " + "; ".join(problems), det
        return "green", why, det
    def empty():
        n, b = svc.purge_trash(everything=True)
        seen["at"] = None
        return f"Emptied the trash now: {n} file(s), {b / 1e6:.0f} MB deleted for good." if n else "The trash was already empty."
    acts = [Action("empty-trash", "Empty the trash", run=empty,
                   confirm="Delete everything in the archive's trash for good, now? It can't be undone.")]
    if svc.keeping is not None and svc.keeping.on:
        def keep_now():
            svc.keeping.soon("asked for")
            seen["at"] = None
            return ("Started now: the keeper files and ranks takes" + (", then the library export runs" if svc.keeping.library
                    else "") + ". Done within a few minutes; this status shows the result.")
        acts.insert(0, Action("keep-now", "Keep now" + (" and export" if svc.keeping.library else ""), run=keep_now))
    return Component("archive", active, actions=acts)


def trash_timer(svc, sleep=time.sleep):
    """Decision 98: empty what is past the trash's limits now, then every trash_every_min (runs in a thread)."""
    while True:
        try:
            svc.purge_trash()
        except Exception as e:                            # the share is down, say: next time
            print(f"trash: {type(e).__name__}: {e}", flush=True)
        sleep(svc.trash_every_min * 60)


def make_handler(svc, token=None, comp=None):
    from http.server import BaseHTTPRequestHandler
    from urllib.parse import parse_qs, unquote, urlsplit
    table = routes()
    comp = comp or component(svc)

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "needlestack-archive/0"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body):
            raw = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)

        def _dispatch(self):
            if comp.answer(self, token):
                return
            u = urlsplit(self.path)
            allowed = []
            for method, rx, op in table:
                m = rx.match(u.path)
                if not m:
                    continue
                allowed.append(method)
                if method == self.command or (method == "GET" and self.command == "HEAD"):
                    return self._run(op, {k: unquote(v) for k, v in m.groupdict().items()}, parse_qs(u.query))
            if allowed:
                return self._send(405, {"error": f"use {', '.join(sorted(set(allowed)))}"})
            return self._send(404, {"error": "no such operation"})

        def _run(self, op, kw, query):
            if op["access"] == "admin":
                auth = self.headers.get("Authorization") or ""
                if not token or not hmac.compare_digest(auth, f"Bearer {token}"):
                    return self._send(401, {"error": "admin token required"})
            if op["id"] == "listTakes":
                kw["record_id"] = (query.get("record_id") or [""])[-1][:300]
            if op["request"]:
                n = int(self.headers.get("Content-Length") or 0)
                if n > 65536:
                    return self._send(413, {"error": "too large"})
                try:
                    body = json.loads(self.rfile.read(n) or b"{}") if n else {}
                except ValueError:
                    return self._send(422, {"error": "not JSON"})
                bad = vc.errors(op["request"], body)
                if bad:
                    return self._send(422, {"error": bad[0]})
                kw["body"] = body
            try:
                code, out = getattr(svc, op["id"])(**kw)
            except Exception as e:                        # never leak a traceback; log it
                print(f"{op['id']}: {type(e).__name__}: {e}", flush=True)
                code, out = err(500, "internal error")
            if self.command not in ("GET", "HEAD"):       # decision 98: every change is logged, with who asked
                what = " ".join(f"{k}={v}" for k, v in kw.items() if k != "body")
                body = json.dumps(kw["body"], ensure_ascii=False)[:200] if kw.get("body") else ""
                res = f" {out.get('error')}" if code >= 400 and isinstance(out, dict) else ""
                print(f"change: {op['id']} {what} {body} from {self.client_address[0]} -> {code}{res}".replace("  ", " "),
                      flush=True)
            if code == 200 and isinstance(out, Path):
                return self._sendfile(out)
            self._send(code, out)

        def _sendfile(self, f):
            """The FLAC, or one byte range of it (Range: bytes=a-b, a-, -n) so a player can seek."""
            size = f.stat().st_size
            start, end, code = 0, size - 1, 200
            rng = (self.headers.get("Range") or "").replace(" ", "")
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng)
            if rng and m and (m[1] or m[2]):
                if m[1]:
                    start, end = int(m[1]), min(int(m[2]) if m[2] else size - 1, size - 1)
                else:
                    start = max(0, size - int(m[2]))
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                code = 206
            self.send_response(code)
            self.send_header("Content-Type", "audio/flac")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            if code == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Disposition", f'inline; filename="{f.name}"')
            self.end_headers()
            if self.command == "HEAD":
                return
            try:
                with open(f, "rb") as fh:
                    fh.seek(start)
                    left = end - start + 1
                    while left > 0:
                        b = fh.read(min(1 << 20, left))
                        if not b:
                            break
                        self.wfile.write(b)
                        left -= len(b)
            except (BrokenPipeError, ConnectionResetError):
                pass

        do_GET = do_HEAD = do_POST = do_DELETE = do_PUT = do_PATCH = _dispatch

    return H


def serve(svc, listen="0.0.0.0:8089", token=None, comp=None):
    from http.server import ThreadingHTTPServer
    host, _, port = listen.rpartition(":")
    srv = ThreadingHTTPServer((host or "0.0.0.0", int(port)), make_handler(svc, token, comp))
    srv.daemon_threads = True
    return srv


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m needlestack.archive.server", description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8089"))
    a = ap.parse_args(argv)
    cfg = vc.load_config(a.config)
    token = os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None
    reject = None
    if token:
        from needlestack import cli

        def reject(play, reason):
            code, out = cli.call(cfg["urls"]["prints"], "POST", f"/plays/{play}/reject", {"reason": reason[:200]}, token)
            gone = code == 409 and "already set aside" in str((out or {}).get("error", ""))    # set aside before
            return 200 <= code < 300 or gone, f"{code} {(out or {}).get('error', '')}".strip()
    svc = ArchiveService(cfg, reject=reject)
    import threading

    from .keeping import Keeping
    svc.keeping = Keeping(cfg, log=lambda s: print(s, flush=True))
    threading.Thread(target=trash_timer, args=(svc,), daemon=True, name="trash").start()
    threading.Thread(target=svc.keeping.loop, daemon=True, name="keeper").start()
    srv = serve(svc, a.listen, token)
    k = svc.keeping
    print(f"archive on {a.listen}, root {svc.root}, admin {'on' if token else 'OFF (no NEEDLESTACK_ADMIN_TOKEN): reads only'}, "
          f"keeper {f'every {k.every_min:g} min' + (f', export to {k.library}' if k.library else '') if k.on else 'off'}",
          flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
