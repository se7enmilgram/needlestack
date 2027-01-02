"""The catalog's Review page (decisions 57/88): every question and heard record, ranked, in one queue with the
archive's unfiled recordings; the records without a cover; the cover picker. The recordings' cards are the archive
part's (archive.console), the photos taken on a card the intake part's (intake.console): each shows only when its
component is configured. has = the configured parts (None = every one, as when rendering on its own)."""
from __future__ import annotations

import urllib.parse

from needlestack.console.pages import _act, _btn, _choice, _clock, _img, _mmss, _when, e

def _cand(it, c, csrf, act):
    """One ranked guess: cover, name, how sure, why, and the one click that says it was this."""
    own = it["id"] == "cand-" + c["record_id"]                 # a heard record's own row: "yes, it's mine"
    label = ("Mine – add it" if own else "It was this one" if it["kind"] == "candidate"
             else "This one" if c["owned"] else "This one (adds it)")
    side = c.get("side")
    pct = round(c["score"] * 100)
    cover = (f' · <a href="{e(_act("records", c["record_id"], "covers"))}">cover…</a>' if c["owned"] else "")
    return (f'<div class="cand">{_img(c.get("cover"), zoom=True)}<div class="grow"><b>{e(c["artist"])} – {e(c["title"])}</b>'
            + (f' <span class="muted">side {e(side)}</span>' if side else "")
            + f' <span class="score{"" if pct >= 50 else " lo"}">{pct}%</span>'
            + ("" if c["owned"] else ' <span class="muted">· not in your catalog yet</span>') + cover
            + ('<ul class="reasons">' + "".join(f"<li>{e(r)}</li>" for r in c["reasons"]) + "</ul>" if c["reasons"] else "")
            + "</div>" + _btn(act, label, csrf, "go", answer="record", record_id=c["record_id"], **({"side": side} if side else {}))
            + "</div>")


def _has(has, name):
    return has is None or name in has


