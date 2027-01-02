"""Listening sessions: one MP3 (320k CBR) of everything played between start and stop, with a chapter per track.

Private and separate from the archive: nothing about a session goes on the event feed, /now, the page or the RSS,
and nobody else can reach one unless you make it a share link (an unguessable /s/<token> page with a player, the
track list and a download; it works until you revoke it),
and the audio comes from the capture host's session tap (raw PCM, not Icecast), so it never counts as a listener.
Takes, the keeper and the library export never read sessions/.

    python -m needlestack.archive.sessions --config needlestack.toml [--listen 0.0.0.0:8083]

While recording, the tap's PCM is encoded straight to `<dir>/<id>/part-N.mp3` (N = one per service run, so a restart
resumes rather than loses the session) and its loudness is kept per 50 ms. When it stops, the feed's track events
between start and stop become chapters, each moved to the music onset of the nearest gap (the identifier hears the
music late), and the parts are joined into `session.mp3` (ID3 chapters) beside `session.cue`. Decision 55."""
from __future__ import annotations

import argparse
import hmac
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import needlestack.contracts as vc
from needlestack import durable

RATE, CHANNELS = 44100, 2   # RATE: the default; a session records at [capture] sample_rate (the tap's)
BPS = RATE * CHANNELS * 2
BITRATE = "320k"
HOP_S = 0.05                 # loudness resolution (as split.py)
SMOOTH = 5
GAP_DEPTH_DB = 15.0          # a gap: this far below the session's music level ...
GAP_MIN_S = 0.3              # ... for at least this long
LAG_S = 15.0                 # the identifier names a track about this long after the music reaches the tap
WINDOW_S = 25.0              # look for the gap within LAG_S +- WINDOW_S of the event
MIN_CHAPTER_S = 20.0         # markers closer than this are one track
LEAD_S = 30.0                # a first marker this close to the start becomes the start
SAVE_S = 10.0                # how often a recording session's manifest is written
ENCODER_TRIES = 5            # the encoder dying this many times running (a full or unmounted share) stops the session
ENCODER_OK_S = 60.0          # ... "running": a part that took this much audio resets the count
ID = re.compile(r"\d{8}-\d{6}")            # fullmatch: "$" would let a trailing newline through
TOKEN = re.compile(r"[A-Za-z0-9_-]{20,64}")
UNKNOWN = {"", "unknown", "unknown track", "unknown artist"}


def _iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def err(code, msg):
    return code, {"error": msg}


# ---------- loudness ----------

class Loudness:
    """dBFS per HOP_S of the session's PCM (mono), appended to a float32 file so a restart keeps it."""
    def __init__(self, path, rate=RATE):
        self.path = Path(path)
        self.hop = int(rate * HOP_S)
        self.n = self.hop * CHANNELS * 2
        self.rest = b""

    def feed(self, pcm):
        import numpy as np
        b = self.rest + pcm
        k = len(b) // self.n * self.n
        self.rest = b[k:]
        if not k:
            return
        x = np.frombuffer(b[:k], dtype="<i2").astype(np.float64).reshape(-1, CHANNELS).mean(axis=1) / 32768
        db = 10 * np.log10(np.mean(x.reshape(-1, self.hop) ** 2, axis=1) + 1e-12)
        with open(self.path, "ab") as f:
            f.write(db.astype("<f4").tobytes())

    def read(self):
        import numpy as np
        return np.fromfile(self.path, dtype="<f4").astype(np.float64) if self.path.exists() else np.zeros(0)


def _smooth(loud):
    import numpy as np
    if len(loud) < SMOOTH:
        return loud
    p = np.convolve(10 ** (loud / 10), np.ones(SMOOTH) / SMOOTH, mode="same")
    return 10 * np.log10(p + 1e-12)


def music_level(s):
    import numpy as np
    loud = s[s > -70]
    return float(np.percentile(loud, 70)) if len(loud) else -20.0


def onset(s, t, music_db, window=WINDOW_S):
    """-> (time, "gap" | "estimated"): where the music starts after the deepest gap near `t` (s = smoothed dB)."""
    import numpy as np
    lo, hi = max(0, int((t - window) / HOP_S)), min(len(s), int((t + window) / HOP_S) + 1)
    if hi - lo < 3:
        return max(0.0, t), "estimated"
    w = s[lo:hi]
    quiet = w < music_db - GAP_DEPTH_DB
    best, i = None, 0
    while i < len(w):
        if not quiet[i]:
            i += 1
            continue
        j = i
        while j < len(w) and quiet[j]:
            j += 1
        if (j - i) * HOP_S >= GAP_MIN_S:
            end = (lo + j) * HOP_S                           # the first loud frame: the music starts here
            score = (music_db - float(np.min(w[i:j]))) - 0.5 * abs(end - t)
            if best is None or score > best[0]:
                best = (score, end)
        i = j
    if best is None:
        return max(0.0, t), "estimated"
    return max(0.0, best[1] - HOP_S), "gap"


