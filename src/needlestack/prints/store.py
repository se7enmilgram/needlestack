"""The fingerprint store's library (docs/prints.md).

Tables: sides, side_tracks, plays, play_tracks, fingerprints, held_fingerprints, hash_counts, play_keys (openPlay
keys, batch numbers, closing answers), outbox (events for web-api), id_log, segment_stats, meta. `meta` holds
`schema` = SCHEMA_VERSION; a database of any other schema is refused, never changed in place.

Play ids are never handed out twice (every component keys on them forever): `plays` is AUTOINCREMENT, and the highest
id ever given is also kept beside the database in `<db>.highwater`, which backups don't copy; on open the store
starts numbering above it, so a restored (older) database can't reuse the ids given since its snapshot.
"""
from __future__ import annotations

import collections
import contextlib
import hashlib
import json
import re
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from needlestack import durable
from needlestack.identifier import quality as judging
from needlestack.identifier.titles import hit, keys as title_keys

from . import index
from .index import STEP_S

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS sides (
  id INTEGER PRIMARY KEY, record_id TEXT NOT NULL, side TEXT NOT NULL, rpm INTEGER, created REAL NOT NULL,
  UNIQUE (record_id, side));
CREATE TABLE IF NOT EXISTS side_tracks (
  side_id INTEGER NOT NULL REFERENCES sides(id) ON DELETE CASCADE, pos INTEGER NOT NULL, position TEXT,
  artist TEXT, title TEXT NOT NULL, shazam_key TEXT, isrc TEXT, length_s REAL, PRIMARY KEY (side_id, pos));
CREATE TABLE IF NOT EXISTS plays (
  id INTEGER PRIMARY KEY AUTOINCREMENT, side_id INTEGER REFERENCES sides(id) ON DELETE SET NULL, started REAL NOT NULL,
  duration_s REAL, speed REAL, fp_count INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'building' CHECK (status IN ('building', 'labelled', 'pending', 'rejected')),
  note TEXT, quality TEXT, qscore REAL, rejected_at REAL, marks TEXT, joined_into INTEGER);
CREATE INDEX IF NOT EXISTS plays_side ON plays(side_id, status);
CREATE INDEX IF NOT EXISTS plays_status ON plays(status, started);
CREATE TABLE IF NOT EXISTS play_tracks (
  play_id INTEGER NOT NULL REFERENCES plays(id) ON DELETE CASCADE, start_t REAL NOT NULL, end_t REAL, pos INTEGER,
  artist TEXT, title TEXT, shazam_key TEXT, source TEXT NOT NULL, quality TEXT, PRIMARY KEY (play_id, start_t));
