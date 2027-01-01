"""The archive's console part (decision 111). It has no page of its own: it contributes to the catalog's pages.
On Review, one card per unfiled recording (listIncoming: hear it, name it, file it, join it, keep it as a session,
trash it) and the bulk cards; on a Library record, each side's takes (make master, trash, not this record). Every
change is one archive (or fingerprint store) operation."""
from __future__ import annotations

import re
import urllib.parse

from needlestack.console.pages import _act, _btn, _choice, _mmss, _when, e, rec_back as _rec_back

DIDNT_ANSWER = '<p class="msg err">The archive didn\'t answer: recordings it holds aren\'t shown, only the questions.</p>'


def player(take):
    """Listen to an archived take (the archive's FLAC through the console; seeks with byte ranges)."""
    return (f'<audio class="take" controls preload="none" src="{e(_act("takes", take, "audio"))}"></audio>')


WHY = {"overlong": "Too long for its side", "incomplete": "Part of a side", "set_aside": "Set aside",
       "waiting": "Waiting for its record", "unidentified": "Nothing named it"}


WHY_MORE = {"overlong": "More music than the side holds: a set, a skip that ran on, two sides without a gap.",
            "incomplete": "Pieced together from several plays of one side, but part of the side never reached the archive.",
            "set_aside": "Its play was set aside by hand (a skip, a dirty record, a set).",
            "waiting": "Its record isn't known yet (or isn't in the catalog): pick a guess, look it up, or name it below.",
            "unidentified": "No recognizer knew it: listen, then name it or keep it as a session."}


NEXT_RUN = "at the archive keeper's next run (within 5 minutes)"


LONGEST_SIDE_S = 1920.0           # = the keeper's SIDE_CAP_S: no vinyl side holds more than this


# what each choice does, and when: shown beside every button (decision 83: no button leaves you guessing)
DOES = {
    "file": "Moves it under that side now, however long or incomplete. The music library picks it up within 5 minutes.",
    "restore": f"Brings the play back with that label; the recording is filed under the side {NEXT_RUN}.",
    "restore_bare": "Brings the play back and judges its prints again now. If they name a record side, the recording "
                    f"is filed {NEXT_RUN}; if not, it waits here for a name.",
    "name": f"Labels the play now; the recording is filed under that side {NEXT_RUN} (it comes back here if it's too "
            "long for that side).",
    "join": f"Makes them one play of that side now; the recordings are spliced into one and filed {NEXT_RUN}.",
    "join_next": f"Makes the two one play now; the recordings are spliced into one {NEXT_RUN}.",
    "session": "Copies it to Sessions (a minute or two, longer for a long one), then removes it from here. "
               "Sessions are never in the music library.",
    "delete": "Moves the audio to the archive's trash now; it's deleted for good after the trash's time limit (7 days "
              "unless set otherwise), or sooner once the trash passes its size limit. Components → archive → Empty the "
              "trash deletes it at once.",
}


def coming(c, names, by_take, tz):
    """What happens to a recording the keeper already decided (a hidden card's line on Review)."""
    if c["what"] == "file":
        return (f'Decided: filed under {names.get(c["record_id"]) or c["record_id"]} side {c["side"]} {NEXT_RUN}. '
                'Nothing more to do here.')
    if c["what"] == "join":
        into = by_take.get(c["into"])
        when = f'the recording of {_when(into["recorded"], tz)}' if into else f'take {c["into"]}'
        return f"Decided: spliced onto {when} {NEXT_RUN}. Nothing more to do here."
    return f"Decided: its play was thrown out, so the recording is deleted {NEXT_RUN}."


