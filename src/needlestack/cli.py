"""needlestack - the command line. A thin client of the components' HTTP APIs: it holds no state.

    needlestack add https://musicbrainz.org/release-group/...     add a record by link or id
    needlestack add "Mountain" "Twin Peaks"                         ... or by artist and title
    needlestack add "Mountain" "Climbing!" --side A "Mississippi Queen 2:32" "Never in My Life" --side B ...
                                                                    ... or typed by hand (never looked up)
    needlestack add --from record.toml                              ... or typed in a file (TOML or JSON, below)
    needlestack import discogs USERNAME | musicbrainz COLLECTION    import a public collection
    needlestack list [--shelf S] | show ID | edit ID ... | remove ID
    needlestack review [ITEM [N|LINK|ID|"ARTIST" "TITLE"|guest|skip|not-mine|undo] [--side B] [--guest]]   plays to name, records heard
                                                                    ... --guest: the record named is a guest's (labelled, not yours)
    needlestack cover ID [OPTION]                                   list a record's cover choices, or pick one
    needlestack intake [list] | upload PHOTO... | edit ID [--artist A] [--title T] [--kind K] [--label L] [--catno C]
                       [--shelf S] [--side ITEM=LETTER:SONG] [--tracks LETTER TRACK...] | file ID [--printed] | merge ID OTHER | split ITEM | rotate ITEM [DEG]
                       | read ITEM | retry PHOTO | dismiss ID                (photos of records -> filed; docs/intake.md)
    needlestack now
    needlestack --version
    needlestack session start [TITLE] | stop | status | list | show ID | download ID [--cue] [-o FILE] | delete ID | share ID | unshare ID

Config: --config or NEEDLESTACK_CONFIG (for [urls]); admin token: NEEDLESTACK_ADMIN_TOKEN. NEEDLESTACK_ENV_FILE names
a secrets.env to read it (and the rest) from (setup.sh's ~/.local/bin/needlestack does); a variable already set wins.
Exit codes: 0 done, 1 refused / not found, 2 usage error, 3 service unreachable."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

import needlestack.contracts as vc
from needlestack import __version__



class Unreachable(Exception):
    pass


def call(base, method, path, body=None, token=None, timeout=900):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Accept": "application/json", **({"Content-Type": "application/json"} if data else {}),
         **({"Authorization": f"Bearer {token}"} if token else {})}
    req = urllib.request.Request(base.rstrip("/") + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"error": raw.decode(errors="replace")[:200] or e.reason}
    except (urllib.error.URLError, OSError) as e:
        raise Unreachable(f"{base}: {getattr(e, 'reason', e)}") from None


def fail(out, code, body):
    out.write(f"error: {body.get('error', code)}\n")
    for d in body.get("details", []):
        out.write(f"  {d}\n")
    return 1


def fmt_record(a):
    lines = [f"{a['artist']} - {a['title']} ({a.get('year') or '?'})  [{a['id']}]",
             f"  {a['kind']} {a['rpm']} rpm" + (f", shelf {a['shelf']}" if a.get("shelf") else "") +
             (f" #{a['shelf_pos']:g}" if a.get("shelf_pos") is not None else "") + (", a guest's record" if a.get("visitor") else "") +
             (f", pressing {a['release']}" if a.get("release") else "") + f", played {a.get('plays', 0)}x"]
    lines += [f"  {t['n']:>5}  {t['title']}" + (f"  ({int(t['len']) // 60}:{int(t['len']) % 60:02d})" if t.get("len") else "")
              + ("  *" if t.get("heard") else "") for t in a["tracks"]]
    return "\n".join(lines)


def sides_of(args):
    """--side LETTER TRACK... (repeated) -> manual sides (api#/$defs/manual_side)."""
    out = []
    for letter, *tracks in args:
        if not tracks:
            raise ValueError(f"--side {letter}: give its tracks after the letter")
        out.append({"side": letter.upper(), "text": "\n".join(tracks)})
    return out


def manual_body(a):
    """needlestack add by hand (--side) or from a file (--from) -> addRecord's manual body (api#/$defs/manual_record).
    A file's sides may be a table (A = "one track per line") or the API's list."""
    if a.from_file:
        if a.what or a.side:
            raise ValueError("--from FILE says it all: no ARTIST TITLE or --side with it")
        text = sys.stdin.read() if a.from_file == "-" else open(a.from_file, encoding="utf-8").read()
        if a.from_file.endswith(".toml"):
            import tomllib
            body = tomllib.loads(text)
        else:
            body = json.loads(text)
        if isinstance(body.get("sides"), dict):
            body["sides"] = [{"side": k.upper(), **({"text": v} if isinstance(v, str) else {"tracks": v})}
                             for k, v in body["sides"].items()]
    else:
        if len(a.what) != 2:
            raise ValueError('by hand it is ARTIST TITLE, then each side: needlestack add "ARTIST" "TITLE" --side A "Song 3:45" ...')
        body = {"artist": a.what[0], "title": a.what[1], "sides": sides_of(a.side)}
    for k in ("kind", "year"):
        if getattr(a, k) is not None:
            body[k] = getattr(a, k)
    if body.get("year") is not None:
        body["year"] = str(body["year"])             # the catalog's years are four digits, as text
    return body


def parser():
    ap = argparse.ArgumentParser(prog="needlestack", description="Needlestack command line")
    ap.add_argument("--version", action="version", version=f"needlestack {__version__}")
    ap.add_argument("--config", default=os.environ.get("NEEDLESTACK_CONFIG"))
    ap.add_argument("--catalog", help="catalog URL (default: [urls] catalog)")
    ap.add_argument("--web-api", dest="web_api", help="web-api URL (default: [urls] web_api)")
    ap.add_argument("--json", action="store_true", help="print the raw JSON")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("add", help="add a record: a link or id, ARTIST TITLE, or typed by hand (--side / --from)",
                       epilog='by hand: --side LETTER TRACK... once per side; a track is its title, optionally with its '
                              'length at the end ("Mississippi Queen 2:32"). --from FILE: a TOML or JSON file with artist, '
                              'title, kind, year and [sides] A = """one track per line""" (or the API\'s sides list).')
    p.add_argument("what", nargs="*")
    p.add_argument("--side", nargs="+", action="append", metavar=("LETTER", "TRACK"), help="a side typed by hand")
    p.add_argument("--kind", choices=['LP', '7"', '10"', '12"'], help="by hand: the format (default LP)")
    p.add_argument("--year", type=int, help="by hand: the year")
    p.add_argument("--from", dest="from_file", metavar="FILE", help="a record typed in a TOML or JSON file ('-' = JSON on stdin)")
    p = sub.add_parser("import", help="import a public collection")
    p.add_argument("source", choices=["discogs", "musicbrainz"])
    p.add_argument("who", help="Discogs username, or MusicBrainz collection id / URL")
    p = sub.add_parser("list", help="the catalog")
    p.add_argument("--shelf")
    sub.add_parser("show", help="one record").add_argument("id")
    p = sub.add_parser("edit", help="change what you know about a record")
    p.add_argument("id")
    p.add_argument("--shelf")
    p.add_argument("--pos", type=float, dest="shelf_pos")
    p.add_argument("--kind")
    p.add_argument("--rpm", type=int, choices=[33, 45, 78])
    p.add_argument("--release", help="the pressing you own: a MusicBrainz release / Discogs release (link or mb:/discogs: id)")
    p.add_argument("--artist")
    p.add_argument("--title")
    p.add_argument("--year", type=int)
    p.add_argument("--side", nargs="+", action="append", metavar=("LETTER", "TRACK"),
                   help="replace a side's tracks: --side B \"For Yasgur's Farm 3:23\" \"Sittin' on a Rainbow\"")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--visitor", action="store_true", default=None, help="a guest's record")
    g.add_argument("--ours", action="store_false", dest="visitor", help="not a guest's record")
    p = sub.add_parser("remove", help="remove a record")
    p.add_argument("id")
    sub.add_parser("undo", help="reverse an automatic commit").add_argument("id")
    p = sub.add_parser("review", help="what needs deciding (plays to name, records heard): ranked guesses, then answer one")
    p.add_argument("item", nargs="?")
    p.add_argument("what", nargs="*", help='N (the Nth guess), a link, a record id, "ARTIST" "TITLE", guest, skip, not-mine or undo')
    p.add_argument("--side", help="which side it was")
    p.add_argument("--guest", action="store_true", help="the record named is a guest's: label the play with it, kept out of your collection")
    p = sub.add_parser("lookup", help="look a review item's record up by the songs heard (MusicBrainz / Discogs); answer with: review ITEM LINK")
    p.add_argument("item")
    p = sub.add_parser("find", help="search MusicBrainz / Discogs (and your catalog) by name; answer with: review ITEM LINK-OR-REF")
    p.add_argument("artist")
    p.add_argument("title", nargs="?", default="")
    p = sub.add_parser("lengths", help="a record's track-length choices (your plays, each pressing), or use one")
    p.add_argument("id")
    p.add_argument("option", nargs="?")
    p.add_argument("--replace", action="store_true", help="set every track the option has (default: only tracks with no length)")
    p = sub.add_parser("cover", help="a record's cover choices (Cover Art Archive, Discogs), or pick one")
    p.add_argument("id")
    p.add_argument("option", nargs="?")
    p = sub.add_parser("intake", help="photos of records you own: send, check what was read, file (then: needlestack review)")
    p.add_argument("action", nargs="?", default="list",
                   choices=["list", "upload", "edit", "file", "merge", "split", "rotate", "read", "retry", "dismiss"])
    p.add_argument("args", nargs="*")
    for k in ("artist", "title", "kind", "label", "catno", "shelf"):
        p.add_argument(f"--{k}")
    p.add_argument("--side", action="append", default=[], help="ITEM=LETTER:SONG (either part may be left out)")
    p.add_argument("--tracks", nargs="+", action="append", metavar=("LETTER", "TRACK"),
                   help="a side's tracks, typed (an LP: its sleeve's list): --tracks A \"Call Me the Breeze 2:39\" ...")
    p.add_argument("--printed", action="store_true", help="file: make it as printed and typed, don't take a lookup's match")
    sub.add_parser("now", help="what's playing")
    sub.add_parser("setup", help="set up this machine's components (needlestack setup --help)", add_help=False)
    p = sub.add_parser("session", help="private listening sessions: an MP3 with track chapters, start to stop")
    p.add_argument("action", choices=["start", "stop", "status", "list", "show", "download", "delete", "share", "unshare"])
    p.add_argument("arg", nargs="?", help="start: a title; show / download / delete: a session id")
    p.add_argument("--cue", action="store_true", help="download: the cue sheet instead of the MP3")
    p.add_argument("-o", "--out", help="download: where to write it (default: the session's title in this directory)")
    p = sub.add_parser("takes", help="a record's archived recordings, side by side: the master, fills, spares")
    p.add_argument("record")
    p = sub.add_parser("take", help="choose a side's master (pin), let the keeper choose again (unpin), delete a spare or an "
                       "unfiled take now, keep an unfiled take as a listening session, file it under its side anyway, or "
                       "unfile a filed take that isn't that record")
    p.add_argument("action", choices=["pin", "unpin", "delete", "session", "file", "unfile"])
    p.add_argument("take")
    p.add_argument("--title", help="session: the session's title")
    p.add_argument("--then", choices=["review", "session", "delete"], default="review",
                   help="unfile (a filed take isn't that record): then leave it for Review, keep it as a session, or delete it")
    p = sub.add_parser("unfiled", help="recordings the archive hasn't filed under a record side, and why (decision 81)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--accept", action="store_true", help="accept every one labelled with a record and side: bring "
                   "a set-aside play back (as Review's Accept all; too-long ones are decided one at a time)")
    g.add_argument("--flush", action="store_true", help="delete every one nothing identified (no song heard, no record "
                   "named, not next to other recordings)")
    g.add_argument("--incomplete", action="store_true", help="delete every split side that didn't come out whole "
                   "(decision 83)")
    p = sub.add_parser("plays", help="plays the fingerprint store keeps (--record: one record's, set-aside ones too)")
    p.add_argument("--record")
    p.add_argument("--status", choices=["building", "labelled", "provisional", "pending", "rejected"])
    p = sub.add_parser("restore", help="bring a set-aside play back (while its prints are kept): judged again")
    p.add_argument("play", type=int)
    p = sub.add_parser("label", help="name a play's record by hand (an unfiled recording identified by ear): its prints count "
                       "for that record, and the archive files its take")
    p.add_argument("play", type=int)
    p.add_argument("--record", required=True, help="catalog record id")
    p.add_argument("--side", help="the side it was (A, B, ...)")
    p = sub.add_parser("join", help="make later plays part of an earlier one: one side the identifier took for several "
                       "plays (decision 82); the archive splices their recordings")
    p.add_argument("play", type=int)
    p.add_argument("later", type=int, nargs="+", help="the plays that followed it, in order")
    p.add_argument("--record", help="file the joined play under this catalog record (else the one it had)")
    p.add_argument("--side", help="the side it was (A, B, ...)")
    p = sub.add_parser("discard", help="set a play aside (a skip, a dirty record): its prints stop counting; restore undoes it")
    p.add_argument("play", type=int, nargs="+")
    p.add_argument("--why")
    p = sub.add_parser("status", help="components: heartbeat and active state (NAME: details and actions; NAME ACTION: run one, e.g. restart)")
    p.add_argument("name", nargs="?")
    p.add_argument("action", nargs="?")
    p = sub.add_parser("party", help="requests: hold them open / closed / automatic (MODE), and prep mode (--prep: plays "
                       "don't fill requests; on deck still does)")
    p.add_argument("mode", nargs="?", choices=["open", "closed", "auto"])
    p.add_argument("--prep", choices=["on", "off"])
    p = sub.add_parser("request", help="add a catalog record to the request queue as the host (party mode only)")
    p.add_argument("record", help="catalog record id")
    p = sub.add_parser("fill", help="fill a request: you're putting it on (turntable), or play your archived recording (archive)")
    p.add_argument("id", help="request id")
    p.add_argument("how", choices=["turntable", "archive"])
    p = sub.add_parser("drop", help="drop (decline) a request")
    p.add_argument("id", help="request id")
    p = sub.add_parser("announce", help="\"I'm putting this on\": labels the current or next play")
    p.add_argument("record", nargs="?", help="catalog record id, or a MusicBrainz / Discogs link (added first)")
    p.add_argument("--artist", help="with --title: by name (added to the catalog if new)")
    p.add_argument("--title")
    p.add_argument("--side", type=str.upper)
    return ap


def release_ref(s):
    """--release accepts a link too: https://musicbrainz.org/release/<id> -> mb:<id>."""
    from needlestack.catalog.sources import parse_ref
    kind, rid = parse_ref(s)
    if kind == "mb-release":
        return f"mb:{rid}"
    if kind == "discogs-release":
        return f"discogs:{rid}"
    raise ValueError("--release needs a MusicBrainz release or a Discogs release")


def main(argv=None, out=None):
    out = out or sys.stdout
    args = sys.argv[1:] if argv is None else list(argv)
    if args[:1] == ["--version"]:                   # to `out`, like everything else here (argparse's goes to stdout)
        out.write(f"needlestack {__version__}\n")
        return 0
    from needlestack import envfile                # setup.sh's wrapper names secrets.env: read here, never by a shell
    envfile.load_into(os.environ, os.environ.get("NEEDLESTACK_ENV_FILE"))
    if args[:1] == ["setup"]:                       # the wizard parses its own arguments (decision 101)
        from needlestack.setup.wizard import main as setup
        return setup(args[1:], out=out)
    a = parser().parse_args(argv)
    cfg = vc.load_config(a.config)
    cat = a.catalog or cfg["urls"]["catalog"]
    if a.cmd == "intake":
        try:
            return intake(a, cfg["urls"]["intake"], os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None, out,
                          (lambda body: out.write(json.dumps(body, indent=1, ensure_ascii=False) + "\n")) if a.json else None)
        except Unreachable as e:
            out.write(f"error: can't reach {e}\n")
            return 3
        except (ValueError, OSError) as e:
            out.write(f"error: {e}\n")
            return 2
    if a.cmd == "status":
        try:
            return status(a, cfg, os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None, out,
                          (lambda body: out.write(json.dumps(body, indent=1, ensure_ascii=False) + "\n")) if a.json else None)
        except Unreachable as e:
            out.write(f"error: can't reach {e}\n")
            return 3
        except ValueError as e:
            out.write(f"error: {e}\n")
            return 2
    if a.cmd in ("takes", "take", "plays", "restore", "discard", "unfiled", "label", "join"):
        base = cfg["urls"]["archive" if a.cmd in ("takes", "take", "unfiled") else "prints"]
        a.prints_base, a.catalog_base = cfg["urls"]["prints"], cfg["urls"]["catalog"]
        try:
            return recordings(a, base, os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None, out,
                              (lambda body: out.write(json.dumps(body, indent=1, ensure_ascii=False) + "\n")) if a.json else None)
        except Unreachable as e:
            out.write(f"error: can't reach {e}\n")
            return 3
    if a.cmd == "session":
        try:
            return session(a, cfg["urls"]["sessions"], os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None, out,
                           (lambda body: out.write(json.dumps(body, indent=1, ensure_ascii=False) + "\n")) if a.json else None)
        except Unreachable as e:
            out.write(f"error: can't reach {e}\n")
            return 3
        except ValueError as e:
            out.write(f"error: {e}\n")
            return 2
    web = a.web_api or cfg["urls"]["web_api"]
    tok = os.environ.get("NEEDLESTACK_ADMIN_TOKEN") or None
    show = (lambda body: out.write(json.dumps(body, indent=1, ensure_ascii=False) + "\n")) if a.json else None
    try:
        if a.cmd == "announce":
            return announce(a, cfg["urls"]["identifier"], tok, out, show)
        return run(a, cat, web, tok, out, show)
    except Unreachable as e:
        out.write(f"error: can't reach {e}\n")
        return 3
    except ValueError as e:
        out.write(f"error: {e}\n")
        return 2


def _hms(s):
    s = int(s or 0)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def fmt_session(x, chapters=False):
    line = f"{x['id']}  {x['status']:<9}  {_hms(x['audio_s']):>8}  {x['title']}"
    if x["status"] == "recording":
        line += "  (tap connected)" if x["connected"] else "  (waiting for the capture tap)"
    if x.get("dropouts"):
        line += f"  {x['dropouts']} dropout(s)"
    if x.get("error"):
        line += f"\n  error: {x['error']}"
    if chapters:
        for c in x.get("chapters") or []:
            name = f"{c['artist']} – {c['title']}" if c.get("artist") else c["title"]
            line += f"\n  {_hms(c['start_s']):>8}  {name}" + ("  ~" if c.get("how") == "estimated" else "")
    return line


def download(base, path, token, dest, out):
    """Stream an admin download to a file (the CLI's only non-JSON call)."""
    import re
    import shutil
    import urllib.parse
    req = urllib.request.Request(base.rstrip("/") + path, headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        r = urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as e:
        try:
            return fail(out, e.code, json.loads(e.read()))
        except ValueError:
            return fail(out, e.code, {"error": f"HTTP {e.code}"})
    except (urllib.error.URLError, OSError) as e:
        raise Unreachable(f"{base}: {getattr(e, 'reason', e)}") from None
    with r:
        if not dest:
            m = re.search(r"filename\*=UTF-8''([^;]+)", r.headers.get("Content-Disposition") or "")
            dest = urllib.parse.unquote(m.group(1)) if m else path.rsplit("/", 2)[-2]
            dest = dest.replace("/", "_")
        with open(dest + ".part", "wb") as f:
            shutil.copyfileobj(r, f, 1 << 20)
    os.replace(dest + ".part", dest)
    out.write(f"wrote {dest} ({os.path.getsize(dest) / 1e6:.1f} MB)\n")
    return 0


def status(a, cfg, tok, out, show, probe_all=None):
    """Every component's heartbeat + active state; one with its details; or run one of its actions. Exit 1 if any is
    down or red."""
    from needlestack import component
    ts = component.configured(cfg)
    if not ts:
        raise ValueError("no components configured: list them in [console] components (or their [urls])")
    if a.name and a.name not in ts:
        raise ValueError(f"no component {a.name!r} (known: {', '.join(sorted(ts))}; see [console] components)")
    if a.action:
        code, b = component.run(ts[a.name], a.action, component.action_token(a.name, tok))
        if code not in (200, 202):
            return fail(out, code, b)
        out.write(json.dumps(b) + "\n" if show else f"{a.name}: {b['message']}\n")
        return 0
    probes = (probe_all or component.probe_all)({a.name: ts[a.name]} if a.name else ts)
    if show:
        show(probes)
        return 0
    worst = 0
    for n in sorted(probes):
        p = probes[n]
        if not p["heartbeat"]:
            out.write(f"{n:<10} DOWN    {p['error']}\n")
            worst = 1
            continue
        st = p["status"]
        act = st["active"]
        out.write(f"{n:<10} {act['state']:<7} {act['reason']}\n")
        worst = max(worst, act["state"] == "red")
        if a.name:
            for d in st["details"]:
                out.write(f"  {d['label']}: {d['value']}\n")
            out.write(f"  version {st['version']}, up {st['uptime_s']} s; actions: {', '.join(x['id'] for x in st['actions'])}\n")
    return int(worst)


def recordings(a, base, tok, out, show):
    """takes / take / plays / restore (decision 74): the archive's takes of a record, and the fingerprint store's plays."""
    import urllib.parse
    if a.cmd == "takes":
        code, b = call(base, "GET", "/takes?" + urllib.parse.urlencode({"record_id": a.record}))
        if code != 200:
            return fail(out, code, b)
        if show:
            show(b)
            return 0
        for s in b["sides"]:
            out.write(f"side {s.get('side') or '?'}\n")
            for t in s["takes"]:
                music = t.get("music_s", t["seconds"])
                out.write(f"  {t['take']:>12}  {(t['kept'] or 'unranked'):<7}{' (pinned)' if t['pinned'] else ''}  {t['recorded'][:16]}  "
                          f"{_hms(music)} music" + (f", {t['clipped']} clipped" if t.get("clipped") else "")
                          + (f", pruned after {t['prune_after'][:10]}" if t.get("prune_after") else "") + "\n")
        if b["waiting"]:
            out.write(f"{b['waiting']} take(s) waiting to be filed under a side\n")
        if not b["sides"]:
            out.write("no recordings of this record\n")
        return 0
    if a.cmd == "unfiled":
        code, b = call(base, "GET", "/incoming")
        if code != 200:
            return fail(out, code, b)
        if a.accept or a.flush or a.incomplete:
            from needlestack.identifier import joins
            prints = getattr(a, "prints_base", None) or base
            if a.accept:
                try:
                    cc, cat = call(getattr(a, "catalog_base", None) or base, "GET", "/catalog.json")
                except Unreachable:
                    cc, cat = 0, None
                albums = cat["albums"] if cc == 200 and isinstance(cat, dict) and "albums" in cat else None
                try:
                    picked = joins.accept_all(b["takes"], albums)
                except joins.CatalogUnknown as e:
                    out.write(f"{e}\n")
                    return 1
                todo = [(prints, "POST", f"/plays/{t['take']}/restore", {}) for t in picked]
            else:
                if a.incomplete:
                    picked = joins.incomplete(b["takes"])
                else:                                     # never a play Review asks about (decision 98)
                    try:
                        rc, rv = call(getattr(a, "catalog_base", None) or base, "GET", "/review")
                    except Unreachable:
                        rc, rv = 0, None
                    if rc != 200:
                        out.write("the catalog didn't answer: can't tell which plays Review asks about, nothing deleted\n")
                        return 1
                    items = rv.get("items", []) if isinstance(rv, dict) else rv
                    picked = joins.flushable(b["takes"], {i["play_id"] for i in items if i.get("play_id") is not None})
                todo = [(base, "DELETE", f"/takes/{t['take']}", None) for t in picked]
            ok = bad = 0
            for where, method, path, body in todo:
                code, r = call(where, method, path, body, tok)
                if code in (200, 202):
                    ok += 1
                else:
                    out.write(f"{path}: ")
                    fail(out, code, r)
                    bad += 1
            out.write(f"{'accepted' if a.accept else 'deleted'} {ok} of {len(todo)}" + (f" ({bad} failed)" if bad else "") + "\n")
            return 1 if bad else 0
        if show:
            show(b)
            return 0
        for t in b["takes"]:
            out.write(f"  {t['take']:>12}  {t['why']:<12}  {t['recorded'][:16]}  {_hms(t.get('music_s', t['seconds']))}"
                      + (f"  {t['record_id']} side {t['side']}" if t.get("record_id") else "")
                      + ("  (only copy)" if t["only_copy"] else "")
                      + (f"  decided: {t['coming']['what']}" if t.get("coming") else "") + (f"  heard: {', '.join(t['songs'][:4])}" if t["songs"] else "") + "\n")
        if not b["takes"]:
            out.write("nothing unfiled\n")
        return 0
    if a.cmd == "take":
        method, path = {"pin": ("POST", f"/takes/{a.take}/pin"), "unpin": ("DELETE", f"/takes/{a.take}/pin"),
                        "delete": ("DELETE", f"/takes/{a.take}"), "session": ("POST", f"/takes/{a.take}/session"),
                        "file": ("POST", f"/takes/{a.take}/file"), "unfile": ("POST", f"/takes/{a.take}/unfile")}[a.action]
        body = (({"title": a.title} if a.title else {}) if a.action == "session"
                else {"then": a.then, **({"title": a.title} if a.title else {})} if a.action == "unfile" else None)
        code, b = call(base, method, path, body, tok)
        if code not in (200, 202):
            return fail(out, code, b)
        out.write(json.dumps(b) + "\n" if show else {
            "pin": lambda: f"take {a.take} is side {b['side']}'s master from the keeper's next run\n",
            "unpin": lambda: f"the keeper chooses side {b['side']}'s master again\n",
            "delete": lambda: f"deleted take {a.take} ({(b.get('bytes') or 0) / 1e6:.0f} MB)\n",
            "session": lambda: f"saving take {a.take} as session {b['session']} (it leaves the archive once copied)\n",
            "file": lambda: f"take {a.take} goes under side {b['side']} on the keeper's next run\n",
            "unfile": lambda: f"take {a.take} isn't {b['record_id']} side {b['side']}: its play is set aside, "
                              + {"review": "the recording is back in Review", "session": f"saving it as session {b.get('session')}",
                                 "delete": "the recording is deleted"}[b.get("then", "review")] + "\n"}[a.action]())
        return 0
    if a.cmd == "plays":
        q = {k: v for k, v in (("record_id", a.record), ("status", a.status)) if v}
        code, b = call(base, "GET", "/plays" + ("?" + urllib.parse.urlencode(q) if q else ""))
        if code != 200:
            return fail(out, code, b)
        if show:
            show(b)
            return 0
        for p in b["plays"]:
            out.write(f"{p['play_id']:>6}  {p['started'][:16]}  {_hms(p['duration_s'])}  {p['status']:<11} {p.get('quality') or '':<8}"
                      + (f"  {p['record_id']} {p.get('side') or ''}" if p.get("record_id") else "")
                      + (f"  {p['prints']} prints" if p.get("prints") is not None else "")
                      + (f"\n        {p['note']}" if p.get("note") else "")
                      + (f"\n        restorable until {p['retained_until'][:10]}" if p.get("retained_until") else "") + "\n")
        out.write(f"{len(b['plays'])} play(s)\n")
        return 0
    if a.cmd == "label":
        code, b = call(base, "POST", f"/plays/{a.play}/label", {"record_id": a.record, **({"side": a.side} if a.side else {})}, tok)
        if code != 200:
            return fail(out, code, b)
        out.write(json.dumps(b) + "\n" if show else f"play {a.play} is {b['record_id']} side {b['side']}\n")
        return 0
    if a.cmd == "join":
        body = {"plays": a.later, **({"record_id": a.record} if a.record else {}), **({"side": a.side} if a.side else {})}
        code, b = call(base, "POST", f"/plays/{a.play}/join", body, tok)
        if code != 200:
            return fail(out, code, b)
        out.write(json.dumps(b) + "\n" if show else
                  f"play {a.play} now holds {', '.join(map(str, b['joined']))} ({b['duration_s'] / 60:.1f} min, {b['status']}"
                  + (f": {b['record_id']} side {b.get('side')}" if b.get("record_id") else "") + ")\n")
        return 0
    if a.cmd == "discard":
        bad = 0
        for pid in a.play:
            code, b = call(base, "POST", f"/plays/{pid}/reject", {"reason": a.why} if a.why else {}, tok)
            if code != 200:
                out.write(f"play {pid}: ")
                bad += fail(out, code, b)
            elif not show:
                out.write(f"play {pid} set aside\n")
        return 1 if bad else 0
    code, b = call(base, "POST", f"/plays/{a.play}/restore", None, tok)
    if code != 200:
        return fail(out, code, b)
    out.write(json.dumps(b) + "\n" if show else f"play {a.play} is back: judged again (needlestack plays --record ...)\n")
    return 0


def session(a, base, tok, out, show):
    act = a.action
    if act in ("show", "download", "delete", "share", "unshare") and not a.arg:
        raise ValueError(f"needlestack session {act} needs a session id (see: needlestack session list)")
    if act == "start":
        code, b = call(base, "POST", "/sessions", {"title": a.arg} if a.arg else {}, tok)
        if code != 201:
            return fail(out, code, b)
        out.write(json.dumps(b) + "\n" if show else f"recording {b['id']}: {b['title']}\n  stop with: needlestack session stop\n")
        return 0
    if act == "stop":
        code, b = call(base, "POST", "/sessions/current/stop", None, tok)
        if code != 200:
            return fail(out, code, b)
        out.write(json.dumps(b) + "\n" if show else
                  f"stopped {b['id']} after {_hms(b['audio_s'])}; building chapters (needlestack session show {b['id']})\n")
        return 0
    if act in ("status", "list"):
        code, b = call(base, "GET", "/sessions", None, tok)
        if code != 200:
            return fail(out, code, b)
        if show:
            show(b if act == "list" else b["recording"])
            return 0
        if act == "status":
            out.write((fmt_session(b["recording"]) if b["recording"] else "no session recording") + "\n")
            return 0
        for x in b["sessions"]:
            out.write(fmt_session(x) + "\n")
        out.write(f"{len(b['sessions'])} session(s)\n")
        return 0
    if act == "show":
        code, b = call(base, "GET", f"/sessions/{a.arg}", None, tok)
        if code != 200:
            return fail(out, code, b)
        out.write((json.dumps(b, indent=1, ensure_ascii=False) if show else fmt_session(b, chapters=True)) + "\n")
        return 0
    if act == "download":
        return download(base, f"/sessions/{a.arg}/{'cue' if a.cue else 'audio'}", tok, a.out, out)
    if act == "delete":
        code, b = call(base, "DELETE", f"/sessions/{a.arg}", None, tok)
        if code != 200:
            return fail(out, code, b)
        out.write(f"deleted {b['id']}: {b['title']}\n")
        return 0
    if act in ("share", "unshare"):
        code, b = call(base, "POST" if act == "share" else "DELETE", f"/sessions/{a.arg}/share", None, tok)
        if code != 200:
            raise ValueError(f"{code}: {(b or {}).get('error')}")
        out.write(json.dumps(b) + "\n" if show else (f"{b['id']} shared: {b['share']['path']} (on your public host)\n"
                  if act == "share" else f"{b['id']} is private again: its link no longer works\n"))
        return 0
    raise ValueError(f"unknown session action {act}")


def review_body(item, what, side, guest=False):
    """The answer the review command means: the Nth ranked guess, a record id, ARTIST TITLE, or a word. guest = the
    record named is a guest's (answer guest with that record)."""
    words = {"guest": "guest", "skip": "skip", "not-mine": "not_mine", "undo": "undo"}
    if len(what) == 1 and what[0] in words:
        if guest and what[0] != "guest":
            raise ValueError("--guest names a guest's record: give the record (N, a link, a record id or \"ARTIST\" \"TITLE\")")
        return {"answer": words[what[0]]}
    body = _review_record(item, what, side)
    return {**body, "answer": "guest"} if guest else body


def _review_record(item, what, side):
    sd = {"side": side.upper()} if side else {}
    if len(what) == 1 and what[0].isdigit():
        n = int(what[0])
        if not 1 <= n <= len(item["candidates"]):
            raise ValueError(f"there are {len(item['candidates'])} guess(es) for {item['id']}")
        c = item["candidates"][n - 1]
        sd = sd or ({"side": c["side"]} if c.get("side") else {})
        return {"answer": "record", "record": {"record_id": c["record_id"], **sd}}
    if len(what) == 1 and what[0].startswith(("https://", "discogs-master:")):
        return {"answer": "record", "record": {"ref": what[0], **sd}}       # a link (needlestack find prints them): added first
    if len(what) == 1:
        return {"answer": "record", "record": {"record_id": what[0], **sd}}
    if len(what) == 2:
        return {"answer": "record", "record": {"artist": what[0], "title": what[1], **sd}}
    raise ValueError('answer with N, a link, a record id, "ARTIST" "TITLE", guest, skip, not-mine or undo')


def intake_edit(a):
    body = {k: (getattr(a, k) or None) for k in ("artist", "title", "label", "catno", "shelf") if getattr(a, k) is not None}
    if a.kind:
        body["kind"] = a.kind
    sides = []
    for x in a.side:
        item, _, rest = x.partition("=")
        if ":" in rest:
            letter, _, song = rest.partition(":")
        else:
            letter, song = (rest, "") if len(rest) == 1 else ("", rest)
        if not item.isdigit():
            raise ValueError("--side ITEM=LETTER:SONG, e.g. --side 15=B:Common as Muck")
        sides.append({"item": int(item), **({"side": letter.upper()} if letter else {}), **({"title": song} if song else {})})
    if sides:
        body["sides"] = sides
    if a.tracks:
        body["tracks"] = sides_of(a.tracks)
    return body


def intake(a, base, tok, out, show):
    """needlestack intake ...: the intake component's operations."""
    act, args = a.action, a.args
    need = {"edit": 1, "file": 1, "merge": 2, "split": 1, "rotate": 1, "read": 1, "retry": 1, "dismiss": 1}.get(act, 0)
    if len(args) < need or (act == "upload" and not args):
        raise ValueError(f"needlestack intake {act} needs {'PHOTO…' if act == 'upload' else str(need) + ' argument(s)'}")
    if act == "list":
        code, b = call(base, "GET", "/intake")
        if code != 200:
            return fail(out, code, b)
        if show:
            show(b)
            return 0
        for p in b["photos"]:
            if p["status"] != "read":
                out.write(f"photo {p['id']}: {p['status']}" + (f" ({p['error']})" if p.get("error") else "") + "\n")
        for r in b["records"]:
            sides = "; ".join(f"[{x['item']}] {x.get('side') or '?'}: {x.get('title') or '-'}" for x in r["sides"])
            res = r.get("result") or {}
            out.write(f"{r['id']}  {r['status']:7} {r['kind']:4} {r.get('artist') or '?'} – {r.get('title') or ''}  {sides}"
                      + (f"  -> {res['status']} {res['record_id']}" if res else "") + "\n")
        out.write(f"{sum(r['status'] in ('open', 'reading') for r in b['records'])} to check (reader: {b['reader']})\n")
        return 0
    if act == "upload":
        import mimetypes
        bad = 0
        for f in args:
            data = open(f, "rb").read()
            ctype = mimetypes.guess_type(f)[0] or "image/jpeg"
            req = urllib.request.Request(base.rstrip("/") + "/intake/photos", data=data, method="POST",
                                         headers={"Content-Type": ctype, **({"Authorization": f"Bearer {tok}"} if tok else {})})
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    b = json.load(r)
                out.write(f"{f}: photo {b['photo_id']} queued\n")
            except urllib.error.HTTPError as e:
                bad += 1
                out.write(f"{f}: {e.code} {e.read(300).decode(errors='replace')}\n")
            except urllib.error.URLError as e:
                raise Unreachable(f"{base}: {e.reason}") from None
        return 1 if bad else 0
    path, body = {
        "edit": lambda: (f"/intake/{args[0]}", intake_edit(a)),
        "file": lambda: (f"/intake/{args[0]}/file", {**intake_edit(a), **({"ref": "printed"} if a.printed else {})} or None),
        "merge": lambda: (f"/intake/{args[0]}/merge", {"with": int(args[1]) if args[1].isdigit() else args[1]}),
        "split": lambda: (f"/intake/items/{args[0]}/split", None),
        "rotate": lambda: (f"/intake/items/{args[0]}/rotate", {"by": int(args[1]) if len(args) > 1 and args[1].isdigit() else 90}),
        "read": lambda: (f"/intake/items/{args[0]}/read", None),
        "retry": lambda: (f"/intake/photos/{args[0]}/retry", None),
        "dismiss": lambda: (f"/intake/{args[0]}/dismiss", None),
    }[act]()
    if act == "edit" and not body:
        raise ValueError("nothing to change (see needlestack intake --help)")
    code, b = call(base, "PATCH" if act == "edit" else "POST", path, body, tok)
    if code not in (200, 202):
        return fail(out, code, b)
    if show:
        show(b)
        return 0
    res = b.get("result") or {}
    out.write((f"filed: {res['artist']} – {res['title']}: " + ("already yours" if res["status"] == "owned" else "added to your records")
               if act == "file" else f"{act}: done") + "\n")
    return 0


def requests_cmd(a, web, tok, out, show):
    """party / request / fill / drop: the web-api's request operations (setParty, hostRequest, fillRequest, dropRequest)."""
    from urllib.parse import quote
    if a.cmd == "party":
        body = {**({"mode": a.mode} if a.mode else {}), **({"prep": a.prep == "on"} if a.prep else {})}
        if not body:
            out.write("say what: needlestack party open|closed|auto, and/or --prep on|off\n")
            return 2
        code, b = call(web, "POST", "/party", body, tok)
        done = ", ".join(([f"requests {a.mode}"] if a.mode else []) + ([f"prep {a.prep}"] if a.prep else []))
    elif a.cmd == "request":
        code, b = call(web, "POST", "/party/requests", {"record_id": a.record}, tok)
        done = f"requested {a.record}"
    elif a.cmd == "fill":
        code, b = call(web, "POST", f"/requests/{quote(a.id, safe='')}/fill", {"how": a.how}, tok)
        done = f"request {a.id}: " + ("you're putting it on" if a.how == "turntable" else "playing your archived recording")
    else:
        code, b = call(web, "DELETE", f"/requests/{quote(a.id, safe='')}", None, tok)
        done = f"request {a.id} dropped"
    if not 200 <= code < 300:
        return fail(out, code, b or {})
    out.write(json.dumps(b) + "\n" if show else done + "\n")
    return 0


def announce(a, identifier, tok, out, show):
    """announce: "I'm putting this on" (the identifier's announce: labels the current or next play)."""
    side = {"side": a.side} if a.side else {}
    if a.artist or a.title:
        if not (a.artist and a.title) or a.record:
            out.write("say which record: a record id or link, or --artist and --title\n")
            return 2
        body = {"artist": a.artist, "title": a.title, **side}
    elif a.record:
        body = {("ref" if "://" in a.record else "record_id"): a.record, **side}
    else:
        out.write("say which record: a record id or link, or --artist and --title\n")
        return 2
    code, b = call(identifier, "POST", "/announce", body, tok)
    if not 200 <= code < 300:
        return fail(out, code, b or {})
    out.write(json.dumps(b) + "\n" if show else "announced: the current or next play is that record\n")
    return 0


def run(a, cat, web, tok, out, show):
    if a.cmd in ("party", "request", "fill", "drop"):
        return requests_cmd(a, web, tok, out, show)
    if a.cmd == "review":
        code, b = call(cat, "GET", "/review")
        if code != 200:
            return fail(out, code, b)
        if a.item is None:
            if show:
                show(b)
                return 0
            for it in b["items"]:
                out.write(f"{it['id']}  {it['prompt']}" + (f"  (heard: {', '.join(it['heard'])})" if it["heard"] else "") + "\n")
                for i, c in enumerate(it["candidates"], 1):
                    out.write(f"    {i}. {c['artist']} - {c['title']}" + (f", side {c['side']}" if c.get("side") else "")
                              + f"  {round(c['score'] * 100)}%" + ("" if c["owned"] else "  (not in the catalog yet)")
                              + f"  [{c['record_id']}]\n" + "".join(f"         {r}\n" for r in c["reasons"]))
            out.write(f"{len(b['items'])} to review" + ("; answer with: needlestack review ITEM 1" if b["items"] else "") + "\n")
            return 0
        item = next((i for i in b["items"] if i["id"] == a.item), None)
        if item is None:
            out.write(f"no review item {a.item}\n")
            return 1
        if not a.what:
            raise ValueError("say what it was: N, a link, a record id, \"ARTIST\" \"TITLE\", guest, skip, not-mine or undo")
        code, r = call(cat, "POST", f"/review/{a.item}/answer", review_body(item, a.what, a.side, a.guest), tok)
        if code != 200:
            return fail(out, code, r)
        rec = r.get("record")
        out.write(json.dumps(r) + "\n" if show else
                  f"{a.item}: " + (f"{rec['artist']} - {rec['title']}  [{rec['record_id']}]" + (", a guest's record" if r["answer"] == "guest" else "")
                                   if rec else r["answer"]) + "\n")
        return 0
    if a.cmd == "lookup":
        import time
        key = f"review:{a.item}"
        code, b = call(cat, "POST", "/lookups", {"for": key, "item": a.item}, tok)
        if code != 202:
            return fail(out, code, b)
        for _ in range(180):                               # it runs in the catalog; MusicBrainz allows a request a second
            if b["status"] != "running":
                break
            time.sleep(1)
            code, page = call(cat, "GET", "/lookups")
            b = next((d for d in (page or {}).get("lookups", []) if d["for"] == key), b) if code == 200 else b
        if show:
            show(b)
            return 0
        if b["status"] != "done":
            out.write("still looking: run it again in a minute\n" if b["status"] == "running" else f"the lookup failed: {b.get('error')}\n")
            return 1
        for n in b["notes"]:
            out.write(f"note: {n}\n")
        for i, o in enumerate(b["options"], 1):
            out.write(f"{i}. {o['artist']} - {o['title']}" + (f", side {o['side']}" if o.get("side") else "") + f"  {round(o['score'] * 100)}%"
                      + f"  ({o['source']}{', yours' if o.get('record_id') else ''})" + ("  <- best" if o["ref"] == b.get("best") else "")
                      + f"\n   {o.get('record_id') or o.get('url') or o['ref']}\n" + "".join(f"     {r}\n" for r in o["reasons"]))
        out.write(f"{len(b['options'])} found; answer with: needlestack review {a.item} LINK (or a yours: id)\n")
        return 0
    if a.cmd == "find":
        import urllib.parse
        q = urllib.parse.urlencode({"artist": a.artist, "title": a.title})
        code, b = call(cat, "GET", f"/sources/search?{q}", None, tok)
        if code != 200:
            return fail(out, code, b)
        if show:
            show(b)
            return 0
        for n in b["notes"]:
            out.write(f"note: {n}\n")
        for o in b["options"]:
            meta = ", ".join(x for x in (o.get("year"), o.get("type")) if x)
            where = f"yours: {o['record_id']}" if o["source"] == "catalog" else (o.get("url") or o["ref"])
            out.write(f"{o['source']:<11} {o['artist']} - {o['title']}" + (f" ({meta})" if meta else "") + f"\n            {where}\n")
        out.write(f"{len(b['options'])} found; answer a review item with: needlestack review ITEM LINK (or a yours: id)\n")
        return 0
    if a.cmd == "lengths":
        if a.option is None:
            code, b = call(cat, "GET", f"/records/{a.id}/lengths", None, tok)
            if code != 200:
                return fail(out, code, b)
            if show:
                show(b)
                return 0
            mmss = lambda s: f"{int(s) // 60}:{int(s) % 60:02d}" if s else "-"
            for t in b["tracks"]:
                out.write(f"  {t['n']:>5}  {mmss(t['len'])}{'*' if t['measured'] else ' '}  {t['title']}\n")
            for o in b["options"]:
                out.write(f"{o['id']}  {o['label']}: " + ", ".join(f"{n} {mmss(s)}" for n, s in o["lengths"].items()) + "\n")
            out.write(f"{len(b['options'])} option(s); use one with: needlestack lengths {a.id} OPTION [--replace]\n")
            return 0
        code, b = call(cat, "POST", f"/records/{a.id}/lengths", {"option": a.option, "mode": "replace" if a.replace else "fill"}, tok)
        if code != 200:
            return fail(out, code, b)
        out.write(json.dumps(b) + "\n" if show else f"{len(b['changed'])} track length(s) set: {', '.join(b['changed']) or 'none'}\n")
        return 0
    if a.cmd == "cover":
        if a.option is None:
            code, b = call(cat, "GET", f"/records/{a.id}/covers", None, tok)
            if code != 200:
                return fail(out, code, b)
            if show:
                show(b)
                return 0
            for o in b["options"]:
                out.write(f"{o['id']}  {o['label']}  {o['url']}\n")
            out.write(f"{len(b['options'])} option(s); pick with: needlestack cover {a.id} OPTION\n")
            return 0
        code, b = call(cat, "POST", f"/records/{a.id}/cover", {"option": a.option}, tok)
        if code != 200:
            return fail(out, code, b)
        out.write(f"cover set: {b['artist']} - {b['title']}  {b.get('cover')}\n")
        return 0
    if a.cmd == "add":
        if a.from_file or a.side:
            body = manual_body(a)
        elif len(a.what) == 1:
            w = a.what[0]
            body = {"url": w} if w.startswith("https://") else {"musicbrainz": w.removeprefix("rg:")} if len(w.removeprefix("rg:")) == 36 \
                else {"discogs": int(w.removeprefix("discogs:"))} if w.removeprefix("discogs:").isdigit() else None
            if body is None:
                raise ValueError("give a MusicBrainz/Discogs/Apple Music/Wikipedia link, a MusicBrainz id, a Discogs release id, or ARTIST TITLE")
        elif len(a.what) == 2:
            body = {"artist": a.what[0], "title": a.what[1]}
        else:
            raise ValueError('by name it is two arguments: needlestack add "ARTIST" "TITLE"')
        if "sides" in body:
            errs = vc.errors("api#/$defs/manual_record", body)
            if errs:
                raise ValueError("that record isn't typed right: " + "; ".join(errs[:3]))
        elif not vc.is_valid("api#/$defs/add_record", body):
            raise ValueError(f"not a link the catalog understands: {a.what[0]}")
        code, b = call(cat, "POST", "/records", body, tok)
        if code != 201:
            return fail(out, code, b)
        out.write(json.dumps(b) + "\n" if show else f"added {b['artist']} - {b['title']}  [{b['record_id']}]\n")
        return 0
    if a.cmd == "import":
        body = {"username": a.who} if a.source == "discogs" else {"collection": a.who}
        out.write("importing (lookups are rate-limited; a large collection takes a while) ...\n")
        code, b = call(cat, "POST", f"/import/{a.source}", body, tok, timeout=6 * 3600)
        if code != 200:
            return fail(out, code, b)
        if show:
            return show(b) and 0
        out.write(f"added {b['added']}, already had {b['skipped']}, couldn't resolve {len(b['unresolved'])}\n")
        for u in b["unresolved"]:
            out.write(f"  {u}\n")
        return 0
    if a.cmd == "list":
        code, b = call(cat, "GET", "/catalog.json")
        if code != 200:
            return fail(out, code, b)
        albums = [x for x in b["albums"] if a.shelf is None or (x.get("shelf") or "") == a.shelf]
        if show:
            show(albums)
            return 0
        for x in albums:
            out.write(f"{x['artist']} - {x['title']} ({x.get('year') or '?'})  {x['kind']}  {x.get('shelf') or ''}  [{x['id']}]\n")
        out.write(f"{len(albums)} record(s)\n")
        return 0
    if a.cmd == "show":
        code, b = call(cat, "GET", f"/records/{a.id}")
        if code != 200:
            return fail(out, code, b)
        out.write((json.dumps(b, indent=1, ensure_ascii=False) if show else fmt_record(b)) + "\n")
        return 0
    if a.cmd == "edit":
        body = {k: getattr(a, k) for k in ("shelf", "shelf_pos", "kind", "rpm", "artist", "title", "visitor") if getattr(a, k) is not None}
        if a.year is not None:
            body["year"] = str(a.year)
        if a.side:
            body["tracks"] = sides_of(a.side)
        if a.release:
            body["release"] = release_ref(a.release)
        if not body:
            raise ValueError("nothing to change (see needlestack edit --help)")
        code, b = call(cat, "PATCH", f"/records/{a.id}", body, tok)
        if code != 200:
            return fail(out, code, b)
        out.write((json.dumps(b, indent=1, ensure_ascii=False) if show else fmt_record(b)) + "\n")
        return 0
    if a.cmd == "remove":
        code, b = call(cat, "DELETE", f"/records/{a.id}", None, tok)
        if code != 200:
            return fail(out, code, b)
        out.write(f"removed {b['artist']} - {b['title']}  [{b['record_id']}]\n")
        return 0
    if a.cmd == "undo":
        code, b = call(cat, "POST", f"/records/{a.id}/undo", None, tok)
        if code != 200:
            return fail(out, code, b)
        out.write(f"undone {b['artist']} - {b['title']}  [{b['record_id']}]\n")
        return 0
    if a.cmd == "now":
        code, b = call(web, "GET", "/now")
        if code != 200:
            return fail(out, code, b)
        if show:
            show(b)
            return 0
        t = b.get("playing")
        if not b.get("live"):
            out.write("not live\n")
        elif not t:
            out.write("live, track not identified yet\n")
        else:
            out.write(f"{t.get('artist') or '?'} - {t.get('title') or '?'}" + (f"  ({t['album']}" + (f", {t['n']}" if t.get("n") else "") + ")" if t.get("album") else "")
                      + (f"  {b['listeners']} listening" if b.get("listeners") else "") + "\n")
        return 0
    raise ValueError(f"unknown command {a.cmd}")


if __name__ == "__main__":
    sys.exit(main())
