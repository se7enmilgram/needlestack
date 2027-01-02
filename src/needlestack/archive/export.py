"""Export each side's best take for a music player (Plex, Jellyfin, Navidrome...) as one tagged FLAC per SONG
(decision 52; decision 51 was one file per side), laid out the way music players expect:

    <out>/<Artist>/<Album> (<Year>)/<NN> - <song>.flac       NN = the song's number on its disc
    <out>/<Artist>/<Album> (<Year>)/<D>-<NN> - <song>.flac   records with more than one disc (more than two sides)
    <out>/<Artist>/<Album> (<Year>)/cover.jpg                the catalog's cover, when it has one

Song boundaries come from `split` (catalog lengths + Shazam marks, snapped to the gaps in the audio). The songs cover
the whole side, cut sample-exact with no fades between songs, so gapless playback sounds like the record; songs that
run into each other are cut at the estimate. The side's own ends lose the needle drop and the run-out groove
(`split.needle`) and get a 20 ms fade, as the cut is in groove noise. A side `split` can't place (no lengths, lengths that don't fit) stays one file
("Side A: song / song", numbered as its first song) so nothing heard is ever missing from the library.
A best take that starts late on the side gets its missing songs from the keeper's "fill" takes, song by song.
Tags come from the catalog, so a renamed record or a better take rewrites its files on the next run. Only files this
exporter wrote are ever changed or removed (it keeps a list in <out>/.needlestack-export.json, with the cached cuts).

Removals are guarded, so a run that sees an empty or broken archive can't empty the library: a run with no takes
or an empty catalog removes nothing, and a run that would remove more than `max_removals_pct` of the exported files
(20 %, at least MIN_REMOVALS) removes none of them; either way it says so (the report's `held`, the archive
component's status is yellow) and the files stay until a run that sees them go for real. The export refuses an
archive root with no masters/ (keeper.require)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import urllib.parse
from pathlib import Path

from needlestack import durable

from . import split as splitter
from .keeper import require, side_of

STATE = ".needlestack-export.json"
MAX_REMOVALS_PCT = 20.0                            # of the files exported so far: more removals in one run are held
MIN_REMOVALS = 10                                  # a run may always remove this many (a renamed record, a re-split)
LIBRARY = ("best", "fill")                         # keeper verdicts the library is made from
BAD = re.compile(r'[/\\:*?"<>|\x00-\x1f]')


def part(s, limit=120):
    """A path component from a name: no separators or reserved characters, no leading/trailing dots or spaces."""
    s = BAD.sub("_", str(s)).strip().strip(".").strip()
    return (s[:limit].rstrip() or "_")


def side_title(record, side):
    songs = [t["title"] for t in record.get("tracks", []) if side_of(str(t.get("n") or "").upper()) == side]
    if len(songs) == 1:
        return songs[0]
    head = f"Side {side}"
    return f"{head}: {' / '.join(songs)}"[:240] if songs else head


def numbering(record):
    """{position: (disc, number on the disc, songs on the disc)} for the record's lettered tracks, in catalog order.
    One disc for up to two sides; after that two sides per disc, in the order the sides first appear."""
    tracks = [str(t.get("n") or "").upper() for t in record.get("tracks", [])]
    sides = []
    for n in tracks:
        s = side_of(n)
        if s and s not in sides:
            sides.append(s)
    disc_of = {s: (i // 2 + 1 if len(sides) > 2 else 1) for i, s in enumerate(sides)}
    by_disc = {}
    for n in tracks:
        if side_of(n):
            by_disc.setdefault(disc_of[side_of(n)], []).append(n)
    out = {}
    for d, ns in by_disc.items():
        for i, n in enumerate(ns):
            out.setdefault(n, (d, i + 1, len(ns)))
    return out, (max(by_disc) if by_disc else 1)


def plan(manifests, catalog, splits=None):
    """manifests: [(flac path, manifest)] of best and fill takes; catalog: catalog.json; splits: {take: split.cuts()
    result} (a best take without one is exported as one file; a fill take without one adds nothing).
    -> ({relpath: job}, skipped)."""
    splits = splits or {}
    albums = {a["id"]: a for a in catalog.get("albums", [])}
    jobs, skipped, dirs = {}, [], {}
    by_record = {}
    for flac, m in manifests:
        if m.get("kept") not in LIBRARY or not m.get("record_id") or not m.get("side"):
            continue
        a = albums.get(m["record_id"])
        if a is None or not re.fullmatch(r"[A-Z]{1,8}", m["side"]):
            skipped.append(m["take"])                  # not (or no longer) in the catalog, or an unlettered side
            continue
        by_record.setdefault(a["id"], []).append((flac, m))
    for rid, takes in sorted(by_record.items()):
        a = albums[rid]
        year = f" ({a['year']})" if a.get("year") else ""
        folder = f"{part(a['artist'])}/{part(a['title'] + year)}"
        if folder in dirs.values():                    # two records, same artist + title + year: keep them apart
            folder += f" [{part(rid, 40)}]"
        dirs[rid] = folder
        nums, discs = numbering(a)
        base = {"ARTIST": a["artist"], "ALBUMARTIST": a["artist"], "ALBUM": a["title"],
                **({"DATE": str(a["year"])} if a.get("year") else {}),
                **({"GENRE": a["genre"]} if a.get("genre") else {}),
                "NEEDLESTACK_RECORD": rid}
        unknown = sorted({m["side"] for _, m in takes if not any(side_of(n) == m["side"] for n in nums)})
        covered = {}                                    # side -> positions already exported
        for flac, m in sorted(takes, key=lambda x: (x[1]["side"], x[1]["kept"] != "best")):
            side, tk = m["side"], str(m["take"])
            r = splits.get(tk) or {}
            pieces = []                                 # (position or None, title, trim, how)
            have = covered.setdefault(side, set())
            if m["kept"] == "fill":                     # only the songs the side's best take lacks
                if not have:
                    continue                            # no best take for the side here: a fill alone adds nothing
                for sg in r.get("songs") or []:
                    if sg["n"] not in have:
                        pieces.append((sg["n"], sg["title"], {"start_s": sg["start_s"], "end_s": sg["end_s"]}, sg["cut"]))
            elif r.get("songs"):
                for sg in r["songs"]:
                    pieces.append((sg["n"], sg["title"], {"start_s": sg["start_s"], "end_s": sg["end_s"]}, sg["cut"]))
            else:
                on_side = [n for n in nums if side_of(n) == side]
                whole = {"start_s": r["span"][0], "end_s": r["span"][1]} if r.get("span") else m.get("trim")
                if len(on_side) == 1:                   # one song (a 45): its file is the song
                    pieces.append((on_side[0], side_title(a, side), whole, "side"))
                else:
                    pieces.append((on_side[0] if on_side else None, side_title(a, side), whole, None))
                have.update(on_side)                    # the whole side is in this file
            have.update(pc[0] for pc in pieces)
            edge = r.get("span")
            for pos, title, trim, how in pieces:
                if trim and edge:                       # the take's own ends (needle drop, run-out): no click
                    trim = {**trim, **({"fade_in_s": FADE_S} if trim["start_s"] == edge[0] else {}),
                            **({"fade_out_s": FADE_S} if trim["end_s"] == edge[1] else {})}
                if pos in nums:
                    d, n, total = nums[pos]
                else:                                   # a side the catalog lists no songs for: after the rest
                    d, n, total = discs, len([p for p in nums if nums[p][0] == discs]) + unknown.index(side) + 1, None
                whole = pieces[0][3] is None
                tags = {**base, "TITLE": title, "TRACKNUMBER": str(n), "DISCNUMBER": str(d), "DISCTOTAL": str(discs),
                        **({"TRACKTOTAL": str(total)} if total else {}),
                        "COMMENT": f"Vinyl, {'side ' + side if whole else pos} (Needlestack archive take {tk}"
                                   + (f"; whole side, not split: {r['why']}" if whole and r.get("why") else "")
                                   + (f"; cut {how}" if how in ("gap", "estimated") else "") + ")",
                        "NEEDLESTACK_SIDE": side, "NEEDLESTACK_TAKE": tk,
                        **({"NEEDLESTACK_POSITION": pos} if pos and not whole else {})}
                num = f"{d}-{n:02d}" if discs > 1 else f"{n:02d}"
                rel = f"{folder}/{num} - {part(title, 100)}.flac"
                job = {"src": str(flac), "trim": trim, "tags": tags, "cover": a.get("cover")}
                job["sig"] = hashlib.sha1(json.dumps([tk, trim, tags], sort_keys=True).encode()).hexdigest()
                jobs[rel] = job
    return jobs, skipped


FADE_S = 0.02        # at a take's outer edges only: the cut is in groove noise, which can click


def ffmpeg_export(src, dest, trim, tags):
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    fades = []
    if trim:
        cmd += ["-ss", f"{trim['start_s']:.3f}", "-to", f"{trim['end_s']:.3f}"]   # sample-accurate (decoded)
        if trim.get("fade_in_s"):
            fades.append(f"afade=t=in:st=0:d={trim['fade_in_s']}")
        if trim.get("fade_out_s"):
            fades.append(f"afade=t=out:st={trim['end_s'] - trim['start_s'] - trim['fade_out_s']:.3f}:d={trim['fade_out_s']}")
    cmd += ["-i", str(src), "-map", "0:a", "-map_metadata", "-1", *(["-af", ",".join(fades)] if fades else []),
            "-c:a", "flac", "-compression_level", "5"]
    for k, v in tags.items():
        cmd += ["-metadata", f"{k}={v}"]
    subprocess.run(cmd + ["-f", "flac", str(dest)], check=True)


def fetch(src):
    if src.startswith(("http://", "https://")):
        import urllib.request
        with urllib.request.urlopen(src, timeout=30) as r:
            return r.read()
    return Path(src).read_bytes()


class Exporter:
    def __init__(self, out, writer=ffmpeg_export, fetch=fetch, log=print, split=splitter.split_side,
                 max_removals_pct=MAX_REMOVALS_PCT):
        self.out = Path(out)
        self.writer, self.fetch, self.log, self.split = writer, fetch, log, split
        self.max_removals_pct = max_removals_pct

    def _hold(self, manifests, catalog, gone, exported):
        """Why this run's removals are held (None: they go ahead). gone = files to remove, exported = files so far."""
        if not gone:
            return None
        if not manifests:
            return f"no takes in the archive this run: {len(gone)} file(s) not removed"
        if not catalog.get("albums"):
            return f"the catalog has no records this run: {len(gone)} file(s) not removed"
        cap = max(MIN_REMOVALS, int(exported * self.max_removals_pct / 100))
        if len(gone) > cap:
            return (f"{len(gone)} of {exported} file(s) would go, more than this run may remove ({cap}: "
                    f"{self.max_removals_pct:g} % of the library, at least {MIN_REMOVALS}): none removed; if they "
                    f"really should go, raise [archive] library_max_removals_pct for one run")
        return None

    def _splits(self, manifests, catalog, cache):
        """{take: cuts} for the best takes, reusing cached cuts while the take, its marks and its songs are unchanged."""
        albums = {a["id"]: a for a in catalog.get("albums", [])}
        out, fresh = {}, {}
        for flac, m in manifests:
            a = albums.get(m.get("record_id"))
            if m.get("kept") not in LIBRARY or a is None or not m.get("side"):
                continue
            tracks = splitter.side_tracks(a, m["side"])
            key, tk = splitter.cache_key(m, tracks), str(m["take"])
            hit = cache.get(tk)
            if hit and hit.get("key") == key:
                r = hit["result"]
            else:
                try:
                    r = self.split(flac, m, tracks)
                except (OSError, subprocess.CalledProcessError) as e:
                    self.log(f"archive export: take {tk} not split ({e})")
                    r = {"why": f"analysis failed: {e}"}
                    key = None                          # try again next run
            out[tk] = r
            if key:
                fresh[tk] = {"key": key, "result": r}
        return out, fresh

    def _state(self):
        try:
            return json.loads((self.out / STATE).read_text())
        except (OSError, ValueError):
            return {"files": {}, "covers": {}}

    def run(self, manifests, catalog, catalog_src=None, on_change=None):
        st = self._state()
        files, covers = st.get("files", {}), st.get("covers", {})
        splits, cache = self._splits(manifests, catalog, st.get("splits", {}))
        jobs, skipped = plan(manifests, catalog, splits)
        report = {"written": 0, "unchanged": 0, "removed": 0, "skipped": len(skipped), "covers": 0, "failed": 0,
                  "split": sum(1 for r in splits.values() if r.get("songs")),
                  "whole": sum(1 for j in jobs.values() if "not split:" in j["tags"]["COMMENT"]),
                  "estimated": sum(1 for r in splits.values() for sg in r.get("songs", []) if sg["cut"] == "estimated")}
        self.out.mkdir(parents=True, exist_ok=True)
        for rel, job in jobs.items():
            dest = self.out / rel
            if files.get(rel) == job["sig"] and dest.exists():
                report["unchanged"] += 1
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(f".{dest.name}.part")
            try:
                self.writer(job["src"], tmp, job["trim"], job["tags"])
                os.replace(tmp, dest)
            except Exception as e:                              # one bad take: the rest of the library still goes
                tmp.unlink(missing_ok=True)
                self.log(f"archive export: {rel} not written ({type(e).__name__}: {e}); its old file stays, next run "
                         "tries again")
                report["failed"] += 1
                report.setdefault("failures", []).append(rel)
                continue
            files[rel] = job["sig"]
            report["written"] += 1
        gone = [r for r in files if r not in jobs]              # its side moved, was renamed or left the catalog
        held = self._hold(manifests, catalog, gone, len(files))
        if held:
            report["held"], report["held_why"] = len(gone), held
            self.log(f"archive export: removals held: {held}")
            gone = []
        for rel in gone:
            (self.out / rel).unlink(missing_ok=True)
            del files[rel]
            report["removed"] += 1
        want = {}
        for rel, job in jobs.items():
            if job["cover"]:
                want[str(Path(rel).parent / "cover.jpg")] = job["cover"]
        for rel, cov in want.items():
            if covers.get(rel) == cov and (self.out / rel).exists():
                continue
            src = urllib.parse.urljoin(catalog_src, cov) if catalog_src and catalog_src.startswith("http") else \
                str(Path(catalog_src).parent / cov) if catalog_src else cov
            try:
                body = self.fetch(src)
            except OSError as e:
                self.log(f"archive export: no cover for {rel}: {e}")
                continue
            durable.write_bytes(self.out / rel, body)
            covers[rel] = cov
            report["covers"] += 1
        for rel in [r for r in covers if r not in want] if not held else []:
            (self.out / rel).unlink(missing_ok=True)
            del covers[rel]
        for d in sorted({p for p in self.out.rglob("*") if p.is_dir()}, key=lambda p: len(p.parts), reverse=True):
            if not any(d.iterdir()):
                d.rmdir()                                       # empty album / artist folders left by removals
        tmp = self.out / f"{STATE}.tmp"
        tmp.write_text(json.dumps({"files": files, "covers": covers, "splits": cache}, indent=1, sort_keys=True))
        os.replace(tmp, self.out / STATE)
        self.log(f"archive export: {report['written']} file(s) written, {report['failed']} failed, "
                 f"{report['unchanged']} unchanged, "
                 f"{report['removed']} removed, {report['covers']} cover(s); {report['split']} side(s) split into songs "
                 f"({report['estimated']} cut(s) estimated), {report['whole']} multi-song side(s) kept whole; {report['skipped']} best "
                 "take(s) not in the catalog yet")
        if on_change and (report["written"] or report["removed"] or report["covers"]):
            try:                                     # e.g. ask the music server to rescan (it may not see NFS writes)
                r = subprocess.run(on_change, shell=True, capture_output=True, text=True, timeout=120)
                if r.returncode:
                    self.log(f"archive export: --on-change exited {r.returncode}: {(r.stderr or r.stdout).strip()[-200:]}")
            except (OSError, subprocess.TimeoutExpired) as e:
                self.log(f"archive export: --on-change failed: {e}")
        return report