def bulk(live, csrf, albums, names, asked=(), tz="UTC"):
    """Review's bulk cards: accept every labelled set-aside recording, trash the incomplete / unidentified ones."""
    from needlestack.archive.keeper import side_limits
    from needlestack.identifier import joins
    limit = side_limits({"albums": albums or []})
    names_of = lambda t: f'{names.get(t["record_id"]) or t["record_id"]} side {t["side"]}'   # noqa: E731
    ok = [t for t in live if joins.acceptable(t, limit) == "restore"]         # too-long ones: one at a time
    gone, cut, out = joins.flushable(live, asked), joins.incomplete(live), []

    def bulk(action, label, items, confirm):
        only = sum(1 for t in items if t["only_copy"])
        which = ", ".join(f'take {t["take"]} ({_when(t["recorded"], tz)}, {_mmss(t.get("music_s") or t["seconds"])})'
                          for t in items[:8]) + (f" and {len(items) - 8} more" if len(items) > 8 else "")
        return (f'<form method="post" action="{action}" onsubmit="return confirm(\'{confirm} {len(items)} recording(s)? '
                f'{only} exist nowhere else. {e(which)}\')"><input type="hidden" name="csrf" value="{e(csrf)}">'
                f'<input type="hidden" name="takes" value="{e(",".join(t["take"] for t in items))}">'
                f'<button>{e(label)}</button></form>')
    if ok:
        out.append(f'<div class="card"><b>{len(ok)} set aside but labelled with a record and side</b>'
                   f'<div class="muted">{e("; ".join(names_of(t) for t in ok))}</div>'
                   + _choice(_btn("/review/accept", f"Accept all {len(ok)}", csrf, cls="go", takes=",".join(t["take"] for t in ok)),
                             "Each play is brought back and its recording filed under its side " + NEXT_RUN
                             + ". Too-long recordings aren't included: decide those one at a time.")
                   + '</div>')
    if cut:
        out.append(f'<div class="card"><b>{len(cut)} incomplete side(s)</b> <span class="muted">pieced together from '
                   f'several plays, part of the side missing: {e("; ".join(names_of(t) for t in cut if t.get("record_id")))}'
                   '</span>' + _choice(bulk("/review/trash-incomplete", f"Move these {len(cut)} to the trash", cut, "Move to the trash:"), DOES["delete"])
                   + '</div>')
    if gone:
        out.append(f'<div class="card"><b>{len(gone)} nothing identified</b> <span class="muted">no song heard, no record '
                   'named, not next to other recordings</span>'
                   + _choice(bulk("/review/trash-unidentified", f"Move these {len(gone)} to the trash", gone, "Move to the trash:"), DOES["delete"]) + '</div>')
    return out