# ---------- chapters ----------

def session_time(t, segments, audio_s):
    """Wall clock -> seconds into the session audio, or None when the tap wasn't connected then."""
    seg = None
    for k, sg in enumerate(segments):
        if sg["wall"] <= t:
            seg, nxt = sg, (segments[k + 1] if k + 1 < len(segments) else None)
    if seg is None:
        return 0.0 if segments and segments[0]["wall"] - t < LAG_S + WINDOW_S else None
    s = seg["at_s"] + (t - seg["wall"])
    end = nxt["at_s"] if nxt else audio_s
    return s if s <= end + LAG_S else None


def _named(track):
    if not track:
        return None
    a, t = (track.get("artist") or "").strip(), (track.get("title") or "").strip()
    if t.lower() in UNKNOWN or not t:
        return None
    return {"artist": None if a.lower() in UNKNOWN else a, "title": t, "album": track.get("album")}


def chapters(events, segments, loud, audio_s):
    """Track events from the feed -> [{"start_s", "end_s", "title", "artist", "how", "play_id", "index"}]."""
    s = _smooth(loud)
    mdb = music_level(s) if len(s) else -20.0
    first_index, marks = {}, {}
    for ev in events:
        d, ty, t = ev.get("data") or {}, ev["type"], _epoch(ev["ts"])
        pid = d.get("play_id")
        if ty == "play.started":
            first_index.setdefault(pid, t)
        elif ty == "track.started":
            m = marks.setdefault((pid, d.get("index")), {"t": None, "name": None})
            m["t"] = t if m["t"] is None else m["t"]
        elif ty == "track.identified":
            m = marks.setdefault((pid, d.get("index")), {"t": None, "name": None, "named_at": t})
            m["name"] = _named(d.get("track")) or m["name"]
            m.setdefault("named_at", t)
    out = []
    by_play = {}
    for (pid, idx), m in marks.items():
        by_play.setdefault(pid, []).append(idx if idx is not None else 0)
    for (pid, idx), m in marks.items():
        t = m["t"]
        if t is None and pid in first_index and (idx or 0) == min(by_play[pid]):
            t = first_index[pid]
        if t is None:
            t = m.get("named_at", 0) - LAG_S                  # only a name: it was playing a little before that
        st = session_time(t, segments, audio_s)
        if st is None:
            continue
        at, how = onset(s, st - LAG_S, mdb) if len(s) else (max(0.0, st - LAG_S), "estimated")
        out.append({"start_s": round(min(at, audio_s), 2), "how": how, "play_id": pid, "index": idx, **(m["name"] or {})})
    for pid, t in first_index.items():                        # a side nobody named or cut: still a chapter
        if not any(c["play_id"] == pid for c in out):
            st = session_time(t, segments, audio_s)
            if st is not None:
                at, how = onset(s, st - LAG_S, mdb) if len(s) else (max(0.0, st - LAG_S), "estimated")
                out.append({"start_s": round(min(at, audio_s), 2), "how": how, "play_id": pid, "index": None})
    out.sort(key=lambda c: c["start_s"])
    merged = []
    for c in out:
        if merged and c["start_s"] - merged[-1]["start_s"] < MIN_CHAPTER_S:
            if c.get("title") and not merged[-1].get("title"):
                merged[-1] = {**c, "start_s": merged[-1]["start_s"]}
            continue
        merged.append(c)
    if not merged:
        return [{"start_s": 0.0, "end_s": round(audio_s, 2), "title": "Session", "artist": None, "how": "start",
                 "play_id": None, "index": None}]
    if merged[0]["start_s"] > LEAD_S:
        merged.insert(0, {"start_s": 0.0, "how": "start", "play_id": None, "index": None, "title": "Before the first track"})
    merged[0]["start_s"] = 0.0
    for i, c in enumerate(merged):
        c["end_s"] = merged[i + 1]["start_s"] if i + 1 < len(merged) else round(audio_s, 2)
        if not c.get("title"):
            c["title"] = f"Track {i + 1}"
        c.setdefault("artist", None)
    return [c for c in merged if c["end_s"] > c["start_s"]] or [{"start_s": 0.0, "end_s": round(audio_s, 2),
                                                               "title": "Session", "artist": None, "how": "start",
                                                               "play_id": None, "index": None}]


