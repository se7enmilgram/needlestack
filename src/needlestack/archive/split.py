"""Find where each song on a side starts, so the music library gets one file per song (decision 52).

Predict, then snap:

1. Predict every boundary from the catalog's published track lengths, stretched to the side's measured music span
   (turntables run a little fast or slow). Shazam offsets the identifier saw during the play (manifest `marks`)
   pin boundaries they agree with, and lengths are interpolated between pins.
2. Snap each predicted boundary to the quietest stretch of the FLAC near it. A quiet stretch well below the music is
   a gap ("gap"); the cut goes in its middle. Songs that run into each other have no gap: the cut stays at the
   prediction ("estimated") with no fade, so gapless playback still sounds like the record.

A side that can't be predicted (missing lengths, lengths that don't fit the side, one song) is not split: `why` says
why, and the exporter keeps it as one file. Splitting never drops audio: the songs cover the whole trimmed side.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess

from .keeper import side_of

VERSION = 3          # bump when the algorithm changes: cached cuts are recomputed
HOP_S = 0.05         # loudness resolution
RATE = 8000          # analysis rate (mono)
SMOOTH = 5           # frames averaged (power) before looking for a valley: 0.25 s
RATIO = (0.9, 1.1)   # plausible (side span / published lengths)
LIFT_SLACK = (8.0, 0.03)  # ... for the first songs only (needle lifted early): within max(8 s, 3 %), tight so a
                          # song cut short isn't taken for a whole one
GAP_DEPTH_DB = 15.0  # a gap is at least this far below the side's typical music level ...
GAP_MIN_S = 0.3      # ... for at least this long
WINDOW_S = 10.0      # how far from a length prediction a gap may be
PIN_WINDOW_S = 6.0   # ... and from a Shazam pin
PIN_AGREE_S = 20.0   # a pin further than this (or 10 % of the elapsed side) from the length prediction is ignored
MIN_SONG_S = 15.0


def norm(title):
    """'Ready to Die (2005 Remaster)' -> 'readytodie'."""
    t = re.sub(r"[(\[].*?[)\]]", "", (title or "").lower())
    return re.sub(r"[^a-z0-9]", "", t)


def side_tracks(record, side):
    """The record's tracks on one side, in catalog order: [{"n", "title", "len"}]."""
    return [{"n": str(t.get("n") or "").upper(), "title": t.get("title") or "", "len": t.get("len")}
            for t in record.get("tracks", []) if side_of(str(t.get("n") or "").upper()) == side]


def cache_key(m, tracks):
    raw = [VERSION, m.get("take"), m.get("trim"), m.get("marks"), m.get("recorded"),
           [(t["n"], t["title"], t["len"]) for t in tracks]]
    return hashlib.sha1(json.dumps(raw, sort_keys=True).encode()).hexdigest()


def loudness(path):
    """dBFS per HOP_S of the whole FLAC (mono, RATE). Needs numpy."""
    import numpy as np
    pcm = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(path), "-ac", "1", "-ar", str(RATE),
                          "-f", "s16le", "-"], capture_output=True, check=True).stdout
    return frames_db(np.frombuffer(pcm, dtype=np.int16).astype(np.float64) / 32768, RATE)