def rec_card(t, ri, stale, csrf, tz, albums, names, live, question):
    """One recording on Review: what the archive holds (t) and the question about its play (ri, may be None), drawn
    inside the card by question(ri, inner=True) (the catalog's review card). stale = Review's "you chose this" banner."""
    from needlestack.archive.keeper import side_limits
    from needlestack.identifier import joins
    limit = side_limits({"albums": albums or []})
    by_take = {x["take"]: x for x in live}
    found = [s for s in joins.suggest(live, albums or []) if any(by_take[x]["why"] == "set_aside" for x in s["takes"])]
    starts = {s["takes"][0]: s for s in found}
    part_of = {x: s["takes"][0] for s in found for x in s["takes"][1:]}
    nxt = {}
    for run in joins.chains(live):
        for x, y in zip(run, run[1:]):
            nxt[x["take"]] = y
    names_of = lambda t: f'{names.get(t["record_id"]) or t["record_id"]} side {t["side"]}'   # noqa: E731
    rec = names.get(t.get("record_id")) or t.get("record_id")
    music = t.get("music_s") or t["seconds"]
    head = [f'take {t["take"]}', _when(t["recorded"], tz), _mmss(music) + " of music", f'{t["bytes"] / 1e6:.0f} MB' if t.get("bytes") else ""]
    more = (t.get("short") or {}).get("why") or (t.get("overlong") or {}).get("why") or WHY_MORE[t["why"]]
    u = t.get("unfiled") or {}
    out = [f'<div class="card"><b>{e(WHY[t["why"]])}</b> <span class="muted">{e(" · ".join(x for x in head if x))}</span>',
           stale, f'<div class="muted">{e(more)}</div>']
    if u:
        out.append(f'<div class="muted">You said it isn\'t {e(names.get(u.get("record_id")) or u.get("record_id"))} side '
                   f'{e(u.get("side"))} ({e(_when(u.get("at"), tz))}).</div>')
    if rec:
        out.append(f'<div>Labelled: {e(rec)}' + (f' side {e(t["side"])}' if t.get("side") else "") + "</div>")
    if t["songs"]:
        out.append(f'<div class="muted">Heard: {e(", ".join(t["songs"]))}</div>')
    if music > LONGEST_SIDE_S:
        out.append(f'<div class="muted">{_mmss(music)} is more than any vinyl side holds: it is more than one record '
                   '(or both sides).</div>')
    s = starts.get(t["take"])
    if s:
        out.append(f'<div>With the next {len(s["takes"]) - 1} recording(s) this fits {e(s["record"])} side '
                   f'{e(s["side"])}, in order: {e(", ".join(s["songs"]))}</div>')
    if t["take"] in part_of:
        out.append(f'<div class="muted">Fits one side with the recording of '
                   f'{e(_when(by_take[part_of[t["take"]]]["recorded"], tz))}: join them there.</div>')
    out.append(f'<div class="row">{player(t["take"])}</div>')
    if ri:                                                       # the question about its play, inside its card
        out.append(question(ri, inner=True))
    how = joins.acceptable(t, limit)
    if how == "restore":
        out.append(_choice(_btn(_act("plays", t["take"], "restore"), f"Accept as {names_of(t)}", csrf, cls="go",
                                back="/review"), DOES["restore"]))
    elif how == "file" or (t["why"] == "incomplete" and t.get("record_id") and t.get("side")):
        warn = (f" It's {_mmss(music)}: longer than any vinyl side, so it's very likely not one side."
                if music > LONGEST_SIDE_S else "")
        out.append(_choice(_btn(_act("takes", t["take"], "file"), f"File under {names_of(t)} now"
                                + (" anyway" if t["why"] in ("incomplete", "overlong") else ""), csrf, cls="go" if not warn else ""),
                           DOES["file"] + warn))
    if s:
        out.append(_choice(f'<form method="post" action="{e(_act("plays", t["take"], "join"))}">'
                           f'<input type="hidden" name="csrf" value="{e(csrf)}">'
                           f'<input type="hidden" name="plays" value="{e(",".join(s["takes"][1:]))}">'
                           f'<input type="hidden" name="record_id" value="{e(s["record_id"])}">'
                           f'<input type="hidden" name="side" value="{e(s["side"])}">'
                           '<button class="go">Join them as one play of this side</button></form>', DOES["join"]))
    elif t["take"] in nxt and t["take"] not in part_of:
        nb = nxt[t["take"]]
        out.append(_choice(f'<form method="post" action="{e(_act("plays", t["take"], "join"))}">'
                           f'<input type="hidden" name="csrf" value="{e(csrf)}"><input type="hidden" name="plays" value="{e(nb["take"])}">'
                           f'<button>Join with the next recording ({e(_when(nb["recorded"], tz)[-5:])})</button></form>',
                           DOES["join_next"]))
    if albums and t["why"] != "incomplete":   # identified by ear, or named wrongly: name it (also brings a set-aside play back)
        target = (_act("review", ri["id"], "answer") if ri and ri["kind"] in ("what_record", "confirm_record")
                  else _act("plays", t["take"], "label"))
        extra = '<input type="hidden" name="answer" value="record">' if target.startswith("/review/") else ""
        out.append(_choice(f'<form method="post" action="{e(target)}" class="row addreq">'
                           f'<input type="hidden" name="csrf" value="{e(csrf)}"><input type="hidden" name="record_id" value="">{extra}'
                           f'<input type="hidden" name="rec" value="{e(t["take"])}">'
                           '<input name="pick" list="ns-albums" placeholder="It was… (artist or title)" autocomplete="off" size="30">'
                           '<input name="side" placeholder="Side" size="3"><button class="go" disabled>Name it</button></form>',
                           DOES["name"]))
    if t["why"] == "set_aside" and not how:
        out.append(_choice(_btn(_act("plays", t["take"], "restore"), "Bring the play back", csrf, back="/review"),
                           DOES["restore_bare"]))
    out.append(_choice(f'<form method="post" action="{e(_act("takes", t["take"], "session"))}" class="row">'
                       f'<input type="hidden" name="csrf" value="{e(csrf)}"><input name="title" placeholder="Session title (optional)">'
                       '<button>Keep as a session</button></form>', DOES["session"]))
    warn = "Its audio exists nowhere else." if t["only_copy"] else "A session holds a copy."
    out.append(_choice(f'<form method="post" action="{e(_act("takes", t["take"], "delete"))}" onsubmit="return confirm(\'Move this '
                       f'recording to the trash? {e(warn)}\')"><input type="hidden" name="csrf" value="{e(csrf)}">'
                       '<input type="hidden" name="back" value="/review"><button>Move to the trash</button></form>',
                       f'{DOES["delete"]} {warn}') + '</div>')
    return "".join(out)


# ---------- a Library record's takes ----------

SHOW = 3                                                 # spares shown before "N more recordings"


ROLE = {"best": "Master", "fill": "Fill", "spare": "Spare", None: "Not ranked yet"}


UNFILE_DOES = {
    "review": "Sets its play aside now (its prints stop counting for this record) and moves the recording to Review now, "
              "where you can name it, keep it or delete it.",
    "session": "Sets its play aside now and copies the recording to Sessions (a minute or two, longer for a long one); "
               "then it leaves the archive.",
    "delete": "Sets its play aside now and moves the recording to the archive's trash now (deleted for good after the "
              "trash's time limit: 7 days unless set otherwise).",
}