def review_card(it, csrf, tz="UTC", ph=None, audio=None, inner=False, stale=None, has=None, lookups=True):
    """A review item: its guesses, lookup tools and answers. inner = the part inside a recording's card (the
    recording's own header and player are the card's); stale = you decided it over 30 minutes ago and it's still here.
    The camera and what a photo read are intake's (shown when it's configured); Look it up only with lookups on."""
    act = _act("review", it["id"], "answer")
    out = []
    if not inner:
        ref = (f'take {it["play_id"]}' if it.get("play_id") is not None
               else f'heard on take {it["heard_on"]}' if it.get("heard_on") is not None else "")
        meta = [x for x in (ref, _when(it.get("when"), tz), (_mmss(it["duration_s"]) + " played") if it.get("duration_s") else "",
                            ("heard: " + ", ".join(it["heard"])) if it["heard"] else "", "; ".join(it.get("evidence") or [])) if x]
        out.append(f'<div class="card"><b>{e(it["prompt"])}</b>' + (f'<div class="muted">{e(" · ".join(meta))}</div>' if meta else ""))
        out.append(_stale(stale, tz))
        if it.get("play_id") is not None and str(it["play_id"]) in (audio or ()):     # its recording, to name it by ear
            from needlestack.archive.console import player
            out.append(f'<div class="row">{player(it["play_id"])}</div>')
    else:
        out.append(f'<div><b>{e(it["prompt"])}</b>' + (f' <span class="muted">{e("; ".join(it.get("evidence") or []))}</span>'
                                                       if it.get("evidence") else "") + "</div>")
    if it["kind"] == "which_side" and it.get("sides") and it["candidates"]:
        rid = it["candidates"][0]["record_id"]
        out.append('<div class="row">' + "".join(_btn(act, f'Side {x["side"]} – {x["title"]}', csrf, "go", answer="record",
                                                       record_id=rid, side=x["side"]) for x in it["sides"])
                   + f'<span class="muted">{e(ANSWER_DOES["pick"])}</span></div>')
    else:
        if it["candidates"]:
            out.append(f'<div class="muted">{e(ANSWER_DOES["candidate" if it["kind"] == "candidate" else "pick"])}</div>')
        out += [_cand(it, c, csrf, act) for c in it["candidates"]]
        if not it["candidates"]:
            out.append('<p class="muted">No good guesses: name it below.</p>' if it["kind"] != "candidate" else "")
    if it["kind"] != "which_side":                             # look it up: by its songs, by a photo of it (decision 73)
        from . import lookup as L
        ink = _has(has, "intake")
        lk, recs, pend = it.get("lookup"), (ph or {}).get("records") or [] if ink else [], (ph or {}).get("pending", 0) if ink else 0
        if ink:
            from needlestack.intake.console import camera, photo_read
            out += [photo_read(r, csrf) for r in recs]
        if lk:
            mine = next((r for r in recs if r["id"] == lk.get("intake")), None)
            printed = bool(mine and mine["kind"] != "LP" and any(s.get("title") for s in mine["sides"]))
            out.append(L.options(lk, csrf, it["id"], printed_ok=printed))
        tools = ([L.look_button(it["id"], csrf)] if lookups and (it["heard"] or it["kind"] == "candidate") and not lk
                 else [])                                  # else: again, in its block
        out.append('<div class="row">' + "".join(tools) + (camera(it["id"], csrf) if ink else "")
                   + f'<span class="lkst muted"{" data-busy" if pend else ""}>{"Reading the photo…" if pend else ""}</span></div>')
    words = {"candidate": [("Not mine – remove it", "not_mine"), ("Skip", "skip_candidate")],
             "confirm_record": [("Wrong – undo it", "undo"), ("Skip", "skip")],
             "which_side": [("Skip", "skip")]}.get(it["kind"], [("Skip", "skip")])
    if it["kind"] in ("what_record", "confirm_record"):
        out.append(_guest(it, csrf, act, lookups))
    for label, a in words:
        out.append(_choice(_btn(act, label, csrf, answer=a.replace("_candidate", "")), ANSWER_DOES[a]))
    if it["kind"] != "which_side":
        guess = next((c["artist"] for c in it["candidates"] if c.get("artist")), "")
        q = urllib.parse.urlencode({"item": it["id"], **({"artist": guess} if guess else {})})
        out.append(f'<div class="row"><a href="/find?{e(q)}">' + ("It was a record that isn't in your catalog: search MusicBrainz / "
                   "Discogs, or paste a link…" if lookups else "It's in your records under another name: search them…")
                   + '</a></div>')
    if it["kind"] in ("what_record", "confirm_record") and not inner:
        out.append(f'<details><summary class="muted">It was something else</summary><form method="post" action="{e(act)}" class="row">'
                   f'<input type="hidden" name="csrf" value="{e(csrf)}"><input type="hidden" name="answer" value="record">'
                   '<input name="artist" placeholder="Artist" required><input name="title" placeholder="Album" required>'
                   '<input name="side" placeholder="Side" size="3"><button>That\'s the one</button></form></details>')
    return "".join(out) + ("" if inner else "</div>")


def _guest(it, csrf, act, lookups=True):
    """"A guest's record…": name the guest's record (a guess not in your catalog, a lookup's find, a search, or typed
    in) so the play is labelled with it and its recording is kept in the archive under that name, as a guest's record
    (never part of your collection); or just note it, leaving the recording unlabelled."""
    rows = [f'<div class="muted">{e(ANSWER_DOES["guest_record"])}</div>']
    if it["kind"] == "confirm_record":
        rows.append(_choice(_btn(act, "It's this one, a guest's", csrf, answer="guest"), ANSWER_DOES["guest_confirm"]))
    picks = [(c["artist"], c["title"], {"record_id": c["record_id"], **({"side": c["side"]} if c.get("side") else {})})
             for c in it["candidates"] if not c["owned"]]
    picks += [(o["artist"], o["title"], {"ref": o["ref"], **({"side": o["side"]} if o.get("side") else {})})
              for o in ((it.get("lookup") or {}).get("options") or []) if not o.get("record_id")]
    seen = set()
    for artist, title, fields in picks:
        if (artist, title) in seen:
            continue
        seen.add((artist, title))
        rows.append('<div class="row">' + _btn(act, f"A guest's: {artist} – {title}", csrf, "go", answer="guest", **fields)
                    + (f'<span class="muted">side {e(fields["side"])}</span>' if fields.get("side") else "") + "</div>")
    if lookups:
        q = urllib.parse.urlencode({"item": it["id"], "guest": "1"})
        rows.append(f'<div class="row"><a href="/find?{e(q)}">Search MusicBrainz / Discogs for the guest\'s record, '
                    'or paste a link…</a></div>')
    rows.append(f'<form method="post" action="{e(act)}" class="row"><input type="hidden" name="csrf" value="{e(csrf)}">'
                '<input type="hidden" name="answer" value="guest"><input name="artist" placeholder="Guest\'s artist" required>'
                '<input name="title" placeholder="Guest\'s album" required><input name="side" placeholder="Side" size="3">'
                "<button>Label it as the guest's record</button></form>")
    if it["kind"] != "confirm_record":
        rows.append(_choice(_btn(act, "Just note it: no record", csrf, answer="guest"), ANSWER_DOES["guest"]))
    return f'<details class="guest"><summary>A guest\'s record…</summary>{"".join(rows)}</details>'