def frames_db(x, rate):
    """dBFS per HOP_S of mono float samples."""
    import numpy as np
    n = int(rate * HOP_S)
    x = np.asarray(x, dtype=np.float64)
    x = x[: len(x) // n * n].reshape(-1, n)
    return 10 * np.log10(np.mean(x * x, axis=1) + 1e-12)


def _marks_at(m, tracks):
    """[(track index, file time)] for the manifest's Shazam marks (seconds on the take's timeline) that name exactly
    one song on this side."""
    rec = m.get("recorded") or {}
    if rec.get("take_start") is None or rec.get("start") is None:
        return []
    off = rec["take_start"] - rec["start"]
    names = [norm(t["title"]) for t in tracks]
    out = []
    for mk in m.get("marks") or []:
        k = norm(mk.get("title"))
        hit = [i for i, n in enumerate(names) if k and n and (n == k or (min(len(n), len(k)) >= 5 and (n.startswith(k) or k.startswith(n))))]
        if len(hit) == 1:
            out.append((hit[0], off + float(mk["t"])))
    return out


def _fit(lens, start, end):
    r = (end - start) / sum(lens)
    return r if RATIO[0] <= r <= RATIO[1] else None


def opener(m, tracks):
    """Index of the song the take starts on, from its Shazam marks alone (no audio, so cheap enough for the keeper):
    the earliest song a mark names near the identifier's take start. None when no mark is there."""
    rec = m.get("recorded") or {}
    if rec.get("take_start") is None or rec.get("start") is None:
        return None
    off = rec["take_start"] - rec["start"]
    near = [i for i, t in _marks_at(m, tracks) if abs(t - off) <= PIN_WINDOW_S + 2]
    return min(near) if near else None


def predict(m, tracks):
    """-> plan {"first", "last", "start", "end", "pins": {track index: file time}, "ratio"} or raises ValueError(why).

    "first" > 0 when the needle went down later in the side: a Shazam mark puts a later song at the take's start and
    the songs from there to the side's end fit the take. "last" < len(tracks) when the needle was lifted early: the
    side doesn't fit, but its songs from "first" up to "last" (exclusive) fit within LIFT_SLACK."""
    trim = m.get("trim")
    if not trim:
        raise ValueError("no music found in the take")
    if len(tracks) < 2:
        raise ValueError("one song" if tracks else "no songs listed for this side")
    start, end = float(trim["start_s"]), float(trim["end_s"])
    lens = [t["len"] for t in tracks]
    marks = _marks_at(m, tracks)
    first, last = 0, len(lens)
    if all(lens) and _fit(lens, start, end) is None:
        opener = [i for i, t in marks if abs(t - start) <= PIN_WINDOW_S + 2 and i > 0]
        f0 = opener[0] if opener else 0
        if opener and _fit(lens[f0:], start, end):
            first = f0
        else:
            lifted = [(abs(end - start - sum(lens[f0:n])), n) for n in range(f0 + 1, len(lens))
                      if abs(end - start - sum(lens[f0:n])) <= max(LIFT_SLACK[0], LIFT_SLACK[1] * sum(lens[f0:n]))]
            if not lifted:
                raise ValueError(f"track lengths don't fit the side ({(end - start) / sum(lens):.2f}x)")
            first, last = f0, min(lifted)[1]
    lens = lens[first:last]
    k = len(lens)
    if k < 2:
        if first or last < len(tracks):
            return {"first": first, "last": last, "start": start, "end": end, "pins": {},
                    "ratio": (end - start) / lens[0], "lens": lens}
        raise ValueError("one song")
    pins = {}
    for i, t in marks:
        i -= first
        if 0 < i < k and start + MIN_SONG_S < t < end - MIN_SONG_S:
            pins.setdefault(i, t)
    ratio = _fit(lens, start, end) if all(lens) else None
    if ratio:
        for i, t in list(pins.items()):                      # a pin far from the length prediction is a misread
            exp = start + ratio * sum(lens[:i])
            if abs(t - exp) > max(PIN_AGREE_S, 0.1 * (exp - start)):
                del pins[i]
    anchors = sorted({0: start, k: end, **pins}.items())
    for (a, ta), (b, tb) in zip(anchors, anchors[1:]):
        if b - a == 1:
            continue
        if not all(lens[a:b]):
            raise ValueError("no published length for " + ", ".join(tracks[first + i]["n"] for i in range(a, b) if not lens[i]))
        r = _fit(lens[a:b], ta, tb)
        if r is None:
            raise ValueError(f"track lengths don't fit {tracks[first + a]['n']}..{tracks[first + b - 1]['n']} "
                             f"({(tb - ta) / sum(lens[a:b]):.2f}x)")
        ratio = ratio or r
    return {"first": first, "last": last, "start": start, "end": end, "pins": pins, "ratio": ratio, "lens": lens}


def _smooth(loud):
    import numpy as np
    p = np.convolve(10 ** (loud / 10), np.ones(SMOOTH) / SMOOTH, mode="same")
    return 10 * np.log10(p + 1e-12)


def snap(loud, t, window, music_db):
    """-> (cut time, "gap" | "estimated", depth dB). loud = smoothed dB per HOP_S."""
    import numpy as np
    lo, hi = max(0, int((t - window) / HOP_S)), min(len(loud), int((t + window) / HOP_S) + 1)
    if hi - lo < 3:
        return t, "estimated", 0.0
    w = loud[lo:hi]
    bar = music_db - GAP_DEPTH_DB
    quiet = w < bar
    best = None                                             # the deepest quiet run; ties -> nearest the prediction
    i = 0
    while i < len(w):
        if not quiet[i]:
            i += 1
            continue
        j = i
        while j < len(w) and quiet[j]:
            j += 1
        if (j - i) * HOP_S >= GAP_MIN_S:
            low = float(np.min(w[i:j]))
            a = b = i + int(np.argmin(w[i:j]))                 # the deepest part: a gap, not the quiet intro after it
            while a > i and w[a - 1] < low + 6:
                a -= 1
            while b < j - 1 and w[b + 1] < low + 6:
                b += 1
            mid = (lo + (a + b + 1) / 2) * HOP_S
            depth = music_db - low
            score = depth - 0.5 * abs(mid - t)
            if best is None or score > best[0]:
                best = (score, mid, depth)
        i = j
    if best is None:
        return t, "estimated", round(music_db - float(np.min(w)), 1)
    return best[1], "gap", round(best[2], 1)


SILENT_DB = 30.0     # "silence" = this far below the music (lead-in, run-out, a stopped deck)


def _runs(mask):
    """[(i, j)] index runs where mask is true."""
    out, i = [], 0
    while i < len(mask):
        if mask[i]:
            j = i
            while j < len(mask) and mask[j]:
                j += 1
            out.append((i, j))
            i = j
        else:
            i += 1
    return out


def refine_span(m, s, music_db):
    """The music span from the fine loudness, starting from the manifest's 1 s trim.

    Start: the recorder keeps ~20 s of pre-roll before the identifier's take start; anything before a silence there is
    the tail of the previous play, not this side. End: never cut music short - run on to the first silence at or after
    the trim's end (a quiet outro can sit under the 1 s trim threshold), or to the end of the file."""
    start, end = float(m["trim"]["start_s"]), float(m["trim"]["end_s"])
    total = len(s) * HOP_S
    quiet = s < music_db - SILENT_DB
    rec = m.get("recorded") or {}
    if rec.get("take_start") is not None and rec.get("start") is not None:
        off = rec["take_start"] - rec["start"]
        lim = int((off + 3) / HOP_S)
        for i, j in _runs(quiet[int(start / HOP_S):lim]):
            i, j = i + int(start / HOP_S), j + int(start / HOP_S)
            if (j - i) * HOP_S >= 1.5 and j * HOP_S > start:
                start = max(start, j * HOP_S - 0.3)
    after = int(max(start, end - 5) / HOP_S)
    tail = [(i + after, j + after) for i, j in _runs(quiet[after:]) if (j - i) * HOP_S >= 1.0]
    end = min(total, tail[0][0] * HOP_S + 0.5) if tail else total
    return round(start, 2), round(max(end, start), 2)


LOUD_DB = 15.0       # music = at least this close to the side's music level for LOUD_MIN_S
LOUD_MIN_S = 1.0
GROOVE_DB = 20.0     # lead-in groove (after the drop thump) = this far below the music for GROOVE_MIN_S or more
GROOVE_MIN_S = 0.5
LEAD_MAX_S = 45.0    # longest lead-in looked at
TAIL_MAX_S = 60.0    # run-out: looked for this far back from the end
KEEP_S = 0.25        # left before the first song / after the last
DROP_S = 1.5         # the needle drop: anything may be loud this long after the span starts ...
SOUND_DB = 12.0      # ... after it, a frame within this of the music is music, however brief


def needle(s, music_db, start, end):
    """Trim the needle drop and the run-out groove off the music span: (start, end).

    Lead-in: the drop thump is about as loud as the music and the groove noise after it sits ~25 dB under, so a
    threshold over the needle-up floor counts both as music. The first second within LOUD_DB of the music level is
    where the music starts (or the first frame within SOUND_DB of it after the drop, DROP_S, so the peaks of a quiet
    uneven intro count); the span starts at the end of the last stretch of groove before it (GROOVE_DB under the
    music), less KEEP_S. Only when nothing before that point lasts a second at music level, so a song that opens
    loudly is never cut, and a quiet intro that never drops to groove level is kept whole.
    Run-out: after the last second at music level, the first second of silence (SILENT_DB under) ends the side,
    if nothing after it comes back above groove level (a quiet coda after a pause is kept)."""
    import numpy as np
    H = HOP_S
    a, b = int(start / H), int(end / H)
    rel = np.asarray(s[a:b]) - music_db
    n, w = len(rel), int(LOUD_MIN_S / H)
    if n < 4 * w:
        return start, end
    loud = rel > -LOUD_DB
    run = np.convolve(loud.astype(int), np.ones(w, int), mode="valid") == w      # run[i]: frames i..i+w all loud
    lim = min(len(run), int(LEAD_MAX_S / H))
    on = int(np.argmax(run[:lim])) if run[:lim].any() else None
    d = int(DROP_S / H)
    sound = np.nonzero(rel[d:lim] > -SOUND_DB)[0]
    if on is not None and len(sound):
        on = min(on, d + int(sound[0]))          # a quiet, uneven intro has peaks: never cut past the first one
    new_start = start
    if on:
        groove = [(i, j) for i, j in _runs(rel[:on] < -GROOVE_DB) if (j - i) * H >= GROOVE_MIN_S]
        if groove:
            new_start = start + max(0.0, groove[-1][1] * H - KEEP_S)
    new_end = end
    lo = max(0, len(run) - int(TAIL_MAX_S / H))
    hits = np.nonzero(run[lo:])[0]
    if len(hits):
        off = lo + int(hits[-1]) + w                                              # frame after the last loud second
        quiet = [(i + off, j + off) for i, j in _runs(rel[off:] < -SILENT_DB) if (j - i) * H >= 1.0]
        if quiet and not (rel[quiet[0][0]:] > -GROOVE_DB).any():
            new_end = start + quiet[0][0] * H + KEEP_S
    return round(new_start, 2), round(max(new_end, new_start), 2)


def span(m, loud):
    """The music span of a take (it has a trim) from its loudness, needle drop and run-out off:
    (start, end, music_db, smoothed loudness)."""
    import numpy as np
    s = _smooth(np.asarray(loud))
    music = s[int(m["trim"]["start_s"] / HOP_S):int(m["trim"]["end_s"] / HOP_S)]
    music_db = float(np.percentile(music, 60)) if len(music) else -20.0
    a, b = needle(s, music_db, *refine_span(m, s, music_db))
    return a, b, music_db, s


def cuts(m, tracks, loud):
    """-> {"songs": [{"n", "title", "start_s", "end_s", "cut", ...}], "ratio", "first"} or {"why": reason}.

    `loud` = loudness() of the take's FLAC. "cut" says how the song's START was found ("trim" for the first song).
    Boundaries are found left to right; each prediction is re-anchored on the last gap found, so a side ratio that is
    slightly off doesn't add up along the side."""
    import numpy as np
    if not m.get("trim"):
        return {"why": "no music found in the take"}
    a, b, music_db, s = span(m, loud)
    whole = {"span": [a, b], "music_db": round(music_db, 1)}
    if len(tracks) < 2:
        return {"why": "one song" if tracks else "no songs listed for this side", **whole}
    if not any(t["len"] for t in tracks) and not m.get("marks"):
        return {"why": "no published lengths and nothing heard to place the songs", **whole}
    try:
        p = predict({**m, "trim": {"start_s": a, "end_s": b}}, tracks)
    except ValueError as e:
        return {"why": str(e), **whole}
    start, end, lens, pins, first = p["start"], p["end"], p["lens"], p["pins"], p["first"]
    k = len(lens)
    bounds, left = [], (0, start)
    for i in range(1, k):
        if i in pins:
            t, how = pins[i], "pin"
        else:
            b, tb = next(((j, pins[j]) for j in sorted(pins) if j > i), (k, end))
            a, ta = left
            t, how = ta + (tb - ta) * sum(lens[a:i]) / sum(lens[a:b]), "length"
        c, found, depth = snap(s, t, PIN_WINDOW_S if how == "pin" else WINDOW_S, music_db)
        bounds.append({"t": round(c, 3), "cut": found, "from": how, "depth_db": depth, "predicted": round(t, 1)})
        if found == "gap" or how == "pin":
            left = (i, c)
    # cuts on a 10 ms grid: a whole number of samples at 44.1/48 kHz, so every tool cuts at the same sample
    edges = [round(x, 2) for x in [start] + [b["t"] for b in bounds] + [end]]
    if any(y - x < MIN_SONG_S for x, y in zip(edges, edges[1:])):
        return {"why": "boundaries too close together (a song under 15 s)", **whole}
    songs = []
    for i in range(k):
        tr, b = tracks[first + i], bounds[i - 1] if i else None
        songs.append({"n": tr["n"], "title": tr["title"], "start_s": edges[i], "end_s": edges[i + 1],
                      "cut": b["cut"] if b else "trim", **({"from": b["from"], "depth_db": b["depth_db"],
                                                            "predicted": b["predicted"]} if b else {})})
    return {"songs": songs, "ratio": round(p["ratio"], 4) if p["ratio"] else None, "first": first, "last": p["last"],
            "span": [start, end], "music_db": round(music_db, 1)}


def split_side(flac, m, tracks):
    """cuts() for one take. Sides that can't be split still get their `span` (needle drop and run-out trimmed)."""
    if not m.get("trim"):
        return {"why": "no music found in the take"}
    try:
        import numpy  # noqa: F401
    except ImportError:
        return {"why": "numpy not installed (pip install needlestack[archive])"}
    return cuts(m, tracks, loudness(flac))


def main(argv=None):
    """Dry run: print how every best take would be split."""
    import argparse
    from .export import best_takes, fetch
    ap = argparse.ArgumentParser(prog="python -m needlestack.archive.split", description=main.__doc__)
    ap.add_argument("--root", required=True)
    ap.add_argument("--catalog", required=True)
    ap.add_argument("--take", action="append", help="only these takes")
    a = ap.parse_args(argv)
    albums = {x["id"]: x for x in json.loads(fetch(a.catalog)).get("albums", [])}
    for flac, m in best_takes(a.root):
        if a.take and m["take"] not in a.take:
            continue
        rec = albums.get(m.get("record_id"))
        if not rec:
            continue
        tracks = side_tracks(rec, m.get("side"))
        r = split_side(flac, m, tracks)
        print(f"\n{rec['artist']} - {rec['title']} side {m['side']} (take {m['take']}): "
              + (f"NOT SPLIT: {r['why']}" if "why" in r else f"{len(r['songs'])} songs, ratio {r['ratio']}"
                 + (f", needle down at {r['songs'][0]['n']}" if r.get("first") else "")
                 + (f", span {r['span']} (trim {m['trim']['start_s']}-{m['trim']['end_s']})" if "span" in r else "")))
        for s in r.get("songs", []):
            extra = f"  {s['cut']:9s} from {s['from']:6s} predicted {s['predicted']:7.1f} depth {s['depth_db']:5.1f}" \
                if "from" in s else "  trim"
            print(f"  {s['n']:4s} {s['start_s']:7.1f}-{s['end_s']:7.1f} {s['title'][:40]:40s}{extra}")


if __name__ == "__main__":
    main()