def chapter_name(c):
    return f"{c['artist']} – {c['title']}" if c.get("artist") else c["title"]


def _meta_escape(s):
    return re.sub(r"([=;#\\\n])", r"\\\1", str(s))


def ffmetadata(title, chs):
    out = [";FFMETADATA1", f"title={_meta_escape(title)}", "album=Listening sessions", "genre=Vinyl"]
    for c in chs:
        out += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={round(c['start_s'] * 1000)}", f"END={round(c['end_s'] * 1000)}",
                f"title={_meta_escape(chapter_name(c))}"]
    return "\n".join(out) + "\n"


def cue_sheet(title, audio_name, chs):
    def q(s):
        return '"' + str(s).replace('"', "'") + '"'
    out = [f"TITLE {q(title)}", f"FILE {q(audio_name)} MP3"]
    for i, c in enumerate(chs, 1):
        f = int(round(c["start_s"] * 75))
        out += [f"  TRACK {i:02d} AUDIO", f"    TITLE {q(c['title'])}"]
        if c.get("artist"):
            out.append(f"    PERFORMER {q(c['artist'])}")
        out.append(f"    INDEX 01 {f // 4500:02d}:{f // 75 % 60:02d}:{f % 75:02d}")
    return "\n".join(out) + "\n"


# ---------- audio plumbing (injectable) ----------

class EncoderDied(Exception):
    """The session's encoder stopped taking audio (ffmpeg exited: the share filled up or went away)."""


def mp3_encoder(path, rate=RATE):
    """-> object with write(pcm) / close(): raw MP3 frames (no ID3, no Xing), so parts join by concatenation. write
    raises EncoderDied once ffmpeg has gone. stderr is ffmpeg's own (inherited, -loglevel error): never a pipe that
    could fill."""
    p = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "s16le", "-ar", str(rate),
                          "-ac", str(CHANNELS), "-i", "-", "-c:a", "libmp3lame", "-b:a", BITRATE, "-write_xing", "0",
                          "-id3v2_version", "0", "-f", "mp3", str(path)], stdin=subprocess.PIPE)

    class E:
        def write(self, b):
            try:
                p.stdin.write(b)
            except (OSError, ValueError) as e:
                raise EncoderDied(f"ffmpeg stopped ({p.poll() if p.poll() is not None else 'running'}): {e}") from None

        def close(self):
            try:
                p.stdin.close()
            except OSError:
                pass                                   # already gone: its exit code says why
            p.wait(120)
            if p.returncode:
                raise OSError(f"ffmpeg exited {p.returncode}")
    return E()


def mux(parts, meta_file, out):
    """Join the parts and write ID3 chapters + a Xing header (stream copy: no re-encode)."""
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", "concat:" + "|".join(str(p) for p in parts),
                    "-f", "ffmetadata", "-i", str(meta_file), "-map", "0:a", "-map_metadata", "1", "-map_chapters", "1",
                    "-c", "copy", "-id3v2_version", "3", "-write_xing", "1", "-f", "mp3", str(out)], check=True)