# what answering a review question does, and when (decision 83: no button leaves you guessing)
ANSWER_DOES = {
    "pick": "Picking one labels the play now; its recording is filed under that side at the archive keeper's next run "
            "(within 5 minutes).",
    "candidate": "Picking it adds the record to your catalog now (picking another one of yours says it was that).",
    "skip": "Puts the question away now, unanswered. Its recording (if any) stays here.",
    "skip_candidate": "Not now: hides it for 30 minutes, then it's back.",
    "guest": "Notes it as a guest's record now, with no record named: never asked about again. Its recording (if any) "
             "stays unlabelled here to keep or delete, and won't reach Plex unless a record is given.",
    "guest_record": "Naming the guest's record labels the play now and adds the record as a guest's (kept out of your "
                    "collection: your page hides it, it can't be requested); its recording is filed under it at the "
                    "archive keeper's next run (within 5 minutes) and exported to Plex. One of your own records is "
                    "refused: pick it above instead.",
    "guest_confirm": "Keeps it in the catalog as a guest's record now, out of your collection; its plays stay "
                     "labelled with it. Naming a different record instead removes this one and labels the play with "
                     "the guest's.",
    "not_mine": "Removes this card now and notes the record as not yours: it isn't suggested again. Any recording "
                "stays where it is.",
    "undo": "Removes the record from your catalog now (it was added by mistake).",
}


def _stale(d, tz):
    """The banner on a card you decided over 30 minutes ago that is still here."""
    if not d:
        return ""
    return (f'<div class="msg err">You chose this at {e(_clock(d["at"], tz))}: “{e(d["what"])}” It hasn\'t happened yet. '
            'Choose again, or check the Components page (the fingerprint store or the archive may be down).</div>')


def review_live(items, csrf, tz="UTC", photos=None, audio=None, takes=None, albums=None, decided=None, has=None, lookups=True):
    """The part of Review that refreshes: the recordings queue, then the record questions. photos = {item id:
    {"records": intake records taken for it, "pending": photos not read yet}}; audio = takes the archive has a
    recording of; takes = the archive's unfiled recordings (None = the archive didn't answer); decided = what you
    chose lately (catalog.console.decided.Decided)."""
    return queue(items, takes, csrf, tz, albums, photos, audio, decided, has, lookups)


def review(items, csrf, tz="UTC", albums=None, photos=None, audio=None, takes=None, decided=None, has=None, lookups=True):
    """Everything waiting for a decision (decision 88): one card per recording, then the records heard that aren't in
    your catalog, then the records still missing a cover."""
    from . import lookup as L
    body = L.CSS + f'<div id="live">{review_live(items, csrf, tz, photos, audio, takes, albums, decided, has, lookups)}</div>'
    bare_ = bare(albums)
    if bare_:
        body += (f'<details class="card"><summary><b>Records without a cover</b> <span class="muted">({len(bare_)})</span></summary>'
                 f'<div class="row"><a href="/nocover/next">Work through them, one after another →</a></div><div>'
                 + "".join(f'<div><a href="{e(_act("records", a["id"], "covers"))}?from=nocover">{e(a["artist"])} – {e(a["title"])}</a></div>' for a in bare_)
                 + "</div></details>")
    return body + L.JS


