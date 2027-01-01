"""The fingerprint store's console part (decision 111). No page of its own: on a Library record, each side's plays
(set one aside, bring it back); on Review, the recordings' name / join / bring back buttons act on plays. Every change
is one prints operation."""
from __future__ import annotations

from needlestack.console.pages import _act, _btn, _when, _mmss, e, rec_back as _rec_back

PLAY = {"labelled": "kept", "provisional": "kept (provisional)", "pending": "waiting for a record", "building": "playing now",
        "rejected": "set aside"}


def _play(p, csrf, back, tz):
    """One stored play of a side: when, how long, how it judged, and (set aside, prints still kept) Bring back."""
    bits = [_when(p["started"], tz), _mmss(p["duration_s"]), p.get("quality") or "", PLAY.get(p["status"], p["status"])]
    if p.get("prints") is not None:
        bits.append(f'{p["prints"]:,} prints')
    note = p.get("note") or ""
    note = note.split(" || ")[-1] if " || " in note else note
    act = ""
    if p["status"] == "rejected" and p.get("retained_until") and not note.startswith("superseded"):
        act = _btn(_act("plays", p["play_id"], "restore"), "Bring back", csrf, back=back)
    elif p["status"] == "rejected" and p.get("retained_until"):
        note += f' (prints kept until {_when(p["retained_until"], tz)})'
    elif p["status"] in ("labelled", "provisional", "pending"):
        act = (f'<form method="post" action="{e(_act("plays", p["play_id"], "reject"))}" onsubmit="return confirm(\'Set this play aside? '
               f'Its prints stop counting (Bring back undoes it while they are kept).\')"><input type="hidden" name="csrf" value="{e(csrf)}">'
               f'<input type="hidden" name="back" value="{e(back)}"><button>Set aside</button></form>')
    cls = "gone" if p["status"] == "rejected" else "best" if p["status"] in ("labelled", "provisional") else ""
    return (f'<div class="take {cls}"><span class="grow">#{p["play_id"]} · ' + " · ".join(e(b) for b in bits if b)
            + (f'<br><span class="muted">{e(note)}</span>' if note and p["status"] == "rejected" else "") + f"</span>{act}</div>")


def side_plays(ps, csrf, back, tz):
    """A Library record side's plays, folded: how many kept, set aside, waiting."""
    n = {w: sum(1 for p in ps if p["status"] in st) for w, st in (("kept", ("labelled", "provisional")), ("set aside", ("rejected",)),
                                                                  ("waiting", ("pending", "building")))}
    return ('<details style="margin-top:.3em"><summary>' + f'{len(ps)} play{"" if len(ps) == 1 else "s"}: '
            + ", ".join(f"{v} {w}" for w, v in n.items() if v) + "</summary>" + "".join(_play(p, csrf, back, tz) for p in ps) + "</details>")


def record_plays(con, rid):
    """A record's plays (listPlays), or None when the fingerprint store doesn't answer."""
    try:
        code, out = con.api("listPlays", query={"record_id": rid})
    except Exception:
        return None
    return out["plays"] if code == 200 and isinstance(out, dict) and "plays" in out else None


# ---------- the part ----------

NAV = []


def _join_body(f):
    """joinPlays from a form: plays = "511,512", record_id and side optional."""
    plays = [int(x) for x in f.get("plays", "").replace(" ", "").split(",") if x.isdigit()][:20]
    return {"plays": plays, **({"record_id": f["record_id"]} if f.get("record_id") else {}),
            **({"side": f["side"].strip().upper()[:8]} if f.get("side", "").strip() else {})}


PLAY_ID = r"/plays/(?P<id>[0-9]{1,12})"
ACTIONS = {
    PLAY_ID + "/reject": ("rejectPlay", lambda m, f: {"id": m["id"]},
                          lambda f: {"reason": f["reason"].strip()[:200]} if f.get("reason", "").strip() else {}, _rec_back),
    PLAY_ID + "/restore": ("restorePlay", lambda m, f: {"id": m["id"]}, lambda f: None, _rec_back),
    PLAY_ID + "/join": ("joinPlays", lambda m, f: {"id": m["id"]}, _join_body, "/review"),
    PLAY_ID + "/label": ("labelPlay", lambda m, f: {"id": m["id"]},
                         lambda f: {"record_id": f.get("record_id", ""), **({"side": f["side"].strip().upper()[:8]}
                                    if f.get("side", "").strip() else {})}, "/review"),
}
DONE = {
    "labelPlay": "Named. Its recording is filed under that side at the archive keeper's next run (within 5 minutes); "
                 "until then its card says so.",
    "joinPlays": "Joined into one play. The recordings are spliced into one at the archive keeper's next run (within "
                 "5 minutes); until then the cards say so.",
    "restorePlay": "Brought back and judged again. If it carries a record side, its recording is filed at the archive "
                   "keeper's next run (within 5 minutes); until then its card says so.",
    "rejectPlay": "Set aside: its prints no longer count.",
}