def unfile_choices(take, csrf, back):
    """Decision 88: any filed take - the master too - can be told it isn't this record."""
    act = _act("takes", take, "unfile")
    rows = [_choice(_btn(act, "Move it to Review", csrf, then="review", back=back), UNFILE_DOES["review"]),
            _choice(_btn(act, "Keep it as a session", csrf, then="session", back=back), UNFILE_DOES["session"]),
            _choice(f'<form method="post" action="{e(act)}" onsubmit="return confirm(\'Move this recording to the trash? It is '
                    f'deleted for good after the trash time limit.\')"><input type="hidden" name="csrf" value="{e(csrf)}"><input type="hidden" name="then" '
                    f'value="delete"><input type="hidden" name="back" value="{e(back)}"><button>Move it to the trash</button></form>',
                    UNFILE_DOES["delete"])]
    return '<details class="unfile"><summary>Not this record…</summary>' + "".join(rows) + "</details>"


def _take(t, side_s, csrf, back, tz):
    """One archived take: its role, when, how much music (against the side's length), its level, the songs heard;
    Make master / Let the keeper choose / Delete."""
    music = t.get("music_s", t["seconds"])
    bits = [_when(t["recorded"], tz), f"{_mmss(music)} of music" + (f" ({round(100 * music / side_s)}% of the side)" if side_s else "")]
    if t.get("clipped"):
        bits.append(f'{t["clipped"]} clipped')
    if t.get("peak_db") is not None:
        bits.append(f'peak {t["peak_db"]:.1f} dB')
    if t.get("quality") is not None:
        bits.append(f'score {t["quality"]:.2f}')
    if t.get("bytes"):
        bits.append(f'{t["bytes"] / 1e6:.0f} MB')
    role = ROLE.get(t["kept"], t["kept"]) + (" · chosen by you" if t["pinned"] else "")
    acts = []
    if t["pinned"]:
        acts.append(_btn(_act("takes", t["take"], "pin", "delete"), "Let the keeper choose", csrf, back=back))
    else:
        acts.append(_btn(_act("takes", t["take"], "pin"), "Keep as master" if t["kept"] == "best" else "Make master", csrf, back=back))
    if t["kept"] == "spare" and not t["pinned"]:
        acts.append(f'<form method="post" action="{e(_act("takes", t["take"], "delete"))}" onsubmit="return confirm(\'Move this take to the trash now? '
                    f'It is deleted for good after the trash time limit.\')"><input type="hidden" name="csrf" value="{e(csrf)}">'
                    f'<input type="hidden" name="back" value="{e(back)}"><button>Move to the trash</button></form>')
    acts.append(unfile_choices(t["take"], csrf, back))
    songs = ", ".join(t.get("songs") or [])
    tail = (f'<br><span class="muted">heard: {e(songs)}</span>' if songs else "") + (
        f'<br><span class="muted">pruned after {e(_when(t["prune_after"], tz))}</span>' if t.get("prune_after") else "")
    return (f'<div class="take"><span class="role {"best" if t["kept"] == "best" else ""}">{e(role)}</span>'
            f'<span class="grow">' + " · ".join(e(b) for b in bits) + tail + "</span>" + "".join(acts) + "</div>")


def side_takes(ts, side_s, csrf, back, tz):
    """A Library record side's takes: master, fills and pinned first, then SHOW spares and "N more recordings"."""
    top = [t for t in ts if t["kept"] in ("best", "fill") or t["pinned"]]
    rest = [t for t in ts if t not in top]
    out = "".join(_take(t, side_s, csrf, back, tz) for t in top + rest[:SHOW])
    if rest[SHOW:]:
        out += (f"<details><summary>{len(rest) - SHOW} more recording{'' if len(rest) - SHOW == 1 else 's'}</summary>"
                + "".join(_take(t, side_s, csrf, back, tz) for t in rest[SHOW:]) + "</details>")
    return out


# ---------- what the catalog's pages ask of this part ----------

def incoming(con):
    """The archive's unfiled takes for Review (listIncoming), or None when it doesn't answer."""
    try:
        code, inc = con.api("listIncoming")
        return inc["takes"] if code == 200 else None
    except Exception:
        return None


def record_takes(con, rid):
    """A record's takes by side (listTakes), or None when the archive doesn't answer."""
    try:
        code, out = con.api("listTakes", query={"record_id": rid})
    except Exception:
        return None
    return out if code == 200 and isinstance(out, dict) and "sides" in out else None