def http_source(url, token, rate=RATE):
    """-> callable(): an iterator of PCM chunks from the capture tap at `rate`; raises OSError when it drops."""
    want = rate
    def connect():
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
        r = urllib.request.urlopen(req, timeout=15)
        rate, ch = int(r.headers.get("X-Rate") or RATE), int(r.headers.get("X-Channels") or CHANNELS)
        if (rate, ch) != (want, CHANNELS) or (r.headers.get("X-Format") or "s16le") != "s16le":
            r.close()
            raise OSError(f"the tap sends {rate} Hz x{ch}; sessions here need {want} Hz x{CHANNELS} s16le "
                          "([capture] sample_rate in this machine's needlestack.toml must be the turntable machine's)")
        try:
            while True:
                b = r.read(want * CHANNELS * 2 // 4)
                if not b:
                    raise OSError("the tap closed the stream")
                yield b
        finally:
            r.close()
    return connect


def http_events(web_api):
    def fetch(since):
        with urllib.request.urlopen(f"{web_api.rstrip('/')}/events?since={since}&limit=500", timeout=15) as r:
            return json.loads(r.read())
    return fetch


def http_seq(web_api):
    def seq():
        with urllib.request.urlopen(f"{web_api.rstrip('/')}/now", timeout=10) as r:
            return int(json.loads(r.read()).get("seq") or 0)
    return seq


# ---------- the service ----------

class SessionService:
    def __init__(self, cfg, source=None, events=None, seq=None, encoder=None, muxer=mux, clock=time.time,
                 log=None, wait=None):
        c = cfg["sessions"]
        self.dir = Path(c["dir"])
        self.capture_url = cfg["urls"]["capture"]
        self.max_s = float(c["max_hours"]) * 3600
        self.tz = ZoneInfo(cfg["site"]["timezone"])
        token = os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None
        self.rate = int(cfg["capture"]["sample_rate"])             # the tap's: capture reads the input at it
        self.bps = self.rate * CHANNELS * 2
        self.source = source or http_source(cfg["urls"]["capture"].rstrip("/") + "/capture.pcm", token, self.rate)
        self.events = events or http_events(cfg["urls"]["web_api"])
        self.seq = seq or http_seq(cfg["urls"]["web_api"])
        self.encoder = encoder or (lambda path: mp3_encoder(path, self.rate))
        self.muxer, self.clock = muxer, clock
        self.log = log or (lambda *a: print(*a, flush=True))
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._wait = wait or self._stop.wait
        self._shares, self._shares_at = None, 0.0     # share token -> session id (cached; rebuilt on change)
        self.cur = None                 # the recording session's manifest (dict), shared with the recording thread
        self.thread = None
        self.failed = None              # {"id", "title", "reason"}: the last session the encoder stopped (status red)
        self.dir.mkdir(parents=True, exist_ok=True)

    # ---------- storage ----------
    def _path(self, sid):
        return self.dir / sid

    def _load(self, sid):
        try:
            return json.loads((self._path(sid) / "session.json").read_text())
        except (OSError, ValueError):
            return None

    def _save(self, m):
        p = self._path(m["id"])
        tmp = p / f"session.json.{threading.get_ident()}.tmp"        # the recorder and stop() may both write
        tmp.write_text(json.dumps(m, ensure_ascii=False, indent=1))
        os.replace(tmp, p / "session.json")

    def _all(self):
        out = []
        for p in sorted(self.dir.iterdir(), reverse=True) if self.dir.exists() else []:
            if p.is_dir() and ID.fullmatch(p.name):
                m = self._load(p.name)
                if m:
                    out.append(m)
        return out

    @staticmethod
    def public(m):
        keep = ("id", "title", "status", "started", "stopped", "audio_s", "connected", "dropouts", "stopped_by", "error")
        out = {k: m.get(k) for k in keep}
        out["share"] = m.get("share")
        out["chapters"] = [{k: c.get(k) for k in ("start_s", "end_s", "title", "artist", "how")} for c in m.get("chapters") or []]
        out["bytes"] = m.get("bytes")
        return out

    # ---------- lifecycle ----------
    def resume(self):
        """At start: carry on a session that was recording when the service stopped; finish one that was finishing."""
        for m in self._all():
            if m["status"] == "recording":
                with self._lock:
                    self.log(f"sessions: resuming {m['id']}")
                    self._begin(m)
            elif m["status"] == "finishing":
                threading.Thread(target=self._finish, args=(m,), daemon=True).start()

    def startSession(self, body=None):
        with self._lock:
            if self.cur is not None:
                return err(409, f"session {self.cur['id']} is already recording")
            now = self.clock()
            sid = datetime.fromtimestamp(now, self.tz).strftime("%Y%m%d-%H%M%S")
            if self._path(sid).exists():
                return err(409, "a session started this second already")
            title = ((body or {}).get("title") or "").strip() or \
                f"Listening session {datetime.fromtimestamp(now, self.tz):%Y-%m-%d %H:%M}"
            try:
                seq = self.seq()
            except Exception as e:
                return err(503, f"can't read the event feed ({e}): track markers need it")
            self._path(sid).mkdir(parents=True)
            self.failed = None
            m = {"v": 1, "id": sid, "title": title, "status": "recording", "started": _iso(now), "stopped": None,
                 "seq_start": seq, "audio_s": 0.0, "segments": [], "parts": [], "connected": False, "dropouts": 0,
                 "stopped_by": None, "chapters": [], "bytes": None, "error": None}
            self._begin(m)
            self.log(f"sessions: {sid} started ({title})")
            return 201, self.public(m)

    def _begin(self, m):
        n = len(m["parts"]) + 1
        m["parts"].append(f"part-{n}.mp3")
        m["connected"] = False
        self._save(m)
        self.cur = m
        self._stop.clear()
        self.thread = threading.Thread(target=self._record, args=(m, self._path(m["id"]) / m["parts"][-1]),
                                       daemon=True, name=f"session-{m['id']}")
        self.thread.start()

    def stopSession(self, body=None, by="you"):
        with self._lock:
            m = self.cur
            if m is None:
                return err(409, "no session is recording")
            self._stop.set()
            t = self.thread
        if t is not None and t is not threading.current_thread():
            t.join(3)                                       # usually done at once; _finish waits for the rest
        with self._lock:
            m["stopped"] = _iso(self.clock())
            m["stopped_by"] = m.get("stopped_by") or by
            m["status"] = "finishing"
            m["connected"] = False
            self._save(m)
            self.cur = None
        threading.Thread(target=self._finish, args=(m, t), daemon=True, name=f"finish-{m['id']}").start()
        self.log(f"sessions: {m['id']} stopped ({m['audio_s'] / 60:.0f} min); building chapters")
        return 200, self.public(m)

    def _new_part(self, m):
        m["parts"].append(f"part-{len(m['parts']) + 1}.mp3")
        self._save(m)
        return self._path(m["id"]) / m["parts"][-1]

    def _record(self, m, part):
        """The recording thread: the tap's PCM into the encoder until stopped. A tap dropout reconnects every 2 s;
        the encoder dying (the share full or gone) starts a new part after a backoff, and ENCODER_TRIES deaths running
        stop the session (status red, the reason in stopped_by); what was recorded is kept and finished."""
        loud = Loudness(self._path(m["id"]) / "loudness.f32", self.rate)
        saved = self.clock()
        enc, fails, part_at = None, 0, m["audio_s"]
        try:
            while not self._stop.is_set():
                try:
                    if enc is None:
                        try:
                            enc, part_at = self.encoder(part), m["audio_s"]
                        except Exception as e:
                            raise EncoderDied(f"the encoder didn't start: {type(e).__name__}: {e}") from None
                    for b in self.source():
                        if self._stop.is_set():
                            break
                        if not m["connected"]:
                            m["segments"].append({"wall": round(self.clock() - len(b) / self.bps, 3), "at_s": round(m["audio_s"], 3)})
                            m["connected"] = True
                            self.log(f"sessions: {m['id']} recording from the tap")
                        try:
                            enc.write(b)
                        except EncoderDied:
                            raise
                        except Exception as e:
                            raise EncoderDied(f"{type(e).__name__}: {e}") from None
                        loud.feed(b)
                        m["audio_s"] += len(b) / self.bps
                        if fails and m["audio_s"] - part_at >= ENCODER_OK_S:
                            fails = 0
                        if self.clock() - saved >= SAVE_S:
                            self._save(m)
                            saved = self.clock()
                        if m["audio_s"] >= self.max_s:
                            m["stopped_by"] = f"the {self.max_s / 3600:g} h limit"
                            threading.Thread(target=self.stopSession, kwargs={"by": m["stopped_by"]}, daemon=True).start()
                            self._stop.wait(60)
                            break
                except EncoderDied as e:
                    fails += 1
                    m["connected"] = False
                    if enc is not None:
                        try:
                            enc.close()
                        except Exception:
                            pass
                        enc = None
                    if fails >= ENCODER_TRIES:
                        reason = f"the encoder failed {fails} times running ({e})"[:300]
                        m["stopped_by"] = reason
                        self.failed = {"id": m["id"], "title": m["title"], "reason": reason}
                        self.log(f"sessions: {m['id']} stopped: {reason}")
                        threading.Thread(target=self.stopSession, kwargs={"by": reason}, daemon=True).start()
                        break
                    back = min(60.0, 2.0 ** fails)
                    self.log(f"sessions: {m['id']} encoder stopped ({e}); a new part in {back:.0f} s")
                    part = self._new_part(m)
                    self._wait(back)
                    continue
                except Exception as e:                     # the tap dropped or isn't up: keep trying until stopped
                    if m["connected"]:
                        m["dropouts"] += 1
                        self.log(f"sessions: {m['id']} lost the tap ({e}); retrying")
                    m["connected"] = False
                    self._save(m)
                if not self._stop.is_set():
                    m["connected"] = False
                    self._wait(2.0)
        finally:
            if enc is not None:
                enc.close()

    def _finish(self, m, recording=None):
        p = self._path(m["id"])
        if recording is not None and recording is not threading.current_thread():
            recording.join()                                # the encoder must be closed before the parts are joined
        try:
            evs = self._collect(m)
            loud = Loudness(p / "loudness.f32").read()
            chs = chapters(evs, m["segments"], loud, m["audio_s"])
            parts = [p / x for x in m["parts"] if (p / x).exists() and (p / x).stat().st_size]
            if not parts:
                raise RuntimeError("no audio arrived from the capture tap (was it up?)")
            (p / "chapters.ffmeta").write_text(ffmetadata(m["title"], chs))
            self.muxer(parts, p / "chapters.ffmeta", p / "session.mp3.tmp")
            os.replace(p / "session.mp3.tmp", p / "session.mp3")
            durable.write_text(p / "session.cue", cue_sheet(m["title"], "session.mp3", chs))
            for x in parts + [p / "chapters.ffmeta", p / "loudness.f32"]:
                x.unlink(missing_ok=True)
            m.update(status="done", chapters=chs, bytes=(p / "session.mp3").stat().st_size, error=None)
            self.log(f"sessions: {m['id']} done, {len(chs)} chapters, {m['bytes'] / 1e6:.0f} MB")
        except Exception as e:
            m.update(status="failed", error=f"{type(e).__name__}: {e}")
            self.log(f"sessions: {m['id']} failed: {m['error']}")
        self._save(m)

    def _collect(self, m):
        a, b = _epoch(m["started"]) - LAG_S - WINDOW_S, _epoch(m["stopped"])
        since, out, again = int(m["seq_start"]), [], True
        for _ in range(10000):
            page = self.events(since)
            evs = page.get("events", page) if isinstance(page, dict) else page
            if again and not evs and isinstance(page, dict) and (page.get("last_seq") or 0) < since:
                since, again = 0, False     # web-api's log was replaced during the session: read the new one (by time)
                continue
            if not evs:
                break
            out += [e for e in evs if a <= _epoch(e["ts"]) <= b]
            since = evs[-1]["seq"]
            if _epoch(evs[-1]["ts"]) > b:
                break
        return out

    # ---------- reads ----------
    def listSessions(self):
        with self._lock:
            cur = self.public(self.cur) if self.cur else None
        return 200, {"recording": cur, "sessions": [self.public(m) for m in self._all()]}

    def getSession(self, id):
        if not ID.fullmatch(id or ""):
            return err(404, "no such session")
        with self._lock:
            if self.cur and self.cur["id"] == id:
                return 200, self.public(self.cur)
        m = self._load(id)
        return (200, self.public(m)) if m else err(404, "no such session")

    def _file(self, id, name, ctype):
        code, m = self.getSession(id)
        if code != 200:
            return code, m
        if m["status"] != "done":
            return err(409, f"session {id} is {m['status']}")
        f = self._path(id) / name
        if not f.exists():
            return err(404, f"{name} is missing")
        safe = re.sub(r"[^\w .,()&'-]+", "_", m["title"]).strip() or id
        return 200, ("file", f, ctype, f"{safe}{Path(name).suffix}")

    def getSessionAudio(self, id):
        return self._file(id, "session.mp3", "audio/mpeg")

    def getSessionCue(self, id):
        return self._file(id, "session.cue", "application/x-cue; charset=utf-8")

    def deleteSession(self, id):
        code, m = self.getSession(id)
        if code != 200:
            return code, m
        if m["status"] in ("recording", "finishing"):
            return err(409, f"session {id} is {m['status']}: stop it first")
        shutil.rmtree(self._path(id))
        self._shares = None
        self.log(f"sessions: {id} deleted")
        return 200, m

    # ---------- share links ----------
    def shareSession(self, id):
        """A share link for a finished session (the same one again if it already has one)."""
        code, m = self.getSession(id)
        if code != 200:
            return code, m
        if m["status"] != "done":
            return err(409, f"session {id} is {m['status']}: share it once it's done")
        with self._lock:
            full = self._load(id)
            if not full.get("share"):
                tok = secrets.token_urlsafe(16)
                full["share"] = {"token": tok, "path": f"/s/{tok}", "created": _iso(self.clock())}
                self._save(full)
                self.log(f"sessions: {id} shared")
            self._shares = None
        return 200, self.public(full)

    def unshareSession(self, id):
        """Revoke the link: it stops working at once (a new share makes a different one)."""
        code, m = self.getSession(id)
        if code != 200:
            return code, m
        with self._lock:
            full = self._load(id)
            if full.get("share"):
                full["share"] = None
                self._save(full)
                self.log(f"sessions: {id} no longer shared")
            self._shares = None
        return 200, self.public(full)

    def _shared(self, token):
        """The finished session this token shares, or None."""
        if not TOKEN.fullmatch(token or ""):
            return None
        with self._lock:
            if getattr(self, "_shares", None) is None or self.clock() - self._shares_at > 60:
                self._shares = {(m.get("share") or {}).get("token"): m["id"] for m in self._all() if m.get("share")}
                self._shares_at = self.clock()
            sid = self._shares.get(token)
        m = self._load(sid) if sid else None
        ok = m and m.get("status") == "done" and hmac.compare_digest((m.get("share") or {}).get("token") or "", token)
        return m if ok else None

    def getSharedSession(self, token):
        m = self._shared(token)
        if not m:
            return err(404, "no such link")
        return 200, ("html", share_page(self.public(m), self.tz))

    def getSharedAudio(self, token):
        m = self._shared(token)
        if not m:
            return err(404, "no such link")
        return self._file(m["id"], "session.mp3", "audio/mpeg")


# ---------- the share page ----------

def _clock(sec):
    sec = int(sec or 0)
    return f"{sec // 3600}:{sec // 60 % 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"


def share_page(m, tz):
    """A shared session: title, when, an audio player (seekable), the track list (click to jump), download."""
    e = lambda x: html.escape("" if x is None else str(x), quote=True)
    tok = m["share"]["token"]
    when = datetime.fromisoformat(m["started"].replace("Z", "+00:00")).astimezone(tz).strftime("%a %d %b %Y · %H:%M")
    size = f' · {m["bytes"] / 1e6:.0f} MB' if m.get("bytes") else ""
    rows = "".join(
        f'<li data-t="{c["start_s"]:.1f}"><a href="#" data-t="{c["start_s"]:.1f}">{_clock(c["start_s"])}</a> '
        + (f'{e(c["artist"])} – ' if c.get("artist") else "") + e(c["title"])
        + (' <span class="m">~</span>' if c.get("how") == "estimated" else "") + "</li>" for c in m["chapters"])
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta name="robots" content="noindex,nofollow"><title>{e(m["title"])}</title><style>'
            'body{font:16px/1.5 system-ui,sans-serif;margin:0 auto;max-width:44em;padding:1.2em;background:#111;color:#eee}'
            'h1{font-size:1.4em;margin:.2em 0}.m{color:#999}audio{width:100%;margin:1em 0}a{color:#9cf}'
            'ol{padding-left:1.4em}li{margin:.25em 0}li a{display:inline-block;min-width:4.2em;text-decoration:none}'
            'li.on{color:#fff;font-weight:600}li.on a{color:#fff}</style></head><body>'
            f'<h1>{e(m["title"])}</h1><div class="m">{e(when)} · {_clock(m["audio_s"])}</div>'
            f'<audio id="a" controls preload="metadata" src="/s/{e(tok)}/audio"></audio>'
            f'<ol id="t">{rows}</ol><p><a href="/s/{e(tok)}/audio?download=1">Download the MP3</a>'
            f'<span class="m">{size}</span></p><script>const a=document.getElementById("a"),'
            'L=[...document.querySelectorAll("#t li")];document.addEventListener("click",ev=>{const x=ev.target.closest("a[data-t]");'
            'if(!x)return;ev.preventDefault();a.currentTime=+x.dataset.t;a.play()});'
            'a.addEventListener("timeupdate",()=>{let k=-1;L.forEach((l,i)=>{if(+l.dataset.t<=a.currentTime+0.5)k=i});'
            'L.forEach((l,i)=>l.classList.toggle("on",i===k))})</script></body></html>').encode()


