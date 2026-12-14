"""Export each side's best take for a music player (Plex, Jellyfin, Navidrome...): trimmed, tagged FLAC, one file
per side (decision 51), laid out the way music players expect:

    <out>/<Artist>/<Album> (<Year>)/<NN> - <title>.flac     NN = side number (A = 01, B = 02, ...)
    <out>/<Artist>/<Album> (<Year>)/cover.jpg                the catalog's cover, when it has one

A side with one song is titled by that song (a 45 reads as its two songs); a longer side is "Side A: song / song".
Tags come from the catalog, so a renamed record or a better take rewrites its files on the next run. Only files this
exporter wrote are ever changed or removed (it keeps a list in <out>/.needlestack-export.json)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import urllib.parse
from pathlib import Path

from .keeper import side_of

STATE = ".needlestack-export.json"
BAD = re.compile(r'[/\\:*?"<>|\x00-\x1f]')


def part(s, limit=120):
    """A path component from a name: no separators or reserved characters, no leading/trailing dots or spaces."""
    s = BAD.sub("_", str(s)).strip().strip(".").strip()
    return (s[:limit].rstrip() or "_")


def side_number(side):
    """A = 1 ... Z = 26; other side names (ONE, AA) come after, in name order (caller handles those)."""
    return ord(side) - 64 if len(side) == 1 and "A" <= side <= "Z" else None


def side_title(record, side):
    songs = [t["title"] for t in record.get("tracks", []) if side_of(str(t.get("n") or "").upper()) == side]
    if len(songs) == 1:
        return songs[0]
    head = f"Side {side}"
    return f"{head}: {' / '.join(songs)}"[:240] if songs else head


def plan(manifests, catalog):
    """manifests: [(flac path, manifest)] of best takes; catalog: catalog.json. -> ({relpath: job}, skipped)."""
    albums = {a["id"]: a for a in catalog.get("albums", [])}
    jobs, skipped, dirs = {}, [], {}
    by_record = {}
    for flac, m in manifests:
        if m.get("kept") != "best" or not m.get("record_id") or not m.get("side"):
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
        named = sorted({m["side"] for _, m in takes if side_number(m["side"]) is None})
        total = max([side_number(m["side"]) or 0 for _, m in takes] + [0]) + len(named)
        for flac, m in takes:
            n = side_number(m["side"]) or (26 + named.index(m["side"]) + 1)
            title = side_title(a, m["side"])
            tags = {"ARTIST": a["artist"], "ALBUMARTIST": a["artist"], "ALBUM": a["title"], "TITLE": title,
                    "TRACKNUMBER": str(n), "TRACKTOTAL": str(total), "DISCNUMBER": "1",
                    **({"DATE": str(a["year"])} if a.get("year") else {}),
                    **({"GENRE": a["genre"]} if a.get("genre") else {}),
                    "COMMENT": f"Vinyl, side {m['side']} (Needlestack archive take {m['take']})",
                    "NEEDLESTACK_RECORD": rid, "NEEDLESTACK_SIDE": m["side"], "NEEDLESTACK_TAKE": str(m["take"])}
            rel = f"{folder}/{n:02d} - {part(title, 100)}.flac"
            job = {"src": str(flac), "trim": m.get("trim"), "tags": tags, "cover": a.get("cover")}
            job["sig"] = hashlib.sha1(json.dumps([m["take"], m.get("trim"), tags], sort_keys=True).encode()).hexdigest()
            jobs[rel] = job
    return jobs, skipped


def ffmpeg_export(src, dest, trim, tags):
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    if trim:
        cmd += ["-ss", f"{trim['start_s']:.2f}", "-to", f"{trim['end_s']:.2f}"]
    cmd += ["-i", str(src), "-map", "0:a", "-map_metadata", "-1", "-c:a", "flac", "-compression_level", "5"]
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
    def __init__(self, out, writer=ffmpeg_export, fetch=fetch, log=print):
        self.out = Path(out)
        self.writer, self.fetch, self.log = writer, fetch, log

    def _state(self):
        try:
            return json.loads((self.out / STATE).read_text())
        except (OSError, ValueError):
            return {"files": {}, "covers": {}}

    def run(self, manifests, catalog, catalog_src=None):
        jobs, skipped = plan(manifests, catalog)
        st = self._state()
        files, covers = st.get("files", {}), st.get("covers", {})
        report = {"written": 0, "unchanged": 0, "removed": 0, "skipped": len(skipped), "covers": 0}
        self.out.mkdir(parents=True, exist_ok=True)
        for rel, job in jobs.items():
            dest = self.out / rel
            if files.get(rel) == job["sig"] and dest.exists():
                report["unchanged"] += 1
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(f".{dest.name}.part")
            self.writer(job["src"], tmp, job["trim"], job["tags"])
            os.replace(tmp, dest)
            files[rel] = job["sig"]
            report["written"] += 1
        for rel in [r for r in files if r not in jobs]:          # its side moved, was renamed or left the catalog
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
            (self.out / rel).write_bytes(body)
            covers[rel] = cov
            report["covers"] += 1
        for rel in [r for r in covers if r not in want]:
            (self.out / rel).unlink(missing_ok=True)
            del covers[rel]
        for d in sorted({p for p in self.out.rglob("*") if p.is_dir()}, key=lambda p: len(p.parts), reverse=True):
            if not any(d.iterdir()):
                d.rmdir()                                       # empty album / artist folders left by removals
        tmp = self.out / f"{STATE}.tmp"
        tmp.write_text(json.dumps({"files": files, "covers": covers}, indent=1, sort_keys=True))
        os.replace(tmp, self.out / STATE)
        self.log(f"archive export: {report['written']} side(s) written, {report['unchanged']} unchanged, "
                 f"{report['removed']} removed, {report['covers']} cover(s), {report['skipped']} best take(s) "
                 "not in the catalog yet")
        return report


def best_takes(root):
    for p in sorted(Path(root).glob("masters/*/*/take-*.json")):
        m = json.loads(p.read_text())
        if m.get("kept") == "best":
            yield p.with_name(m["audio"]["file"]), m


def main(argv=None):
    import argparse
    import needlestack.contracts as vc
    ap = argparse.ArgumentParser(prog="python -m needlestack.archive.export", description=__doc__.splitlines()[0])
    ap.add_argument("--root", required=True, help="archive root (holds masters/)")
    ap.add_argument("--catalog", required=True, help="catalog.json, path or URL (tags; covers relative to it)")
    ap.add_argument("--out", required=True, help="the music library folder to write")
    a = ap.parse_args(argv)
    takes = []
    for flac, m in best_takes(a.root):
        vc.validate("archive", m)
        takes.append((flac, m))
    Exporter(a.out).run(takes, json.loads(fetch(a.catalog)), catalog_src=a.catalog)


if __name__ == "__main__":
    main()