def bare_key(a):
    return (a["artist"].lower(), a["title"].lower(), a["id"])


def bare(albums):
    """Records without a cover, in the order the Review page lists them."""
    return sorted((a for a in albums or [] if not a.get("cover")), key=bare_key)


def cover_picker(rec, options, csrf, left=None, from_library=False, artwork=True):
    """A record's cover choices, side by side: the current one marked, any other one click. left = working through
    the records without a cover (how many remain): picking (or skipping) moves on to the next one."""
    rid = rec["id"]
    more = {"from": "nocover"} if left is not None else {"from": "library"} if from_library else {}
    name = f'{rec["artist"]} – {rec["title"]}' if rec.get("artist") else rid
    others = [o for o in options if o["id"] != "current"]
    cards = []
    for o in options:
        cur = o["id"] == "current"
        cards.append(f'<div class="card{" cur" if cur else ""}"><a href="{e(o["url"] if o["url"].startswith("https://") else "/" + o["url"])}" '
                     f'target="_blank" rel="noopener noreferrer">{_img(o["thumb"], "")}</a><div class="muted">{e(o["label"])}</div>'
                     + ('<div class="muted">in use</div>' if cur else
                        _btn(_act("records", rid, "cover"), "Use this cover", csrf, "go", option=o["id"], **more)) + "</div>")
    none = ("" if others else '<p class="muted">No other covers found on the Cover Art Archive or Discogs for this record.</p>' if artwork
            else '<p class="muted">No other covers: outside artwork is off ([catalog] artwork), so only your own photos are offered.</p>')
    if left is not None:
        nxt = "/nocover/next?after=" + _act(rid)[1:]
        how = (f'<div class="row"><a href="/review">← Review</a><span class="muted">{left} without a cover · picking one moves on to the next</span>'
               f'<a href="{e(nxt)}">Skip – next record →</a></div>')
    elif from_library:
        how = (f'<div class="row"><a href="/library/record?id={_act(rid)[1:]}">← Back to the record</a>'
               '<span class="muted">picking one takes you back to it</span></div>')
    else:
        how = '<div class="row"><a href="/review">← Review</a><span class="muted">picking one takes you back to Review</span></div>'
    return f'{how}<h3>{e(name)}</h3>{none}<div class="cgrid">{"".join(cards)}</div>'


def rec_key(play):
    return f"rec:{play}"


def item_key(item_id):
    return f"item:{item_id}"


def queue_keys(items, takes):
    """Every decided-key Review shows now (for Decided.settle)."""
    keys = {item_key(it["id"]) for it in items}
    keys |= {rec_key(it["play_id"]) for it in items if it.get("play_id") is not None}
    keys |= {rec_key(t["take"]) for t in takes or []}
    return keys


def queue_count(items, takes, decided=None):
    """How many cards Review shows (the nav badge): recordings and record questions not hidden."""
    recs, _, qs = _sorted(items, takes, decided)
    return len(recs) + len(qs)


def _sorted(items, takes, decided):
    """-> (recordings [(key, take or None, review item or None, stale)], hidden [(when, text)], questions
    [(item, stale)]). A recording is a take the archive holds and/or a review item about its play."""
    takes = takes or []
    by_play = {str(it["play_id"]): it for it in items if it.get("play_id") is not None}
    recs, hidden, qs = [], [], []
    seen = set()
    for t in takes:
        ri = by_play.get(str(t["take"]))
        keys = [rec_key(t["take"])] + ([item_key(ri["id"])] if ri else [])
        seen.add(str(t["take"]))
        h = decided.hidden(*keys) if decided else None
        if h:
            hidden.append((h["at"], t, ri, h["what"], keys))
        elif t.get("coming") or t.get("saving"):
            hidden.append((None, t, ri, None, keys))
        else:
            recs.append((t["recorded"], t, ri, decided.stale(*keys) if decided else None))
    for it in items:
        if it.get("play_id") is not None and str(it["play_id"]) in seen:
            continue
        keys = [item_key(it["id"])] + ([rec_key(it["play_id"])] if it.get("play_id") is not None else [])
        h = decided.hidden(*keys) if decided else None
        if h:
            hidden.append((h["at"], None, it, h["what"], keys))
            continue
        st = decided.stale(*keys) if decided else None
        if it.get("play_id") is not None:
            recs.append((it.get("when") or "", None, it, st))
        else:
            qs.append((it, st))
    recs.sort(key=lambda x: x[0] or "", reverse=True)
    return recs, hidden, qs