PAGE_HEADERS = (("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                                            "media-src 'self'; frame-ancestors 'none'; base-uri 'none'"),
                ("Referrer-Policy", "no-referrer"), ("X-Robots-Tag", "noindex, nofollow"), ("X-Content-Type-Options", "nosniff"))


# ---------- HTTP ----------

def routes():
    out = []
    for op in vc.operations():
        if op["component"] != "sessions":
            continue
        rx = re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>[^/]+)", re.escape(op["path"]))
        out.append((op["method"], re.compile(f"^{rx}$"), op))
    return out


def make_handler(svc, token=None, comp=None):
    from urllib.parse import unquote, urlsplit
    from needlestack import httpio
    table = routes()
    comp = comp or component(svc)

    class H(httpio.Handler):
        server_version = "needlestack-sessions/0"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body=b"", ctype="application/json", extra=()):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD" and body:
                self.wfile.write(body)

        def _sendfile(self, f, ctype, name, inline=False):
            """The file, or one byte range of it (Range: bytes=a-b, a-, -n) so a player can seek."""
            from urllib.parse import quote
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
                    return self._send(416, {"error": "range not satisfiable"}, extra=(("Content-Range", f"bytes */{size}"),))
                code = 206
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            if code == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Disposition", f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(name)}")
            self.end_headers()
            if self.command == "HEAD":
                return
            with open(f, "rb") as fh:
                fh.seek(start)
                left = end - start + 1
                while left > 0:
                    b = fh.read(min(1 << 20, left))
                    if not b:
                        break
                    self.wfile.write(b)
                    left -= len(b)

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
                    self.query = u.query
                    return self._run(op, {k: unquote(v) for k, v in m.groupdict().items()})
            if allowed:
                return self._send(405, {"error": f"use {', '.join(sorted(set(allowed)))}"})
            return self._send(404, {"error": "no such operation"})

        def _run(self, op, kw):
            auth = self.headers.get("Authorization") or ""
            public = op["access"] == "public"                    # a share link: the token in its path is the key
            if not public and (not httpio.bearer_ok(auth, token)):
                return self._send(401, {"error": "admin token required"})       # every other operation is admin
            if op["request"]:
                raw, bad = httpio.read_body(self, 4096)
                if bad:
                    return self._send(bad[0], {"error": bad[1]})
                try:
                    body = json.loads(raw or b"{}")
                except ValueError:
                    return self._send(400, {"error": "body is not JSON"})
                errs = vc.errors(op["request"], body)
                if errs:
                    return self._send(422, {"error": "request doesn't match the contract", "details": errs[:10]})
                kw["body"] = body
            try:
                code, out = getattr(svc, op["id"])(**kw)
            except Exception as e:
                print(f"{op['id']}: {type(e).__name__}: {e}", flush=True)
                code, out = err(500, "internal error")
            if isinstance(out, tuple) and out[0] == "html":
                return self._send(200, out[1], "text/html; charset=utf-8", PAGE_HEADERS)
            if isinstance(out, tuple) and out[0] == "file":
                try:
                    return self._sendfile(out[1], out[2], out[3], inline=public and "download=1" not in self.query.split("&"))
                except (BrokenPipeError, ConnectionResetError):
                    return
            self._send(code, out)

        do_GET = do_HEAD = do_POST = do_DELETE = _dispatch

    return H


