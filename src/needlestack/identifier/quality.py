"""Judging a play (docs/identifier.md section 5): measured track lengths against published ones.

Ported from the prototype's fpstore.assess / _interludes. Pure: no store.
"""
from __future__ import annotations

TRACK_TOL = 0.10        # measured vs published, either way
MIN_COVERAGE = 0.75     # below this the play is suspect
INTERLUDE_S = 90.0      # unnamed catalog tracks this short may be inferred
FILL_TOL_S = 3.0        # gap detection granularity: never stricter than this
UNCOUNTED = ("short", "long", "cut")


def _fits(d, want):
    return abs(d - want) <= max(TRACK_TOL * want, FILL_TOL_S)


def _interludes(items, lens):
    """Short unnamed catalog tracks placed by the side's timing; a named track long by exactly them is split."""
    if not lens or not items:
        return items
    out = []

    def missing(lo, hi):
        ps = [p for p in sorted(lens) if lo < p < hi]
        return ps if ps and all(lens[p] and lens[p] <= INTERLUDE_S for p in ps) else None

    def infer(ps, t0):
        for p in ps:
            out.append([{"pos": p, "start_t": round(t0, 2), "end_t": round(t0 + lens[p], 2), "source": "inferred"},
                        lens[p], lens[p], 1.0, "inferred"])
            t0 += lens[p]

    first = items[0][0]
    ps = missing(0, first["pos"])
    if ps and first["start_t"] > 0 and _fits(first["start_t"], sum(lens[p] for p in ps)):
        infer(ps, 0.0)
    for j, it in enumerate(items):
        nxt = items[j + 1][0] if j + 1 < len(items) else None
        r, L, d, _, v = it
        ps = missing(r["pos"], nxt["pos"] if nxt else max(lens) + 1)
        if ps and v == "long" and L and _fits(d, L + sum(lens[p] for p in ps)):
            out.append([r, L, L, 1.0, "split"])
            infer(ps, max(0.0, r["start_t"]) + L)
            continue
        out.append(it)
        if ps and nxt is not None:
            gap = max(0.0, nxt["start_t"]) - (r["end_t"] if r["end_t"] is not None else nxt["start_t"])
            if gap > 0 and _fits(gap, sum(lens[p] for p in ps)):
                infer(ps, r["end_t"])
    return out


def judge(side, side_tracks, tracks, duration_s):
    """side: letter ("A") or "?N"; side_tracks: [{pos, len}] of the side in the catalog; tracks: the play's
    [{pos, start_t, end_t, source}] in order (end_t None = to the end of the play). Returns
    {"verdict", "coverage", "qscore", "tracks": [{pos, verdict}], "reasons"}."""
    lens = {t["pos"]: t.get("len") for t in side_tracks}
    known = [v for v in lens.values() if v]
    # letterless catalog numbering: the "side" is the whole album, so coverage would always look low
    side_len = sum(known) if lens and len(known) >= len(lens) / 2 and side and not side.startswith("?") else None
    items = []
    rows = sorted(tracks, key=lambda r: r["start_t"])
    for j, r in enumerate(rows):
        L = lens.get(r["pos"])
        end = r["end_t"] if r["end_t"] is not None else (duration_s or 0)
        d = max(0.0, end - max(0.0, r["start_t"]))
        ratio = d / L if L else None
        if r["source"] == "length":
            v = "assumed"
        elif not L:
            v = "unknown"
        elif ratio > 1 + TRACK_TOL:
            v = "long"
        elif r["start_t"] < 0:
            v = "partial"
        elif ratio < 1 - TRACK_TOL:
            v = "cut" if j == len(rows) - 1 else "short"
        else:
            v = "ok"
        items.append([r, L, d, ratio, v])
    items = _interludes(items, lens)
    for a, b in zip(items, items[1:]):          # short + long neighbours that sum right: one misplaced boundary
        if {a[4], b[4]} == {"short", "long"} and abs((a[2] + b[2]) - (a[1] + b[1])) <= TRACK_TOL * (a[1] + b[1]) / 2:
            a[4] = b[4] = "shifted"
    clean = total = 0.0
    reasons = []
    for r, L, d, ratio, v in items:
        if v in UNCOUNTED:
            reasons.append(f"track {r['pos']} {v} ({100 * ratio:.0f}% of {L:.0f}s)")
        else:
            clean += min(d, L) if L else d
            if v == "shifted":
                reasons.append(f"track {r['pos']} boundary off ({100 * ratio:.0f}% of {L:.0f}s)")
            elif v == "inferred":
                reasons.append(f"track {r['pos']} inferred from the side's timing ({L:.0f}s)")
        total += d
    coverage = clean / side_len if side_len else None
    if coverage is not None and coverage < MIN_COVERAGE:
        reasons.insert(0, f"covers {100 * coverage:.0f}% of the side cleanly")
        verdict = "suspect"
    else:
        verdict = "partial" if any(it[4] in UNCOUNTED for it in items) else "clean"
    qscore = round(min(1.0, coverage) if coverage is not None else (clean / total if total else 0.0), 3)
    return {"verdict": verdict, "coverage": None if coverage is None else round(coverage, 3), "qscore": qscore,
            "tracks": [{"pos": it[0]["pos"], "start_t": it[0]["start_t"], "verdict": it[4]} for it in items],
            "reasons": reasons}