def queue(items, takes, csrf, tz="UTC", albums=None, photos=None, audio=None, decided=None, has=None, lookups=True):
    """Review (decision 88): one card per recording - the archive's unfiled take and the question about its play
    together - then the records heard that aren't in your catalog. A card you acted on is hidden while the change
    works through (at most 30 minutes; "Recently decided" lists them), then shown again, marked, if it's still here.
    Without the archive configured there are no recordings' cards: only the questions (a play's question stands alone)."""
    arch = _has(has, "archive")
    if arch:
        from needlestack.archive import console as A
    else:
        takes = []
    names = {a["id"]: f'{a["artist"]} – {a["title"]}' for a in albums or []}
    photos = photos or {}
    recs, hidden, qs = _sorted(items, takes, decided)
    out = []
    if takes is None:
        out.append(A.DIDNT_ANSWER)
    if not recs and not qs:
        out.append('<p class="muted">Nothing to decide: every recording is filed and every heard record decided.</p>')
    else:
        out.append(f'<p class="muted">{len(recs)} recording(s) to sort, {len(qs)} record question(s). Each button says what '
                   'it does and when; a card you act on is hidden until that has happened (at most 30 minutes).</p>')
    if hidden:
        rows = []
        for at, t, ri, what, keys in sorted(hidden, key=lambda x: x[0] or 0, reverse=True):
            label = (f'{_when(t["recorded"], tz)} · {_mmss(t.get("music_s") or t["seconds"])}' if t
                     else ri["prompt"])
            if what is None:
                what = (A.coming(t["coming"], names, {x["take"]: x for x in takes or []}, tz) if t.get("coming")
                        else "Decided: being copied to Sessions; it leaves here when done.")
                when = ""
            else:
                when = _clock(at, tz) + " · "
            again = "" if at is None else _btn("/decided/forget", "Show it again", csrf, key=",".join(keys))
            rows.append(f'<div class="row"><span class="grow">{e(when)}{e(label)} — {e(what)}</span>{again}</div>'
                        + ("" if at is None else '<div class="muted">Show it again: puts its card back now, as if you hadn\'t '
                           'chosen (what you chose still happens).</div>'))
        out.append(f'<details class="card"><summary><b>Recently decided</b> <span class="muted">({len(hidden)}: hidden while '
                   'it happens, at most 30 minutes)</span></summary>' + "".join(rows) + "</details>")
    live = [t for _, t, _, _ in recs if t]
    asked = {str(ri["play_id"]) for _, t, ri, _ in recs if t and ri and ri.get("play_id") is not None}
    if arch:
        out += A.bulk(live, csrf, albums, names, asked, tz)
    card = lambda ri, **k: review_card(ri, csrf, tz, photos.get(ri["id"]), audio, has=has, lookups=lookups, **k)   # noqa: E731
    out += [A.rec_card(t, ri, _stale(st, tz), csrf, tz, albums, names, live, card) if t else card(ri, stale=st)
            for _, t, ri, st in recs]
    if qs:
        out.append('<h3>Records heard that aren\'t in your catalog</h3>')
        out += [card(it, stale=st) for it, st in qs]
    if albums:                                                                     # one list for every "Name it"
        label = lambda a: f'{a["artist"]} – {a["title"]}' + (f' ({a["kind"]})' if a.get("kind") and a["kind"] != "LP" else "")
        mine = sorted((a for a in albums if not a.get("visitor")), key=lambda a: (a["artist"].lower(), a["title"].lower()))
        n = {}
        for a in mine:
            n[label(a)] = n.get(label(a), 0) + 1
        name = lambda a: label(a) + (f' · {a["id"].split(":")[0]} {a["id"].split(":", 1)[-1][:12]}' if n[label(a)] > 1 else "")
        out.append('<datalist id="ns-albums">' + "".join(
            f'<option value="{e(name(a))}" data-id="{e(a["id"])}"></option>' for a in mine) + "</datalist>")
    return "".join(out)