# ---------- the part ----------

NAV = []                                                  # no page of its own: its cards are on Review and the Library


def review_bulk(h, m, f):
    """Accept every labelled recording, or delete every one nothing identified: only those the page listed
    (`takes`) that still qualify now, one operation each (restorePlay / fileTake, deleteTake)."""
    from needlestack.identifier import joins
    con, what = h.con, m["what"]
    listed = {x for x in f.get("takes", "").split(",") if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", x)}
    try:
        code, out = con.api("listIncoming")
        takes = out["takes"] if code == 200 else []
    except Exception as ex:
        return h.go("/review?err=1&msg=" + urllib.parse.quote(f"The archive didn't answer: {ex}"))
    if what == "accept":
        from needlestack.archive.keeper import side_limits
        limit = side_limits({"albums": con.albums() or []})
        todo = [(t, "restore") for t in takes if t["take"] in listed and joins.acceptable(t, limit) == "restore"]
        calls = [("restorePlay", {"id": t["take"]}) if how == "restore" else ("fileTake", {"take": t["take"]})
                 for t, how in todo]
    else:
        pick = joins.incomplete if what == "trash-incomplete" else joins.flushable
        calls = [("deleteTake", {"take": t["take"]}) for t in pick(takes) if t["take"] in listed]
    done, bad = 0, []
    for op_id, params in calls:
        try:
            code, out = con.api(op_id, None, **params)
        except Exception as ex:
            code, out = 0, {"error": str(ex)}
        if 200 <= code < 300:
            done += 1
            con.acted(op_id, params, None, {}, "Accepted: filed under its side at the archive keeper's next run (within "
                      "5 minutes)." if what == "accept" else "Moved to the archive's trash now.")
        else:
            bad.append(f"{next(iter(params.values()))}: {(out or {}).get('error', code)}")
    note = (f"Accepted {done}: each is filed under its side at the archive keeper's next run (within 5 minutes)."
            if what == "accept"
            else f"Moved {done} recording(s) to the archive's trash now.") + (f" {len(bad)} failed: " + "; ".join(bad[:3]) if bad else "")
    return h.go("/review?" + ("err=1&" if bad else "") + "msg=" + urllib.parse.quote(note))


POST = {r"/review/(?P<what>accept|trash-unidentified|trash-incomplete)": review_bulk}
TAKE = r"/takes/(?P<take>[A-Za-z0-9_-]{1,64})"
ACTIONS = {
    TAKE + "/pin": ("pinTake", lambda m, f: {"take": m["take"]}, lambda f: None, _rec_back),
    TAKE + "/pin/delete": ("unpinTake", lambda m, f: {"take": m["take"]}, lambda f: None, _rec_back),
    TAKE + "/delete": ("deleteTake", lambda m, f: {"take": m["take"]}, lambda f: None, _rec_back),
    TAKE + "/session": ("saveTakeSession", lambda m, f: {"take": m["take"]},
                        lambda f: {"title": f["title"].strip()[:200]} if f.get("title", "").strip() else {}, "/review"),
    TAKE + "/file": ("fileTake", lambda m, f: {"take": m["take"]}, lambda f: None, "/review"),
    TAKE + "/unfile": ("unfileTake", lambda m, f: {"take": m["take"]},
                       lambda f: {"then": f["then"] if f.get("then") in ("review", "session", "delete") else "review"},
                       _rec_back),
}
DOWNLOADS = {TAKE + "/audio": "getTakeAudio"}
DONE = {
    "pinTake": "Chosen as the master: the archive keeper makes it so within a few minutes, and the music library follows.",
    "unpinTake": "The archive keeper chooses this side's master again (on its next run).",
    "deleteTake": "Moved to the archive's trash now: deleted for good after the trash's time limit.",
    "saveTakeSession": "Copying it to Sessions: there in a minute or two (longer for a long one), then it leaves Review.",
    "fileTake": "Filed under its side now. The music library picks it up within 5 minutes.",
}
UNFILED = {
    "review": "Not this record: its play is set aside now, and the recording is in Review now: name it, keep it or delete "
              "it there.",
    "session": "Not this record: its play is set aside now; the recording is being copied to Sessions (a minute or two, "
               "longer for a long one), then it leaves the archive.",
    "delete": "Not this record: its play is set aside and the recording moved to the archive's trash, now.",
}


def after(h, op_id, code, payload, out, raw, f, back):
    if 200 <= code < 300 and op_id == "unfileTake":
        return UNFILED[payload["then"]], back
    return None, back
