"""What the panel should show, from events and the clock. Pure: no I/O, so every rule is a unit test.

    m = Model(settings)
    m.seed(now)             # optional: start from web-api's GET /now (the state up to its seq) ...
    m.event(e)              # ... then every event from the feed after it, in order (contract-valid)
    m.questions(qs, now)    # the open questions (listQuestions), whenever they're read
    m.screen(now)           # -> the screen dict of a show frame
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Settings:
    live_window_s: float = 300.0       # [web_api] live_window_s: silence this long and the stream isn't live
    question_s: float = 60.0           # a question is on screen this long, then it goes (it stays open in the catalog)
    identify_timeout_s: float = 120.0  # a track still unnamed after this says "Not identified"
    answers: bool = True               # buttons answer questions; False = display only ("OK")
    countdown_heading: str = "Stream ends in"


BY = {"local": "Local fingerprint", "announced": "Announced", "manual": "Labelled by hand"}


def by_label(method, recognizer=None):
    if method == "recognizer":
        return (recognizer or "recognizer").replace("-", " ").title()
    return BY.get(method, (method or "").replace("_", " ").capitalize())


def ascii_text(s, n=120):
    """Printable ASCII the panel's fonts have: dashes and quotes folded, accents dropped, the rest removed."""
    s = re.sub(r"[\u2010-\u2015\u2212]", "-", s or "")
    s = re.sub(r"[\u2018\u2019\u201a\u2032`]", "'", s)
    s = re.sub(r"[\u201c\u201d\u201e\u2033]", '"', s).replace("\u2026", "...").replace("\u00d7", "x")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^ -~]", "", re.sub(r"\s+", " ", s)).strip()
    return s if len(s) <= n else s[: n - 3].rstrip() + "..."


def art_id(url):
    return hashlib.sha1(url.encode()).hexdigest()[:16] if url else None


def ts(e):
    return datetime.fromisoformat(e["ts"].replace("Z", "+00:00")).timestamp()


@dataclass
class Track:
    index: int
    at: float                      # wall time the track started
    ident: dict | None = None      # track.identified data