def component(svc, tap=None, every_s=30.0, clock=None):
    """Status: recording (red if no audio is arriving from the capture tap), building chapters, or not recording
    (yellow when the capture tap can't be reached: a session started now would get no audio)."""
    import time as _time
    from needlestack import component as comp
    clock = clock or _time.monotonic
    base = svc.capture_url
    tap = tap or (lambda: comp.probe(base, timeout=2.0)["heartbeat"])
    seen = {"at": None, "up": True}

    def active():
        m = svc.cur
        if m and m["status"] == "recording":
            mins = int(m["audio_s"] // 60)
            det = [("session", m["title"]), ("audio", f"{mins} min"), ("dropouts", m["dropouts"])]
            if not m["connected"]:
                return "red", f"recording {m['title']!r}, but no audio is arriving from the capture tap", det
            return "green", f"recording {m['title']!r} ({mins} min)", det
        if m and m["status"] == "finishing":
            return "green", f"building chapters for {m['title']!r}", [("session", m["title"])]
        f = getattr(svc, "failed", None)
        if f:
            return "red", f"session {f['title']!r} was stopped: {f['reason']}", [("session", f["title"], "red")]
        if seen["at"] is None or clock() - seen["at"] >= every_s:
            seen["up"], seen["at"] = tap(), clock()
        det = [("capture tap", "answering" if seen["up"] else "not answering", "green" if seen["up"] else "yellow")]
        if not seen["up"]:
            return "yellow", "not recording; the capture tap isn't answering, so a session started now would be silent", det
        return "green", "not recording", det
    return comp.Component("sessions", active)


def serve(svc, listen="0.0.0.0:8083", token=None):
    from http.server import ThreadingHTTPServer
    host, _, port = listen.rpartition(":")
    srv = ThreadingHTTPServer((host or "0.0.0.0", int(port)), make_handler(svc, token))
    srv.daemon_threads = True
    return srv


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m needlestack.archive.sessions", description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--listen", default=os.environ.get("NEEDLESTACK_LISTEN", "0.0.0.0:8083"))
    a = ap.parse_args(argv)
    cfg = vc.load_config(a.config)
    token = os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None
    svc = SessionService(cfg)
    svc.resume()
    srv = serve(svc, a.listen, token)
    print(f"sessions on {a.listen}, dir {svc.dir}, tap {cfg['urls']['capture']}, "
          f"admin {'on' if token else 'OFF (no NEEDLESTACK_ADMIN_TOKEN): nothing will answer'}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
