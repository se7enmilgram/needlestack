"""Scaffold data: a plausible evening as a list of event_in bodies (no seq - web-api assigns it).

Offsets come from synthetic sides' ground truth, so feed tests and replay tests describe the
same listening. Album names are real; plays, listeners and places are invented."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import synth

T0 = datetime(2026, 12, 10, 19, 0, tzinfo=timezone.utc)

UP = {"record_id": "rg:0d78f9b4-0000-4000-8000-000000000001", "artist": "Joy Division", "title": "Unknown Pleasures"}
ML = {"record_id": "rg:0d78f9b4-0000-4000-8000-000000000002", "artist": "GRiZ", "title": "Mad Liberation"}
TP = {"record_id": "local:7", "artist": "Mountain", "title": "Twin Peaks"}
UP_A = ["Disorder", "Day of the Lords", "Candidate", "Insight", "New Dawn Fades"]


def _ts(t):
    return (T0 + timedelta(seconds=t)).isoformat().replace("+00:00", "Z")


def _side_events(play_id, side_truth, t_start, titles, record, side, method, announced=None):
    evs = [(t_start, "identifier", "play.started", {"play_id": play_id, **({"announced": announced} if announced else {})})]
    songs = [s for s in side_truth if s["kind"] == "song"]
    for i, s in enumerate(songs):
        t = t_start + s["start_s"]
        evs.append((t, "identifier", "track.started", {"play_id": play_id, "index": i, "offset_s": round(s["start_s"], 2)}))
        if titles:
            evs.append((t + 12, "identifier", "track.identified", {
                "play_id": play_id, "index": i, "method": method,
                **({"recognizer": "shazam"} if method == "recognizer" else {}),
                "evidence": ["38 matching prints at +0.1% speed"] if method == "local" else [f"{method}: title agrees"],
                "track": {"title": titles[i], "artist": record["artist"], "album": record["title"],
                          "record_id": record["record_id"], "side": side, "n": f"{side}{i + 1}"}}))
    end = side_truth[-1]["end_s"]
    evs.append((t_start + end, "identifier", "play.ended",
                {"play_id": play_id, "duration_s": round(end, 1), "quality": "clean",
                 "status": "labelled" if titles else "pending"}))
    if titles:
        evs.append((t_start + end + 1, "identifier", "play.labelled",
                    {"play_id": play_id, "record_id": record["record_id"], "side": side, "how": method}))
    return evs


def evening():
    """-> list of event_in dicts, time-ordered."""
    _, up_a = synth.render(synth.album_side(range(1, 6), song_s=40))
    _, tp_a = synth.render(synth.album_side(range(20, 24), song_s=40))
    _, ml_a = synth.render(synth.album_side(range(40, 44), song_s=40))
    ev = [(0, "identifier", "stream.changed", {"live": True}),
          (5, "web-api", "listeners.changed", {"count": 2, "where": [{"place": "Springfield", "n": 2}]})]
    ev += _side_events(1, up_a, 10, UP_A, UP, "A", "local")
    t = 400
    ev += _side_events(2, tp_a, t, None, TP, "A", "manual")              # first play: nobody knows it
    ev += [(t + 220, "catalog", "question.asked", {"question_id": "q-1", "kind": "what_record", "play_id": 2,
                                                   "prompt": "What was playing at 19:06? (4 tracks, 3 min)"}),
           (t + 300, "cli", "question.answered", {"question_id": "q-1", "answer": "record",
                                                  "record": {**TP, "side": "A"}}),
           (t + 301, "catalog", "record.added", TP),
           (t + 302, "identifier", "play.labelled", {"play_id": 2, "record_id": TP["record_id"], "side": "A", "how": "manual"}),
           (t + 303, "catalog", "catalog.updated", {"count": 289, "etag": "c0ffee01"})]
    t = 800
    ev += [(t - 30, "web-api", "party.changed", {"active": True, "mode": "auto", "party_id": 1765400000, "manual": False, "ends": 1765401800}),
           (t - 20, "web-api", "request.added", {"id": "r1", "artist": "Bee Gees", "title": "Stayin' Alive", "at": 1765400020.0, "votes": 1}),
           (t - 10, "web-api", "request.added", {"id": "r2", "artist": "Joy Division", "title": "Unknown Pleasures",
                                                 "record_id": UP["record_id"], "at": 1765400030.0, "votes": 1}),
           (t - 5, "web-api", "request.voted", {"id": "r2", "votes": 3})]
    ev += _side_events(3, ml_a, t, ["Run Wild", "Bustin' Loose", "Feel Good", "Gettin' Live"], ML, "A", "recognizer")
    ev += [(t + 200, "catalog", "record.committed", {**{k: ML[k] for k in ("record_id", "artist", "title")}, "rule": "handful",
                                                     "evidence": ["3 songs in tracklist order", "album name agrees on 3/3"]}),
           (t + 210, "cli", "record.undone", {"record_id": ML["record_id"]}),
           (t + 211, "identifier", "record.detached", {"record_id": ML["record_id"], "plays": 1, "reason": "left the catalog"}),
           (t + 230, "cli", "request.closed", {"id": "r1", "reason": "dropped"}),
           (t + 240, "identifier", "play.rejected", {"play_id": 3, "reason": "record undone", "retained_until": _ts(t + 240 + 180 * 86400)}),
           (t + 250, "cli", "play.restored", {"play_id": 3}),
           (t + 900, "web-api", "party.changed", {"active": False, "mode": "auto"}),
           (t + 905, "identifier", "stream.changed", {"live": False}),
           (t + 906, "web-api", "listeners.changed", {"count": 0, "where": []})]
    ev.sort(key=lambda e: e[0])
    return [{"v": 1, "ts": _ts(t), "source": s, "type": ty, "data": d} for t, s, ty, d in ev]


def catalog():
    """The collection after the evening: Unknown Pleasures and Twin Peaks (Mad Liberation was undone)."""
    def album(rec, kind, tracks, **kw):
        return {"id": rec["record_id"], "kind": kind, "rpm": 33, "artist": rec["artist"], "title": rec["title"],
                "year": kw.get("year"), "cover": None, "added": "2026-10-28T17:57:34Z", "last_played": None, "plays": 0,
                "shelf": None, "shelf_pos": None, "genre": None, "styles": None, "musicbrainz": None,
                "tracks": [{"n": n, "title": t, "heard": False} for n, t in tracks]}
    up = album(UP, "LP", [(f"A{i + 1}", t) for i, t in enumerate(UP_A)] + [("B1", "Shadowplay")], year="1979")
    tp = album(TP, "LP", [("1", "Never in My Life"), ("2", "Theme for an Imaginary Western"),
                          ("3", "Blood of the Sun"), ("4", "Nantucket Sleighride")])
    return {"version": 1, "generated": "2026-12-10", "count": 2, "albums": [up, tp]}