@dataclass
class Model:
    s: Settings = field(default_factory=Settings)
    live: bool = False
    listeners: int = 0
    play: int | None = None
    play_at: float | None = None
    track: Track | None = None
    silent_since: float | None = None   # last sound of the play that ended (None while playing / unknown)
    shown: dict = field(default_factory=dict)      # question id -> time it went on screen
    open_q: dict = field(default_factory=dict)     # question id -> question (open in the catalog)
    dismissed: set = field(default_factory=set)
    note: tuple | None = None                      # (text, until): a short message after a press
    length: object = None                          # track dict -> published length (s) or None (the host: catalog)

    # ---------- input ----------
    def seed(self, now):
        """Start from a `now` document (GET /now): what fold_now says up to now["seq"]. Events after it follow."""
        self.live, self.listeners = now["live"], now["listeners"]
        self.play, self.play_at, self.silent_since = now.get("play_id"), now.get("play_at"), now.get("silent_since")
        tr, self.track = now.get("track"), None
        if self.play is not None and tr:
            ident = None
            if tr.get("method"):
                ident = {"play_id": self.play, "index": tr["index"], "track": now.get("playing") or {},
                         "method": tr["method"], **({"recognizer": tr["recognizer"]} if tr.get("recognizer") else {})}
            self.track = Track(tr["index"], tr["at"], ident)

    def event(self, e):
        t, d, at = e["type"], e["data"], ts(e)
        if t == "stream.changed":
            self.live = d["live"]
            if not self.live:
                self.play = self.track = self.silent_since = None
        elif t == "listeners.changed":
            self.listeners = d["count"]
        elif t == "play.started":
            self.live, self.play, self.play_at, self.track, self.silent_since = True, d["play_id"], at, None, None
            self.track = Track(0, at)
        elif t == "track.started":
            if d["play_id"] != self.play:
                self.play, self.play_at = d["play_id"], at - d["offset_s"]
            self.live, self.silent_since = True, None
            self.track = Track(d["index"], at)
        elif t == "track.identified":
            if d["play_id"] != self.play:
                return
            if self.track is None or self.track.index != d["index"]:
                self.track = Track(d["index"], at)
            self.track.ident = d
        elif t == "play.ended":
            if d["play_id"] == self.play:
                last = self.play_at + d["duration_s"] if self.play_at is not None else at
                self.silent_since = min(last, at)
                self.play = self.track = None
        elif t == "question.asked":
            self.open_q[d["question_id"]] = d
        elif t == "question.answered":
            self.open_q.pop(d["question_id"], None)

    def questions(self, qs, now):
        """The catalog's open questions right now (listQuestions): new ones go on screen; gone ones come off."""
        self.open_q = {q["question_id"]: q for q in qs}

    def dismiss(self, qid):
        self.dismissed.add(qid)

    def say(self, text, now, secs=4.0):
        self.note = (ascii_text(text), now + secs)

    # ---------- output ----------
    def current_question(self, now):
        for qid, q in self.open_q.items():
            if qid in self.dismissed:
                continue
            first = self.shown.setdefault(qid, now)
            if now - first < self.s.question_s:
                return q, self.s.question_s - (now - first)
        return None, 0

    def screen(self, now):
        if self.note and now < self.note[1]:
            return {"kind": "message", "text": self.note[0]}
        q, left = self.current_question(now)
        if q is not None:
            return question_screen(q, left, self.s.answers)
        if not self.live:
            return {"kind": "dark"}
        if self.track is not None:
            return self._track(now)
        if self.listeners > 0 and self.silent_since is not None:
            left = max(0.0, self.silent_since + self.s.live_window_s - now)
            n = self.listeners
            return {"kind": "countdown", "heading": ascii_text(self.s.countdown_heading), "remaining_s": round(left, 1),
                    "detail": f"{n} listening"}
        return {"kind": "dark"}

    def _track(self, now):
        tr, d = self.track, (self.track.ident or {})
        x = d.get("track") or {}
        elapsed = max(0.0, now - tr.at)
        status = "identified" if d else ("unknown" if elapsed >= self.s.identify_timeout_s else "identifying")
        return {"kind": "track", "title": ascii_text(x.get("title")), "artist": ascii_text(x.get("artist")),
                "album": ascii_text(x.get("album")), "pos": ascii_text(x.get("n"), 8), "status": status,
                "by": ascii_text(by_label(d.get("method"), d.get("recognizer"))) if d else "",
                "elapsed_s": round(elapsed, 1), "length_s": self.length(x) if (self.length and x) else None, "art": art_id(x.get("image"))}

    def image(self):
        """The cover URL of the screen's art id (the host fetches and sends it)."""
        if self.track is not None and self.track.ident:
            return (self.track.ident.get("track") or {}).get("image")
        return None


# ---------- questions -> buttons ----------

def _rec_label(c):
    t = ascii_text(" - ".join(x for x in (c.get("artist"), c.get("title")) if x) or c["record_id"], 40)
    return t + (f" ({c['side']})" if c.get("side") else "")


def buttons(q, answers=True):
    """[(id, label, answer body | None)]: None = dismiss only. At most 6."""
    if not answers:
        return [("ok", "OK", None)]
    cands, out = q.get("candidates") or [], []
    if q["kind"] == "which_side" and cands:
        out = [(f"side:{i}", ascii_text(f"Side {s['side']}: {s['title']}", 40),
                {"answer": "record", "record": {"record_id": cands[0]["record_id"], "side": s["side"]}})
               for i, s in enumerate(q.get("sides") or [])][:4]
    elif q["kind"] == "confirm_record" and cands:
        out = [("yes", "Yes", {"answer": "record", "record": {"record_id": cands[0]["record_id"]}}),
               ("undo", "Undo", {"answer": "undo"}), ("guest", "Guest record", {"answer": "guest"})]
    else:
        out = [(f"pick:{i}", _rec_label(c), {"answer": "record", "record": {k: c[k] for k in ("record_id", "side") if k in c}})
               for i, c in enumerate(cands)][:3]
        out.append(("guest", "Guest record", {"answer": "guest"}))
        out.append(("skip", "Skip", {"answer": "skip"}))
    return out[:5] + [("later", "Later", None)]


def question_screen(q, left, answers=True):
    prompt = q["prompt"] + ("" if q.get("candidates") or not answers or q["kind"] == "which_side"
                            else " (or answer in the console)")
    return {"kind": "question", "prompt": ascii_text(prompt, 200),
            "buttons": [{"id": i, "label": label} for i, label, _ in buttons(q, answers)],
            "remaining_s": round(max(0.0, left), 1)}