def best_takes(root):
    """The takes the library is made from: each side's best take and its fill takes. An archive root with no
    masters/ is ArchiveMissing, never "no takes"."""
    require(root)
    for p in sorted(Path(root).glob("masters/*/*/take-*.json")):
        m = json.loads(p.read_text())
        if m.get("kept") in LIBRARY:
            yield p.with_name(m["audio"]["file"]), m


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="python -m needlestack.archive.export", description=__doc__.splitlines()[0])
    ap.add_argument("--root", required=True, help="archive root (holds masters/)")
    ap.add_argument("--catalog", required=True, help="catalog.json, path or URL (tags; covers relative to it)")
    ap.add_argument("--out", required=True, help="the music library folder to write")
    ap.add_argument("--max-removals-pct", type=float, default=MAX_REMOVALS_PCT,
                    help=f"a run that would remove more than this %% of the exported files (at least {MIN_REMOVALS}) "
                         "removes none (default %(default)s)")
    ap.add_argument("--on-change", metavar="CMD", help="shell command run after a run that wrote, removed or re-covered "
                    "files (e.g. tell the music server to rescan: file watchers often miss NFS writes)")
    a = ap.parse_args(argv)
    export(a.root, a.catalog, a.out, a.on_change, max_removals_pct=a.max_removals_pct)


def export(root, catalog, out, on_change=None, log=print, max_removals_pct=MAX_REMOVALS_PCT):
    """One export run (the CLI's and the archive component's, decision 104) -> Exporter.run's report."""
    import needlestack.contracts as vc
    takes = []
    for flac, m in best_takes(root):
        vc.validate("archive", m)
        takes.append((flac, m))
    return Exporter(out, log=log, max_removals_pct=max_removals_pct).run(takes, json.loads(fetch(catalog)), catalog_src=catalog, on_change=on_change)


if __name__ == "__main__":
    main()