CREATE TABLE IF NOT EXISTS held_fingerprints (
  hash INTEGER NOT NULL, play_id INTEGER NOT NULL, t INTEGER NOT NULL, PRIMARY KEY (play_id, t, hash)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS hash_counts (hash INTEGER PRIMARY KEY, n INTEGER NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS fingerprints (
  hash INTEGER NOT NULL, play_id INTEGER NOT NULL, t INTEGER NOT NULL, PRIMARY KEY (hash, play_id, t)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS play_keys (
  key TEXT PRIMARY KEY, play_id INTEGER NOT NULL UNIQUE, next_seq INTEGER NOT NULL DEFAULT 0, updated REAL NOT NULL,
  closed TEXT);
CREATE TABLE IF NOT EXISTS outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS id_log (
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, source TEXT NOT NULL, play_id INTEGER, t REAL, match_play INTEGER,
  match_t REAL, speed REAL, score INTEGER, second INTEGER, ms REAL, result TEXT);
CREATE INDEX IF NOT EXISTS id_log_ts ON id_log(ts);
CREATE TABLE IF NOT EXISTS segment_stats (
  play_id INTEGER NOT NULL, seg INTEGER NOT NULL, chances INTEGER NOT NULL DEFAULT 0, wins INTEGER NOT NULL DEFAULT 0,
  last_win REAL, last_chance REAL, PRIMARY KEY (play_id, seg)) WITHOUT ROWID;
"""
SCHEMA_VERSION = "2"
SOURCE_RANK = {"gap": 0, "recognizer": 1, "local": 2, "length": 3, "manual": 0}   # most precise first
LEN_K_RANGE = (0.9, 1.1)
PROVISIONAL_HOLD = ("short", "long", "cut", "assumed")
RETAIN_MIN_S = 60
SET_ASIDE = "set aside by hand"     # reject()'s note: a person's choice, not the judge's
JOIN_GAP_S = 120                    # join(): a later play starts at most this long after the earlier one ended


def archive_status(status, note, side_known, duration_s):
    """A play's status for the archive keeper (archive_index)."""
    note = note or ""
    if status == "rejected" and note.startswith("joined into"):
        return "joined"
    if status == "building":
        return "recording"
    if status == "rejected" and note.startswith(SET_ASIDE):
        return "set_aside"
    if side_known:
        return "labelled" if status == "labelled" and not note.startswith("provisional:") else "provisional"
    if status == "pending":
        return "suspect" if note.startswith("suspect:") else "pending"
    return "unknown" if (duration_s or 0) >= RETAIN_MIN_S and "too short" not in note else "rejected"


class Refused(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


def _letter(n):
    m = re.match(r"[A-Za-z]+", n or "")
    return m.group(0).upper() if m else None


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


class PrintStore:
    def __init__(self, path, *, engine="olaf", keep=3, retain_days=180, pending_days=365, id_log_days=90,
                 clock=time.time,
                 events=True, speed_prior=True, speed_prior_min=20, speed_prior_share=0.95, segment_s=10):
        self.engine, self.keep, self.clock, self.events = engine, keep, clock, events
        self.speed_prior, self.speed_prior_min, self.speed_prior_share = speed_prior, speed_prior_min, speed_prior_share
        self.segment_s = segment_s
        self.retain_days, self.pending_days, self.id_log_days = retain_days, pending_days, id_log_days
        self.lock = threading.RLock()
        self._depth = 0
        self.c = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
        self.c.row_factory = sqlite3.Row
        self.c.execute("PRAGMA journal_mode = WAL")
        tables = {r[0] for r in self.c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if tables:
            v = self.c.execute("SELECT v FROM meta WHERE k = 'schema'").fetchone() if "meta" in tables else None
            if not v or v[0] != SCHEMA_VERSION:
                raise RuntimeError(f"{path}: not a prints library of schema {SCHEMA_VERSION} "
                                   f"(found {v[0] if v else 'no schema version'})")
        self.c.executescript(SCHEMA)
        self.c.execute("INSERT OR IGNORE INTO meta (k, v) VALUES ('schema', ?)", (SCHEMA_VERSION,))
        self._hw = None if str(path) == ":memory:" else Path(f"{path}.highwater")
        self._seed_ids()
        self.c.commit()
        self._rare = {"at": 0.0, "max": None}
        self._gone = []
        self._speeds = json.loads(self._meta("speed_window") or "[]")   # speeds of recent confident matches
        self._speeds_dirty = False
        self._segs = {}                                                  # (play, seg) -> [chances, wins, last win, last chance]

    @contextlib.contextmanager
    def _tx(self):
        """Every write: under the lock, committed when the outermost one finishes, rolled back on any exception (a
        Refused, a bug, a full disk): nothing is ever left half-written for the next call to commit."""
        with self.lock:
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if not self._depth and self.c.in_transaction:
                    self.c.rollback()
                raise
            self._depth -= 1
            if not self._depth and self.c.in_transaction:
                try:
                    self.c.commit()
                except BaseException:                # a commit that fails (a full disk) leaves nothing open either
                    if self.c.in_transaction:
                        self.c.rollback()
                    raise

    # ---------- play ids ----------
    def _seed_ids(self):
        """Number new plays above the highest id this database or its high-water file has ever seen."""
        try:
            hw = int(self._hw.read_text()) if self._hw else 0
        except (OSError, ValueError):
            hw = 0
        seq = self.one("SELECT seq FROM sqlite_sequence WHERE name = 'plays'")
        top = max(hw, seq[0] if seq else 0, self.one("SELECT coalesce(max(id), 0) FROM plays")[0])
        if seq is None:
            self.c.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('plays', ?)", (top,))
        elif top > seq[0]:
            self.c.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'plays'", (top,))
        self._mark(top)

    def _mark(self, pid):
        if self._hw and pid:
            durable.write_text(self._hw, str(pid))      # fsynced: a power cut can't leave it empty (and ids reused)

    def _new_play(self, started):
        pid = self.c.execute("INSERT INTO plays (started) VALUES (?)", (started,)).lastrowid
        self._mark(pid)     # before the commit: a crash between leaves the file ahead, never behind
        return pid

    # ---------- helpers ----------
    def one(self, sql, args=()):
        with self.lock:                          # the connection is shared by threads: reads take the lock too
            return self.c.execute(sql, args).fetchone()

    def _meta(self, k, v=None):
        if v is None:
            r = self.one("SELECT v FROM meta WHERE k = ?", (k,))
            return r[0] if r else None
        self.c.execute("INSERT INTO meta (k, v) VALUES (?, ?) ON CONFLICT (k) DO UPDATE SET v = excluded.v", (k, v))

    def emit(self, typ, data):
        if not self.events:
            return
        self.c.execute("INSERT INTO outbox (body) VALUES (?)",
                       (json.dumps({"v": 1, "type": typ, "source": "prints", "data": data}),))

    def outbox_peek(self, limit=100):
        with self.lock:
            rows = self.c.execute("SELECT id, body FROM outbox ORDER BY id LIMIT ?", (limit,)).fetchall()
        return [(r[0], json.loads(r[1])) for r in rows]

    def outbox_done(self, oid):
        with self._tx():
            self.c.execute("DELETE FROM outbox WHERE id = ?", (oid,))

    def labelled_count(self):
        return self.one("SELECT count(*) FROM plays WHERE status = 'labelled'")[0]

    def stats(self):
        with self.lock:
            return {r[0]: r[1] for r in self.c.execute("SELECT status, count(*) FROM plays GROUP BY status")}

    # ---------- the play lifecycle ----------
    def open_play(self, key, started_ts, engine):
        with self._tx():
            name, version = engine["name"], engine["version"]
            if name != self.engine:
                raise Refused(409, f"this store indexes {self.engine} prints, not {name}")
            have = self._meta("engine_version")
            if have and have != version:
                raise Refused(409, f"this store indexes {name} {have} prints, not {version}")
            if not have:
                self._meta("engine", name)
                self._meta("engine_version", version)
            r = self.one("SELECT p.play_id, p.next_seq, t.fp_count FROM play_keys p JOIN plays t ON t.id = p.play_id "
                         "WHERE p.key = ?", (key,))
            if r:
                return {"play_id": r[0], "created": False, "fp_count": r[2], "next_seq": r[1]}
            pid = self._new_play(started_ts)
            self.c.execute("INSERT INTO play_keys (key, play_id, updated) VALUES (?, ?, ?)", (key, pid, self.clock()))
            return {"play_id": pid, "created": True, "fp_count": 0, "next_seq": 0}

    def _building(self, play_id):
        t = self.one("SELECT status FROM plays WHERE id = ?", (play_id,))
        if t is None:
            raise Refused(404, f"no play {play_id}")
        p = self.one("SELECT next_seq, closed FROM play_keys WHERE play_id = ?", (play_id,))
        return t[0], p

    def add_prints(self, play_id, seq, prints):
        with self._tx():
            status, p = self._building(play_id)
            if status != "building" or p is None:
                raise Refused(409, f"play {play_id} is {status}: it takes no prints")
            if seq < p["next_seq"]:                               # a retry of a stored batch
                fp = self.one("SELECT fp_count FROM plays WHERE id = ?", (play_id,))[0]
                return {"play_id": play_id, "fp_count": fp, "next_seq": p["next_seq"]}
            if seq > p["next_seq"]:
                raise Refused(409, f"batch {p['next_seq']} is missing")
            rows = [(index.fp_hash(*r), play_id, r[0]) for r in prints]
            n = self.c.executemany("INSERT OR IGNORE INTO fingerprints (hash, play_id, t) VALUES (?, ?, ?)",
                                   rows).rowcount
            last = max((r[0] for r in prints), default=0) * STEP_S
            self.c.execute("UPDATE plays SET fp_count = fp_count + ?, duration_s = max(coalesce(duration_s, 0), ?) "
                           "WHERE id = ?", (max(n, 0), last, play_id))
            self.c.execute("UPDATE play_keys SET next_seq = next_seq + 1, updated = ? WHERE play_id = ?",
                           (self.clock(), play_id))
            fp = self.one("SELECT fp_count FROM plays WHERE id = ?", (play_id,))[0]
            return {"play_id": play_id, "fp_count": fp, "next_seq": seq + 1}

    def close_play(self, play_id, duration_s, marks, record=None, side=None, how=None, reason=None):
        """-> play_closed. record = the catalog album dict, or None (pending)."""
        with self._tx():
            status, p = self._building(play_id)
            if status != "building":
                if p is not None and p["closed"]:
                    return json.loads(p["closed"])                # a retry: the same answer
                raise Refused(409, f"play {play_id} is {status}, not building")
            self._gone = []
            self.c.execute("UPDATE plays SET duration_s = ? WHERE id = ?", (duration_s, play_id))
            pm = [self._stored_mark(m) for m in marks]
            if reason:
                self._finish(play_id, "rejected", note=reason)
                self.emit("play.rejected", self._rejected_data(play_id, reason))
                out = {"play_id": play_id, "status": "rejected"}
            elif record is None:
                self._finish(play_id, "pending", note="record unknown")
                self._save_marks(play_id, pm)
                out = {"play_id": play_id, "status": "pending"}
            else:
                out = self._label(play_id, record, pm, side, how or "local")
            if p is not None:
                self.c.execute("UPDATE play_keys SET closed = ?, updated = ? WHERE play_id = ?",
                               (json.dumps(out), self.clock(), play_id))
            return out

    @staticmethod
    def _stored_mark(m):
        return {"t": m["start_t"], "source": m["source"], "title": m.get("title"), "artist": m.get("artist"),
                "key": m.get("shazam_key")}

    def _finish(self, play_id, status, side_id=None, note=None):
        self.c.execute("UPDATE plays SET status = ?, side_id = ?, note = ? WHERE id = ?", (status, side_id, note, play_id))
        if status == "rejected":
            self._retire(play_id)

    def _save_marks(self, play_id, marks):
        self.c.execute("UPDATE plays SET marks = ? WHERE id = ?", (json.dumps(marks, ensure_ascii=False), play_id))

    def _rejected_data(self, play_id, reason):
        r = self.one("SELECT rejected_at, fp_count FROM plays WHERE id = ?", (play_id,))
        d = {"play_id": play_id, "reason": reason[:200] or "rejected"}
        if r and r[0] and self.one("SELECT 1 FROM plays WHERE id = ? AND duration_s >= ?", (play_id, RETAIN_MIN_S)):
            d["retained_until"] = _iso(r[0] + self.retain_days * 86400)
        return d

    # ---------- labelling ----------
    def _label(self, play_id, rec, marks, side_hint, how):
        """File a play under one side of catalog record rec, judge it, settle it. -> play_closed."""
        tracks = rec.get("tracks") or []
        keyset = [title_keys(t.get("title")) for t in tracks]
        songs = {}
        for m in marks:
            if not m.get("title"):
                continue
            i = next((j for j, k in enumerate(keyset) if hit(m["title"], against=k) == 2),
                     next((j for j, k in enumerate(keyset) if hit(m["title"], against=k) == 1), None))
            if i is None:
                continue
            cur = songs.get(i)
            if cur is None or SOURCE_RANK.get(m["source"], 9) < SOURCE_RANK.get(cur["source"], 9):
                songs[i] = dict(m)
            elif m.get("key") and not cur.get("key"):
                cur["key"] = m["key"]
        gaps = sorted(m["t"] for m in marks if not m.get("title"))
        if not songs and side_hint:
            # nothing named (local only, a first play): the person said which side; its tracks follow the gaps
            idx = [i for i, t in enumerate(tracks) if _letter(t.get("n")) == side_hint] if not side_hint.startswith("?") \
                else list(range(len(tracks)))
            for t0, i in zip(gaps, idx):
                songs[i] = {"t": t0, "source": "gap", "title": tracks[i].get("title"), "artist": rec.get("artist"),
                            "key": None}
        if not songs:
            self._finish(play_id, "pending", note=f"nothing matched {rec.get('title')}")
            self._save_marks(play_id, marks)
            return {"play_id": play_id, "status": "pending"}
        for m in songs.values():                                 # a heard song starts at the gap nearest it
            near = [g for g in gaps if abs(g - m["t"]) <= 5]
            if near and m["source"] != "gap":
                m["t"], m["source"] = min(near, key=lambda g: abs(g - m["t"])), "gap"
        letters = [x for x in (_letter(tracks[i].get("n")) for i in songs) if x]
        rid = str(rec["id"])
        if letters:
            side = collections.Counter(letters).most_common(1)[0][0]
            on_side = [i for i, t in enumerate(tracks) if _letter(t.get("n")) == side]
        else:
            side = side_hint if side_hint and side_hint.startswith("?") else self._unknown_side(rid, sorted(songs), play_id)
            on_side = list(range(len(tracks)))
        row = self.one("SELECT id FROM sides WHERE record_id = ? AND side = ?", (rid, side))
        side_id = row[0] if row else self.c.execute(
            "INSERT INTO sides (record_id, side, rpm, created) VALUES (?, ?, ?, ?)",
            (rid, side, rec.get("rpm"), self.clock())).lastrowid
        pos_of = {i: pos for pos, i in enumerate(on_side, 1)}
        duration = self.one("SELECT duration_s FROM plays WHERE id = ?", (play_id,))[0] or 0.0
        starts = sorted((m["t"], i, m) for i, m in songs.items() if i in pos_of)
        starts += fill_from_lengths(starts, tracks, on_side, duration, gaps)
        starts.sort(key=lambda x: x[0])
        used = {i for _, i, _ in starts}
        for i in on_side:
            if not letters and i not in used:                    # a "?N" side lists only the tracks heard on it
                continue
            t, m = tracks[i], songs.get(i) or {}
            self.c.execute(
                "INSERT INTO side_tracks (side_id, pos, position, artist, title, shazam_key, length_s) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (side_id, pos) DO UPDATE SET title = excluded.title, "
                "position = excluded.position, shazam_key = COALESCE(excluded.shazam_key, side_tracks.shazam_key), "
                "length_s = COALESCE(excluded.length_s, side_tracks.length_s)",
                (side_id, pos_of[i], t.get("n"), rec.get("artist"), t.get("title"), m.get("key"), t.get("len")))
        self.c.execute("DELETE FROM play_tracks WHERE play_id = ?", (play_id,))
        for j, (t0, i, m) in enumerate(starts):
            end = starts[j + 1][0] if j + 1 < len(starts) else duration
            self.c.execute(
                "INSERT OR REPLACE INTO play_tracks (play_id, start_t, end_t, pos, artist, title, shazam_key, source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (play_id, round(t0, 2), round(end, 2), pos_of[i], rec.get("artist"), tracks[i].get("title"),
                 m.get("key"), m["source"]))
        note = f"{rec.get('artist')} — {rec.get('title')} side {side}"
        self._finish(play_id, "labelled", side_id=side_id, note=note)
        q = self.assess(play_id)
        self.c.execute("UPDATE plays SET status = 'pending' WHERE id = ?", (play_id,))   # uncounted until settled
        self._settle(play_id, q, note)
        status = self.one("SELECT status, note FROM plays WHERE id = ?", (play_id,))
        st = "provisional" if status[0] == "labelled" and (status[1] or "").startswith("provisional:") else status[0]
        if status[0] == "labelled":
            self.emit("play.labelled", {"play_id": play_id, "record_id": rid, "side": side, "how": how})
        for gone in self._gone:
            self.emit("play.rejected", self._rejected_data(gone, "superseded by better / newer plays"))
        return {"play_id": play_id, "status": st, "quality": q["verdict"], "coverage": q["coverage"],
                "qscore": q["qscore"], "record_id": rid, "side": side,
                "tracks": [{k: t[k] for k in ("pos", "start_t", "verdict") if t.get(k) is not None}
                           for t in q["tracks_out"]],
                "reasons": q["reasons"], "superseded": list(self._gone)}

    def _unknown_side(self, record_id, idxs, play_id):
        """The "?N" side whose identified tracks overlap most, else the next unused one."""
        lo, hi = min(idxs), max(idxs)
        ranges = {r[0]: (r[1], r[2]) for r in self.c.execute(
            "SELECT s.side, min(tt.pos) - 1, max(tt.pos) - 1 FROM sides s "
            "JOIN plays k ON k.side_id = s.id AND k.status IN ('labelled', 'pending') AND k.id IS NOT ? "
            "JOIN play_tracks tt ON tt.play_id = k.id AND tt.source != 'length' AND tt.pos IS NOT NULL "
            "WHERE s.record_id = ? AND s.side LIKE '?_%' GROUP BY s.side", (play_id, record_id))}
        over = [(min(hi, b) - max(lo, a) + 1, name) for name, (a, b) in ranges.items() if min(hi, b) >= max(lo, a)]
        if over:
            return max(over)[1]
        names = {r[0] for r in self.c.execute("SELECT side FROM sides WHERE record_id = ? AND side LIKE '?_%'",
                                              (record_id,))}
        n = 1
        while f"?{n}" in names:
            n += 1
        return f"?{n}"

    # ---------- judging ----------
    def assess(self, play_id):
        """Judge a play's tracks (needlestack.identifier.quality) and store the verdict on it and its tracks."""
        tk = self.one("SELECT side_id, duration_s FROM plays WHERE id = ?", (play_id,))
        side = self.one("SELECT side FROM sides WHERE id = ?", (tk[0],))
        side_tracks = [{"pos": r[0], "len": r[1]} for r in
                       self.c.execute("SELECT pos, length_s FROM side_tracks WHERE side_id = ?", (tk[0],))]
        rows = self.c.execute("SELECT start_t, end_t, pos, title, source FROM play_tracks WHERE play_id = ? "
                              "ORDER BY start_t", (play_id,)).fetchall()
        q = judging.judge(side[0] if side else None, side_tracks,
                          [{"pos": r["pos"], "start_t": r["start_t"], "end_t": r["end_t"],
                            "source": r["source"]} for r in rows], tk[1])
        titles = {r["pos"]: r["title"] for r in rows}
        for t in q["tracks"]:
            if t["verdict"] != "inferred":
                self.c.execute("UPDATE play_tracks SET quality = ? WHERE play_id = ? AND start_t = ?",
                               (t["verdict"], play_id, t["start_t"]))
        stored = {"verdict": q["verdict"], "coverage": q["coverage"], "qscore": q["qscore"], "reasons": q["reasons"],
                  "tracks": [[t["pos"], titles.get(t["pos"]), t["verdict"]] for t in q["tracks"]]}
        self.c.execute("UPDATE plays SET quality = ?, qscore = ? WHERE id = ?", (json.dumps(stored), q["qscore"], play_id))
        return {**q, "tracks_out": q["tracks"]}

    def _trusted_play(self, side_id, exclude=None):
        return self.one("SELECT 1 FROM plays WHERE side_id = ? AND status = 'labelled' AND id IS NOT ? AND "
                        "coalesce(note, '') NOT LIKE 'provisional:%'", (side_id, exclude)) is not None

    def _settle(self, play_id, q, note):
        """Apply a verdict to an uncounted play: clean / partial -> labelled; suspect -> provisional when the side has
        no trusted play, else pending."""
        side_id = self.one("SELECT side_id FROM plays WHERE id = ?", (play_id,))[0]
        if q["verdict"] == "suspect":
            why = "; ".join(q["reasons"])[:250]
            if not self._trusted_play(side_id, play_id):
                self.c.execute("UPDATE plays SET status = 'labelled', note = ? WHERE id = ?",
                               (f"provisional: {why} || {note}", play_id))
                self.hold(play_id, PROVISIONAL_HOLD)
                if self.one("SELECT 1 FROM fingerprints WHERE play_id = ? LIMIT 1", (play_id,)):
                    self._count(play_id, +1)
                    self._supersede(side_id)
                    return
                self.unhold(play_id)
            self.c.execute("UPDATE plays SET status = 'pending', note = ? WHERE id = ?",
                           (f"suspect: {why} || {note}", play_id))
            return
        self.c.execute("UPDATE plays SET status = 'labelled', note = ? WHERE id = ?", (note, play_id))
        self.hold(play_id)
        self._count(play_id, +1)
        self._supersede(side_id)

    def _supersede(self, side_id):
        """Keep the best `keep` labelled plays of a side (qscore, then newest); a trusted play retires provisional ones."""
        if self._trusted_play(side_id):
            for (tid,) in self.c.execute("SELECT id FROM plays WHERE side_id = ? AND status = 'labelled' AND "
                                         "note LIKE 'provisional:%'", (side_id,)).fetchall():
                self._drop(tid, "superseded by a clean play (was provisional)")
                self._gone.append(tid)
        for (tid,) in self.c.execute("SELECT id FROM plays WHERE side_id = ? AND status = 'labelled' "
                                     "ORDER BY coalesce(qscore, 1.0) DESC, started DESC, id DESC LIMIT -1 OFFSET ?",
                                     (side_id, self.keep)).fetchall():
            self._drop(tid, "superseded by better / newer plays")
            self._gone.append(tid)

    def hold(self, play_id, quals=("short", "long", "cut")):
        """Prints of doubtful tracks out of matching (kept in held_fingerprints)."""
        for r in self.c.execute(f"SELECT start_t, end_t FROM play_tracks WHERE play_id = ? AND quality IN "
                                f"({','.join('?' * len(quals))})", (play_id, *quals)).fetchall():
            lo, hi = max(0.0, r[0]) / STEP_S, (r[1] if r[1] is not None else 1e9) / STEP_S
            self.c.execute("INSERT OR IGNORE INTO held_fingerprints SELECT hash, play_id, t FROM fingerprints "
                           "WHERE play_id = ? AND t >= ? AND t < ?", (play_id, lo, hi))
            self.c.execute("DELETE FROM fingerprints WHERE play_id = ? AND t >= ? AND t < ?", (play_id, lo, hi))

    def unhold(self, play_id):
        self.c.execute("INSERT OR IGNORE INTO fingerprints SELECT hash, play_id, t FROM held_fingerprints "
                       "WHERE play_id = ?", (play_id,))
        self.c.execute("DELETE FROM held_fingerprints WHERE play_id = ?", (play_id,))

    def _count(self, play_id, sign):
        """A labelled play's hashes in (+1) or out of (-1) hash_counts. Before its prints are deleted."""
        if sign > 0:
            self.c.execute("INSERT INTO hash_counts (hash, n) SELECT hash, count(*) FROM fingerprints WHERE play_id = ? "
                           "GROUP BY hash ON CONFLICT (hash) DO UPDATE SET n = n + excluded.n", (play_id,))
        else:
            self.c.execute("UPDATE hash_counts SET n = n - (SELECT count(*) FROM fingerprints f WHERE f.play_id = ? "
                           "AND f.hash = hash_counts.hash) WHERE hash IN (SELECT hash FROM fingerprints WHERE play_id = ?)",
                           (play_id, play_id))
            self.c.execute("DELETE FROM hash_counts WHERE n <= 0")
        self._rare["at"] = 0.0

    def _retire(self, play_id):
        """Just rejected: stamp it; keep prints / marks retain_days unless it's a blip."""
        self.c.execute("UPDATE plays SET rejected_at = ? WHERE id = ?", (self.clock(), play_id))
        d = self.one("SELECT duration_s FROM plays WHERE id = ?", (play_id,))[0]
        if (d or 0) < RETAIN_MIN_S:
            for table in ("fingerprints", "held_fingerprints", "play_tracks"):
                self.c.execute(f"DELETE FROM {table} WHERE play_id = ?", (play_id,))

    def _drop(self, play_id, note):
        st = self.one("SELECT status FROM plays WHERE id = ?", (play_id,))[0]
        if st == "labelled":
            self._count(play_id, -1)
        self.c.execute("UPDATE plays SET status = 'rejected', note = ? WHERE id = ?", (note, play_id))
        self._retire(play_id)

    # ---------- later decisions ----------
    def label_play(self, play_id, rec, side=None, how="manual"):
        """A person (or the catalog answering a question) says what a play was. -> play_closed."""
        with self._tx():
            r = self.one("SELECT status, side_id, marks FROM plays WHERE id = ?", (play_id,))
            if r is None:
                raise Refused(404, f"no play {play_id}")
            if r["status"] == "building":
                raise Refused(409, f"play {play_id} is still playing")
            self._gone = []
            if r["side_id"] is not None and r["status"] in ("labelled", "pending"):
                self._detach_one(play_id, "re-filed by hand")
                r = self.one("SELECT status, side_id, marks FROM plays WHERE id = ?", (play_id,))
            marks = json.loads(r["marks"] or "[]")
            if not marks and not side:
                raise Refused(409, f"play {play_id} has nothing heard to file: say which side it was")
            self.c.execute("UPDATE plays SET status = 'pending', rejected_at = NULL WHERE id = ?", (play_id,))
            out = self._label(play_id, rec, marks, side, how)
            if out["status"] == "pending" and "record_id" not in out:
                raise Refused(409, f"nothing heard on play {play_id} is on {rec.get('title')}: say which side it was")
            return out

    def reject(self, play_id, why=None):
        """A person sets a play aside (a skip, a dirty record): like a supersede, its prints stop counting and are kept
        retain_days (restore() brings it back). -> play_ref."""
        with self._tx():
            r = self.one("SELECT status FROM plays WHERE id = ?", (play_id,))
            if r is None:
                raise Refused(404, f"no play {play_id}")
            if r["status"] in ("building", "rejected"):
                raise Refused(409, f"play {play_id} is {'still playing' if r['status'] == 'building' else 'already set aside'}")
            note = f"{SET_ASIDE}: {why}" if why else SET_ASIDE
            self._drop(play_id, note[:300])
            self.emit("play.rejected", self._rejected_data(play_id, note))
            return {"play_id": play_id}

    def _marks_of(self, play_id):
        return [{"t": m["start_t"], "source": "gap" if m["source"] == "gap" else "recognizer",
                 "title": m["title"], "artist": m["artist"], "key": m["shazam_key"]}
                for m in self.c.execute("SELECT * FROM play_tracks WHERE play_id = ? AND source != 'length' "
                                        "ORDER BY start_t", (play_id,))]

    def _detach_one(self, play_id, why):
        r = self.one("SELECT status, side_id FROM plays WHERE id = ?", (play_id,))
        if r["status"] == "labelled":
            self._count(play_id, -1)
        self.unhold(play_id)
        marks = self._marks_of(play_id)
        self.c.execute("DELETE FROM play_tracks WHERE play_id = ?", (play_id,))
        self.c.execute("UPDATE plays SET status = 'pending', side_id = NULL, qscore = NULL, quality = NULL, marks = ?, "
                       "note = ? WHERE id = ?", (json.dumps(marks, ensure_ascii=False), f"detached: {why}", play_id))
        if r["side_id"] is not None and not self.one("SELECT 1 FROM plays WHERE side_id = ?", (r["side_id"],)):
            self.c.execute("DELETE FROM side_tracks WHERE side_id = ?", (r["side_id"],))
            self.c.execute("DELETE FROM sides WHERE id = ?", (r["side_id"],))

    def detach(self, record_id, why="left the catalog"):
        """Every labelled / pending play of a record back to unattributed. -> record_detached."""
        with self._tx():
            ids = [r[0] for r in self.c.execute(
                "SELECT k.id FROM plays k JOIN sides s ON s.id = k.side_id WHERE s.record_id = ? "
                "AND k.status IN ('labelled', 'pending')", (str(record_id),)).fetchall()]
            for tid in ids:
                self._detach_one(tid, why)
            out = {"record_id": str(record_id), "plays": len(ids), "reason": why}
            if ids:
                self.emit("record.detached", out)
            return out

    def restore(self, play_id):
        """A retained rejected play back, re-judged like a fresh label. -> play_ref."""
        with self._tx():
            r = self.one("SELECT status, side_id, note FROM plays WHERE id = ?", (play_id,))
            if r is None:
                raise Refused(404, f"no play {play_id}")
            if r["status"] != "rejected":
                raise Refused(404, f"play {play_id} is {r['status']}, not rejected")
            n = self.one("SELECT (SELECT count(*) FROM fingerprints WHERE play_id = ?) + "
                         "(SELECT count(*) FROM held_fingerprints WHERE play_id = ?)", (play_id, play_id))[0]
            if not n:
                raise Refused(410, f"play {play_id}'s prints are no longer retained")
            self._gone = []
            note = re.sub(r"^(suspect|provisional): .*? \|\| ", "", r["note"] or "")
            self.c.execute("UPDATE plays SET status = 'pending', rejected_at = NULL WHERE id = ?", (play_id,))
            if r["side_id"] is not None:
                self.unhold(play_id)
                q = self.assess(play_id)
                self._settle(play_id, q, f"restored (was: {note})" if note else "restored")
            self.emit("play.restored", {"play_id": play_id})
            for gone in self._gone:
                self.emit("play.rejected", self._rejected_data(gone, "superseded by better / newer plays"))
            return {"play_id": play_id}

    def purge(self):
        """Rejected plays past retain_days and pending ones past pending_days: gone. Labelled plays never. The lookup
        log (id_log) keeps id_log_days. -> plays removed."""
        with self._tx():
            now = self.clock()
            cut, pcut = now - self.retain_days * 86400, now - max(self.retain_days, self.pending_days) * 86400
            old = [r[0] for r in self.c.execute(
                "SELECT id FROM plays WHERE (status = 'rejected' AND coalesce(rejected_at, started) < ?) "
                "OR (status = 'pending' AND started < ?)", (cut, pcut))]
            for tid in old:
                for table in ("fingerprints", "held_fingerprints", "play_tracks"):
                    self.c.execute(f"DELETE FROM {table} WHERE play_id = ?", (tid,))
                self.c.execute("DELETE FROM play_keys WHERE play_id = ?", (tid,))
                self.c.execute("DELETE FROM segment_stats WHERE play_id = ?", (tid,))
                self.c.execute("DELETE FROM plays WHERE id = ?", (tid,))
            self.c.execute("DELETE FROM id_log WHERE ts < ?", (now - self.id_log_days * 86400,))
            return len(old)

    def abandon_stale(self, idle_s=3600):
        """Plays left building with no prints for idle_s (the identifier went away mid-side): rejected."""
        with self._tx():
            ids = [r[0] for r in self.c.execute(
                "SELECT t.id FROM plays t LEFT JOIN play_keys p ON p.play_id = t.id WHERE t.status = 'building' "
                "AND coalesce(p.updated, t.started) < ?", (self.clock() - idle_s,))]
            for tid in ids:
                self._finish(tid, "rejected", note="unfinished (the identifier went away)")
                self.emit("play.rejected", self._rejected_data(tid, "unfinished"))
            return ids

    def list_plays(self, status=None, limit=200, record_id=None):
        """Plays newest first. record_id: only that record's (every one), each with its prints count, and for a
        rejected one why and until when restore() can bring it back."""
        with self._tx():
            st = {"provisional": "labelled"}.get(status, status)
            where, args = [], []
            if st:
                where.append("k.status = ?")
                args.append(st)
            if record_id:
                where.append("s.record_id = ?")
                args.append(record_id)
                limit = max(limit, 10000)
            rows = self.c.execute(
                "SELECT k.*, s.record_id, s.side FROM plays k LEFT JOIN sides s ON s.id = k.side_id " +
                ("WHERE " + " AND ".join(where) + " " if where else "") + "ORDER BY k.id DESC LIMIT ?",
                (*args, limit)).fetchall()
            out = []
            for r in rows:
                if r["joined_into"] is not None:                     # part of another play now
                    continue
                prov = r["status"] == "labelled" and (r["note"] or "").startswith("provisional:")
                if status == "provisional" and not prov or status == "labelled" and prov:
                    continue
                p = {"play_id": r["id"], "started": _iso(r["started"]), "duration_s": round(r["duration_s"] or 0.0, 1),
                     "status": "provisional" if prov else r["status"], "tracks": []}
                if r["quality"]:
                    p["quality"] = json.loads(r["quality"])["verdict"]
                if r["record_id"]:
                    p["record_id"], p["side"] = r["record_id"], r["side"]
                if record_id:
                    p["prints"] = r["fp_count"] or 0
                    if r["status"] == "rejected":
                        if r["note"]:
                            p["note"] = r["note"][:300]
                        until = (r["rejected_at"] or 0) + self.retain_days * 86400
                        if r["rejected_at"] and (r["duration_s"] or 0) >= RETAIN_MIN_S and until > self.clock():
                            p["retained_until"] = _iso(until)
                for t in self.c.execute("SELECT start_t, title FROM play_tracks WHERE play_id = ? ORDER BY start_t",
                                        (r["id"],)):
                    p["tracks"].append({"offset_s": max(0.0, t[0]), **({"title": t[1]} if t[1] else {})})
                out.append(p)
            return {"plays": out}

    def archive_index(self):
        """The archive keeper's take index (archive_index contract, decision 81): what the store knows now about every
        play, as the archive needs it. Archive status is about keeping AUDIO, not fingerprint trust: a play whose
        side is known is keepable even when its prints are held back or superseded (it ranks against the side's other
        takes); a play a person set aside is `set_aside` (the keeper keeps its audio unfiled until someone decides);
        a long play nothing named is `unknown` (kept: rarities no recognizer knows); only noise is `rejected`."""
        with self._tx():
            rows = self.c.execute("SELECT k.id, k.status, k.note, k.duration_s, k.qscore, k.joined_into, s.record_id, s.side "
                                  "FROM plays k LEFT JOIN sides s ON s.id = k.side_id").fetchall()
        takes = {}
        for r in rows:
            q = r["qscore"]
            takes[str(r["id"])] = {"status": archive_status(r["status"], r["note"], bool(r["record_id"]), r["duration_s"]),
                                   "record_id": r["record_id"], "side": r["side"],
                                   "quality": None if q is None else max(0.0, min(1.0, float(q)))}
            if r["joined_into"] is not None:
                takes[str(r["id"])]["into"] = str(r["joined_into"])
        version = hashlib.sha1(json.dumps(takes, sort_keys=True).encode()).hexdigest()[:16]
        return {"v": 1, "generated": self.clock(), "version": version, "takes": takes}

    def join(self, play_id, later):
        """One side the identifier took for several plays (a long quiet passage, a gap between tracks): each later
        play, in order, becomes part of play_id (decision 82). Its prints and songs move onto play_id's clock (shifted
        by how much later it started); it stays as a rejected row noted "joined into N" (the archive index says
        `joined`, so the keeper splices its audio onto play_id's). play_id is left pending with every song heard:
        label it next. -> {"play_id", "joined", "duration_s", "was"} (was = the record / side play_id had)."""
        with self._tx():
            first = self.one("SELECT * FROM plays WHERE id = ?", (play_id,))
            if first is None:
                raise Refused(404, f"no play {play_id}")
            rows = []
            for pid in later:
                r = self.one("SELECT * FROM plays WHERE id = ?", (pid,))
                if r is None:
                    raise Refused(404, f"no play {pid}")
                rows.append(r)
            if rows and all(r["joined_into"] == first["id"] for r in rows):     # a retry (a form sent twice): done already
                return {"play_id": play_id, "joined": [r["id"] for r in rows], "duration_s": round(first["duration_s"] or 0, 1),
                        "was": None, "again": True}
            for r in [first] + rows:
                if r["status"] == "building":
                    raise Refused(409, f"play {r['id']} is still playing")
                if r["joined_into"] is not None:
                    raise Refused(409, f"play {r['id']} is already part of play {r['joined_into']}")
            end = first["started"] + (first["duration_s"] or 0.0)
            for r in rows:
                if r["id"] == first["id"] or r["started"] <= first["started"]:
                    raise Refused(409, f"play {r['id']} didn't start after play {play_id}")
                if r["started"] - end > JOIN_GAP_S:
                    raise Refused(409, f"play {r['id']} started {r['started'] - end:.0f}s after the play before it "
                                       f"ended: not one side")
                end = max(end, r["started"] + (r["duration_s"] or 0.0))
            was = self.one("SELECT s.record_id, s.side FROM sides s WHERE s.id = ?", (first["side_id"],)) \
                if first["side_id"] is not None else None
            self._gone = []
            for r in [first] + rows:
                if r["side_id"] is not None and r["status"] in ("labelled", "pending"):
                    self._detach_one(r["id"], "joined")
                elif r["status"] == "rejected":
                    self.unhold(r["id"])
            marks = self._stored_marks(play_id)
            duration = first["duration_s"] or 0.0
            for r in rows:
                shift = r["started"] - first["started"]
                steps = round(shift / STEP_S)
                for table in ("fingerprints", "held_fingerprints"):
                    self.c.execute(f"INSERT OR IGNORE INTO {table} (hash, play_id, t) SELECT hash, ?, t + ? FROM {table} "
                                   f"WHERE play_id = ?", (play_id, steps, r["id"]))
                    self.c.execute(f"DELETE FROM {table} WHERE play_id = ?", (r["id"],))
                marks += [dict(m, t=round(m["t"] + shift, 2)) for m in self._stored_marks(r["id"])
                          if m["t"] + shift > 0.5 or m.get("title")]          # its "first sound" gap mark is no gap
                duration = max(duration, shift + (r["duration_s"] or 0.0))
                self.c.execute("DELETE FROM play_tracks WHERE play_id = ?", (r["id"],))
                self.c.execute("DELETE FROM segment_stats WHERE play_id = ?", (r["id"],))
                self.c.execute("UPDATE plays SET status = 'rejected', side_id = NULL, note = ?, joined_into = ?, "
                               "fp_count = 0, marks = NULL, qscore = NULL, quality = NULL, rejected_at = ? WHERE id = ?",
                               (f"joined into {play_id}", play_id, self.clock(), r["id"]))
                self.emit("play.rejected", {"play_id": r["id"], "reason": f"joined into play {play_id}"})
            marks.sort(key=lambda m: m["t"])
            fp = self.one("SELECT (SELECT count(*) FROM fingerprints WHERE play_id = ?) + "
                          "(SELECT count(*) FROM held_fingerprints WHERE play_id = ?)", (play_id, play_id))[0]
            self.c.execute("DELETE FROM play_tracks WHERE play_id = ?", (play_id,))
            self.c.execute("UPDATE plays SET status = 'pending', side_id = NULL, qscore = NULL, quality = NULL, "
                           "rejected_at = NULL, duration_s = ?, fp_count = ?, marks = ?, note = ? WHERE id = ?",
                           (round(duration, 1), fp, json.dumps(marks, ensure_ascii=False),
                            "joined: " + ", ".join(str(r["id"]) for r in rows), play_id))
            return {"play_id": play_id, "joined": [r["id"] for r in rows], "duration_s": round(duration, 1),
                    "was": {"record_id": was[0], "side": was[1]} if was else None}

    def _stored_marks(self, play_id):
        """A closed play's marks: what play_tracks holds (a filed play), else the marks it was closed with."""
        r = self.one("SELECT marks FROM plays WHERE id = ?", (play_id,))
        stored = json.loads(r[0]) if r and r[0] else []
        return stored or self._marks_of(play_id)

    # ---------- record changes, what's stored, the log ----------
    def split(self, play_id, at_s):
        """Everything of a building play before at_s becomes a new play (same clock: times don't shift), to be
        closed with its own record; the play keeps [at_s, end). The part gets a play key (split:<play>@<at_s>), so a
        retried split (its answer was lost) returns the same part rather than make an empty one, and a retried close
        of the part gets the same answer."""
        key = f"split:{int(play_id)}@{float(at_s):.3f}"
        with self._tx():
            done = self.one("SELECT k.play_id, t.fp_count FROM play_keys k JOIN plays t ON t.id = k.play_id "
                            "WHERE k.key = ?", (key,))
            if done:
                return {"play_id": done[0], "rest": play_id, "fp_count": done[1]}
            status, _ = self._building(play_id)
            if status != "building":
                raise Refused(409, f"play {play_id} is {status}, not building")
            started = self.one("SELECT started FROM plays WHERE id = ?", (play_id,))[0]
            new = self._new_play(started)
            self.c.execute("INSERT INTO play_keys (key, play_id, updated) VALUES (?, ?, ?)", (key, new, self.clock()))
            lo = at_s / STEP_S
            n = self.c.execute("UPDATE fingerprints SET play_id = ? WHERE play_id = ? AND t < ?",
                               (new, play_id, lo)).rowcount
            self.c.execute("UPDATE play_tracks SET play_id = ? WHERE play_id = ? AND start_t < ?", (new, play_id, at_s))
            self.c.execute("UPDATE plays SET fp_count = ?, duration_s = ? WHERE id = ?", (n, at_s, new))
            self.c.execute("UPDATE plays SET fp_count = max(0, fp_count - ?) WHERE id = ?", (n, play_id))
            return {"play_id": new, "rest": play_id, "fp_count": n}

    def sides(self, record_id):
        """-> stored_sides: sides with labelled plays; letterless "?N" sides with the catalog tracks they cover."""
        with self._tx():
            out = []
            for r in self.c.execute(
                    "SELECT s.id, s.side, count(DISTINCT k.id) FROM sides s JOIN plays k ON k.side_id = s.id "
                    "AND k.status = 'labelled' WHERE s.record_id = ? GROUP BY s.id ORDER BY s.side", (str(record_id),)):
                d = {"side": r[1], "labelled": r[2]}
                if r[1].startswith("?"):
                    lo, hi = self.one(
                        "SELECT min(tt.pos), max(tt.pos) FROM play_tracks tt JOIN plays k ON k.id = tt.play_id "
                        "AND k.status = 'labelled' WHERE k.side_id = ? AND tt.source != 'length' AND tt.pos IS NOT NULL",
                        (r[0],))
                    if lo is not None:
                        d["first"], d["last"] = lo, hi
                out.append(d)
            return {"record_id": str(record_id), "sides": out}

    def unattributed(self):
        """Pending plays with prints and named songs but no record: [(play id, marks, duration_s)], newest first."""
        with self._tx():
            out = []
            for r in self.c.execute(
                    "SELECT id, marks, duration_s FROM plays WHERE side_id IS NULL AND marks IS NOT NULL "
                    "AND status = 'pending' AND fp_count > 0 ORDER BY id DESC").fetchall():
                m = json.loads(r[1])
                if any(x.get("title") for x in m):
                    out.append((r[0], m, r[2]))
            return out

    def log_ids(self, entries):
        with self._tx():
            rows = []
            for e in entries:
                ts = (datetime.fromisoformat(e["at"].replace("Z", "+00:00")).timestamp() if e.get("at")
                      else self.clock())
                rows.append((ts, e["source"], e.get("play_id"), e.get("t"), e.get("match_play"), e.get("match_t"),
                             e.get("speed"), e.get("score"), e.get("second"), e.get("ms"), e["result"]))
            self.c.executemany("INSERT INTO id_log (ts, source, play_id, t, match_play, match_t, speed, score, second, "
                               "ms, result) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
            return {"logged": len(rows)}

    # ---------- lookups ----------
    def rare_max(self):
        if self.clock() - self._rare["at"] < 600 and self._rare["max"] is not None:
            return self._rare["max"]
        n = self.one("SELECT count(*) FROM hash_counts")[0]
        if not n and self.labelled_count():
            self.rebuild_counts()
            n = self.one("SELECT count(*) FROM hash_counts")[0]
        row = self.one("SELECT n FROM hash_counts ORDER BY n DESC LIMIT 1 OFFSET ?", (int(n * index.RARE_TOP),))
        self._rare.update(at=self.clock(), max=max(index.RARE_FLOOR, row[0] if row else 0))
        return self._rare["max"]

    def rebuild_counts(self):
        with self._tx():
            self.c.execute("DELETE FROM hash_counts")
            self.c.execute("INSERT INTO hash_counts (hash, n) SELECT f.hash, count(*) FROM fingerprints f JOIN plays k "
                           "ON k.id = f.play_id AND k.status = 'labelled' GROUP BY f.hash")
        self._rare["at"] = 0.0

    def side_ids(self, record_id):
        return [r[0] for r in self.c.execute(
            "SELECT DISTINCT s.id FROM sides s JOIN plays k ON k.side_id = s.id AND k.status = 'labelled' "
            "WHERE s.record_id = ?", (str(record_id),))]

    def query(self, raws, record_id=None, exclude_play=None, learn=True, min_rare=None):
        """-> prints_match. learn=False: answer without learning from it (a staging identifier's lookups must not
        count twice in the speed window or the hit statistics). min_rare: the distinctive prints a clip needs before
        it's looked up (default index.MIN_RARE); the answer says how many it had (rare)."""
        with self._tx():
            return self._query(raws, record_id, exclude_play, learn, min_rare)

    def _query(self, raws, record_id, exclude_play, learn=True, min_rare=None):
        """The learned speeds first (the speed prior); the whole grid only when they give no confident match."""
        prior = self.prior_speeds()
        out = None
        for speeds in ([prior] if prior else []) + [list(index.SPEEDS)]:
            out = self._query_at(raws, record_id, exclude_play, speeds, min_rare)
            if out["thin"] or (out["match"] and out["match"]["confident"]):
                break                     # thin is decided at speed 0: more speeds don't change it
        if learn and out["match"] and out["match"]["confident"]:
            self._learned(out["match"])
        return out

    def _query_at(self, raws, record_id, exclude_play, speeds, min_rare=None):
        c = self.c
        rmax = self.rare_max()
        rows, tone, base = index.speed_rows(raws, speeds)
        c.execute("CREATE TEMP TABLE IF NOT EXISTS q (hash INTEGER, s INTEGER, tq INTEGER)")
        c.execute("CREATE INDEX IF NOT EXISTS temp.q_hash ON q (hash)")
        c.execute("DELETE FROM q")
        c.executemany("INSERT INTO q VALUES (?, ?, ?)", rows)
        c.execute("CREATE TEMP TABLE IF NOT EXISTS qr (hash INTEGER PRIMARY KEY)")
        c.execute("DELETE FROM qr")
        c.execute("INSERT INTO qr SELECT DISTINCT q.hash FROM q LEFT JOIN hash_counts h ON h.hash = q.hash "
                  "WHERE coalesce(h.n, 0) <= ?", (rmax,))
        if tone:
            c.executemany("DELETE FROM qr WHERE hash = ?", [(h,) for h in tone])
        zero = speeds.index(0.0)
        rare = c.execute("SELECT count(*) FROM q JOIN qr ON qr.hash = q.hash WHERE q.s = ?", (zero,)).fetchone()[0]
        if rare < (index.MIN_RARE if min_rare is None else max(1, int(min_rare))):
            return {"thin": True, "match": None, "rare": rare}

        def run(rare_only, scope):
            args = [exclude_play] + list(scope or [])
            return index.vote(c.execute(match_sql(rare_only, len(scope or [])), args).fetchall(), raws, base,
                              speeds=speeds)

        sides = self.side_ids(record_id) if record_id else None
        passes = ([(True, sides)] if sides else []) + [(True, None)]
        best = None
        for rare_only, scope in passes:
            r = run(rare_only, scope)
            if r and (best is None or r["score"] > best["score"]):
                best = r
            if r and r["confident"]:
                return {"thin": False, "match": self._with_track(r), "rare": rare}
        if best and best["score"] >= index.MIN_SCORE / 2:          # close: let the common hashes vote too
            r = run(False, None)
            if r:
                return {"thin": False, "match": self._with_track(r), "rare": rare}
        return {"thin": False, "match": self._with_track(best) if best else None, "rare": rare}

    # ---------- what lookups teach the store (decision 67) ----------
    SPEED_WINDOW = 200

    def prior_speeds(self):
        """The fewest grid speeds that cover speed_prior_share of the recent confident matches (always 0), or None
        while there are fewer than speed_prior_min of them or they need the whole grid anyway."""
        if not self.speed_prior or len(self._speeds) < self.speed_prior_min:
            return None
        cnt = collections.Counter(round(s, 4) for s in self._speeds)
        pick, cum = {0.0}, 0
        for s, n in cnt.most_common():
            pick.add(s)
            cum += n
            if cum >= self.speed_prior_share * len(self._speeds):
                break
        grid = [s for s in index.SPEEDS if s in pick]
        return grid if len(grid) < len(index.SPEEDS) else None

    def _learned(self, m):
        self._speeds = (self._speeds + [round(m["speed"], 4)])[-self.SPEED_WINDOW:]
        self._speeds_dirty = True
        if self.segment_s:
            self._count_segments(m)

    def _count_segments(self, m):
        """A confident match is a chance for every labelled play of that side at the same place in the same track, and
        a win for the play that matched. Plays that keep getting chances and never win are redundant copies; plays
        with no chances are simply not asked about yet (lookups stop once a track is known)."""
        now, pid, t = self.clock(), m["play_id"], m["t"]
        hits = [(pid, int(t // self.segment_s), True)]
        tr = m.get("track")
        side = self.one("SELECT side_id FROM plays WHERE id = ?", (pid,))
        if tr and tr.get("pos") and side and side[0] is not None:
            off = t - tr["start_t"]
            for r in self.c.execute(
                    "SELECT tt.play_id, tt.start_t, tt.end_t FROM play_tracks tt JOIN plays k ON k.id = tt.play_id "
                    "AND k.status = 'labelled' AND k.side_id = ? WHERE tt.pos = ? AND tt.play_id != ?",
                    (side[0], tr["pos"], pid)).fetchall():
                t2 = r[1] + off
                if t2 >= 0 and (r[2] is None or t2 < r[2]):
                    hits.append((r[0], int(t2 // self.segment_s), False))
        for p, seg, win in hits:
            e = self._segs.setdefault((p, seg), [0, 0, None, None])
            e[0] += 1
            e[3] = now
            if win:
                e[1] += 1
                e[2] = now

    def flush_stats(self):
        """Write the counted chances / wins and the speed window (the background loop, every few seconds)."""
        with self._tx():
            if not (self._segs or self._speeds_dirty):
                return 0
            rows = [(p, s, c, w, lw, lc) for (p, s), (c, w, lw, lc) in self._segs.items()]
            self.c.executemany(
                "INSERT INTO segment_stats (play_id, seg, chances, wins, last_win, last_chance) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (play_id, seg) DO UPDATE SET chances = chances + excluded.chances, "
                "wins = wins + excluded.wins, last_win = coalesce(excluded.last_win, last_win), "
                "last_chance = excluded.last_chance", rows)
            if self._speeds_dirty:
                self._meta("speed_window", json.dumps(self._speeds))
            self._segs, self._speeds_dirty = {}, False
            return len(rows)

    def hit_stats(self):
        r = self.one("SELECT count(*), coalesce(sum(chances), 0), coalesce(sum(wins), 0) FROM segment_stats")
        return {"segments": r[0], "chances": r[1], "wins": r[2]}

    def _with_track(self, m):
        r = self.one(
            "SELECT tt.*, st.position, st.isrc, s.record_id, s.side FROM play_tracks tt JOIN plays k ON k.id = tt.play_id "
            "LEFT JOIN sides s ON s.id = k.side_id LEFT JOIN side_tracks st ON st.side_id = k.side_id AND st.pos = tt.pos "
            "WHERE tt.play_id = ? AND tt.start_t <= ? AND (tt.end_t IS NULL OR tt.end_t > ?) "
            "ORDER BY tt.start_t DESC LIMIT 1", (m["play_id"], m["t"], m["t"]))
        out = {**m, "t": round(m["t"], 2), "track": None}
        if r is not None and r["title"] and r["record_id"] and r["pos"]:
            tr = {"record_id": r["record_id"], "side": r["side"], "pos": r["pos"], "title": r["title"],
                  "start_t": r["start_t"], "end_t": r["end_t"]}
            for k, v in (("n", r["position"]), ("artist", r["artist"]), ("isrc", r["isrc"]),
                         ("shazam_key", r["shazam_key"])):
                if v:
                    tr[k] = v
            out["track"] = tr
        return out


def match_sql(rare_only, n_sides=0):
    """The lookup join, driven from the clip's hashes: each one is a seek on fingerprints' (hash, ...) key.
    CROSS JOIN fixes SQLite's join order. Left to itself the planner has no statistics for the clip's temp tables and
    scans all of fingerprints instead (2.7 s instead of 0.16 s on a 6M-print library, 2026-12-23)."""
    sql = ("SELECT q.s, f.play_id, f.t - q.tq, k.side_id FROM " +
           ("qr CROSS JOIN q ON q.hash = qr.hash " if rare_only else "q ") +
           "CROSS JOIN fingerprints f ON f.hash = q.hash "
           "CROSS JOIN plays k ON k.id = f.play_id AND k.status = 'labelled' WHERE f.play_id IS NOT ?")
    if n_sides:
        sql += f" AND k.side_id IN ({','.join('?' * n_sides)})"
    return sql


def len_factor(starts, tracks):
    """How long published lengths run on this play: median measured/published between consecutive known starts."""
    ks = []
    for (t1, i1, *_), (t2, i2, *_) in zip(starts, starts[1:]):
        L = tracks[i1].get("len")
        if L and i2 == i1 + 1 and LEN_K_RANGE[0] < (t2 - t1) / L < LEN_K_RANGE[1]:
            ks.append((t2 - t1) / L)
    return sorted(ks)[len(ks) // 2] if ks else 1.0


def fill_from_lengths(starts, tracks, on_side, take_len, gaps, margin=30):
    """Predicted starts for side tracks nobody named, from published lengths (snapped to a gap within 5 s); only
    with margin s of music left after the predicted start (2026-12-06: a 12 s "Songbird" that was never played)."""
    if not starts:
        return []
    k = len_factor(starts, tracks)
    known = {i for _, i, _ in starts}
    out = []

    def add(t, i):
        near = [g for g in gaps if abs(g - t) <= 5]
        t = min(near, key=lambda g: abs(g - t)) if near else t
        out.append((t, i, {"t": t, "source": "gap" if near else "length", "key": None}))
        known.add(i)

    for j, (t0, i, _) in enumerate(starts):
        limit = starts[j + 1][0] if j + 1 < len(starts) else take_len
        cur_i, cur_t = i, t0
        for i2 in on_side[on_side.index(i) + 1:] if i in on_side else []:
            L = tracks[cur_i].get("len")
            if i2 in known or not L:
                break
            t2 = cur_t + L * k
            if t2 >= limit - margin:
                break
            add(t2, i2)
            cur_i, cur_t = i2, out[-1][0]
    t0, i = starts[0][0], starts[0][1]
    for i2 in reversed(on_side[:on_side.index(i)] if i in on_side else []):
        L = tracks[i2].get("len")
        if i2 in known or not L or t0 <= margin:
            break
        t0 -= L * k
        add(t0, i2)
        t0 = out[-1][0]
        if t0 <= 0:
            break
    return out
