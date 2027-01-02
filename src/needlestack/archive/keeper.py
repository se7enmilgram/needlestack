"""Keep each side's best take (decision 48). Layout under the archive root:

    incoming/take-N.{flac,json}               uploaded, not yet known which record/side
    incoming/take-N.cNNN.flac                 a take recorded in chunks: joined into take-N.flac when its manifest is in
    masters/<record>/<side>/take-N.{flac,json} attributed; one per side has kept = "best", the rest "spare" or "fill"

`index` = what the identifier knows now about each take ({take: {status, record_id, side, quality}}): takes
recorded before their record was in the catalog get attributed later. It is the fingerprint store's
`getArchiveIndex` (a URL, decision 81) or a file of the same shape. `set_aside` takes (a person set the play aside)
stay unfiled in incoming, never pruned, until someone decides (the console's Unfiled page); only `rejected` (noise)
is deleted. Deleted = moved to the archive's trash (decision 98, archive/trash.py). Spare takes are deleted `grace_days` after
they were recorded; best takes and unattributed takes never are. Records are never pruned.

A best take can start late on the side (the needle went down on song 2). A spare that starts earlier holds songs the
best take lacks: it is kept as "fill" (never pruned while that is so) and the library export takes those songs from
it. `first(record_id, side, manifest)` -> index of the take's first song on the side, or None when unknown (a spare
whose start is unknown may hold the missing songs: keeping one costs disk, pruning it could lose music).

A side's master can be chosen by hand (decision 74): `masters/<record>/<side>/pin.json` = {"take", "at"}, written by
the archive component. The pinned take ranks first, so it is the side's best take for as long as the pin stays.

A take the index says is `joined` into another (decision 82: the identifier took one side for several plays and the
fingerprint store joined them) is spliced onto that take, and its own files go: `join_takes`.
A run holds `.keeper.lock` in the archive root; the archive component's changes take it too, so they never cross.

The archive must really be there: a run (and the library export) refuses when the root or its `masters/` is missing,
never creating `masters/` itself, so an unmounted share (a bare mountpoint) is an error, not an empty archive whose
library export then empties the music library. A new archive is made once, on purpose: `needlestack setup` does it
for `[archive] root`, or `python -m needlestack.archive.keeper --root DIR --init`."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from .trash import trash

KEEPABLE = {"labelled", "provisional"}
SHORT_S = 30.0           # decision 83: a split side this much shorter than its catalog length isn't whole
SLACK = (1.25, 90.0)     # a take may hold up to 1.25 x its side's catalog length + 90 s of music ...
FORMAT_CAP_S = {'7"': 600.0, '10"': 900.0}   # ... or, when the side's length isn't known, this much by format
SIDE_CAP_S = 1920.0      # (anything else: a long LP side)
ORPHAN_S = 6 * 3600      # a chunk with no manifest this long after it arrived belongs to a discarded or crashed take


def ffmpeg_join(chunks, out):
    """Chunks -> one FLAC: decoded and re-encoded, so it is lossless and sample-exact (no seams at the joins)."""
    lst = out.with_suffix(".list")
    lst.write_text("".join(f"file '{c.name}'\n" for c in chunks))
    try:
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                        "-c:a", "flac", "-compression_level", "5", "-f", "flac", str(out)], check=True, cwd=out.parent)
    finally:
        lst.unlink(missing_ok=True)


def ffmpeg_splice(a, b, out, rate, b_from, gap):
    """Take b spliced onto take a (decision 82): all of a, `gap` samples of silence (the recorder missed them), then b
    from sample b_from (b's pre-roll overlaps a's tail). Decoded and re-encoded: lossless, sample-exact."""
    fmt = f"aformat=sample_fmts=s16:sample_rates={rate}:channel_layouts=stereo"
    parts, graph = ["[0:a]" + fmt + "[a]"], "[a]"
    if gap > 0:
        parts.append(f"anullsrc=r={rate}:cl=stereo,atrim=end_sample={gap},{fmt}[g]")
        graph += "[g]"
    parts.append(f"[1:a]atrim=start_sample={b_from},asetpts=N/SR/TB,{fmt}[b]")
    graph += "[b]"
    n = 3 if gap > 0 else 2
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(a), "-i", str(b), "-filter_complex",
                    ";".join(parts) + f";{graph}concat=n={n}:v=0:a=1[o]", "-map", "[o]", "-c:a", "flac",
                    "-compression_level", "5", "-f", "flac", str(out)], check=True)


def samples(path):
    """Exact sample count of a FLAC (its STREAMINFO total)."""
    with open(path, "rb") as f:
        head = f.read(42)
    if head[:4] != b"fLaC":
        raise ValueError(f"{path}: not a FLAC")
    info = head[8:42]
    return ((info[13] & 0x0F) << 32) | int.from_bytes(info[14:18], "big")


def spliced(a, b, a_n, b_n, rate):
    """The manifest of take b spliced onto take a (a_n, b_n = their samples) and where b's audio starts in it:
    -> (manifest, b_from, gap). b's marks move onto a's clock; levels, envelope and trim cover both."""
    off = round((b["recorded"]["start"] - a["recorded"]["start"]) * rate)
    b_from, gap = max(0, a_n - off), max(0, off - a_n)
    b_from = min(b_from, b_n)
    at = (a_n + gap - b_from) / rate                     # where b's sample 0 sits in the spliced take
    total = (a_n + gap + b_n - b_from) / rate
    m = {k: v for k, v in a.items()}
    m["audio"] = {**a["audio"], "seconds": round(total, 3)}
    m["audio"].pop("bytes", None)
    a_ts = a["recorded"].get("take_start") or a["recorded"]["start"]
    b_ts = b["recorded"].get("take_start") or b["recorded"]["start"]
    m["recorded"] = {**a["recorded"], "end": max(a["recorded"]["end"], b["recorded"]["end"])}
    shift = b_ts - a_ts
    marks = list(a.get("marks") or []) + [dict(x, t=round(x["t"] + shift, 2)) for x in b.get("marks") or []]
    marks.sort(key=lambda x: x["t"])
    m["marks"] = [x for i, x in enumerate(marks) if not (i and x.get("title") and x.get("title") == marks[i - 1].get("title"))]
    la, lb = a["levels"], b["levels"]
    wa, wb = a_n, max(0, b_n - b_from)
    power = lambda db: 10 ** (db / 10)                # noqa: E731
    rms = 10 * __import__("math").log10((wa * power(la["rms_db"]) + wb * power(lb["rms_db"])) / max(1, wa + wb))
    m["levels"] = {**la, "peak_db": max(la["peak_db"], lb["peak_db"]), "rms_db": round(rms, 2),
                   "floor_db": min(la["floor_db"], lb["floor_db"]), "clipped": la["clipped"] + lb["clipped"]}
    ea, eb = a.get("envelope") or [], b.get("envelope") or []
    step = (a_n / rate) / len(ea) if ea else 1.0
    m["envelope"] = ea + [la["floor_db"]] * round(gap / rate / step) + eb[round(b_from / rate / step):]
    ta = a.get("trim") or {"start_s": 0.0, "end_s": a_n / rate}
    tb = b.get("trim") or {"start_s": 0.0, "end_s": b_n / rate}
    end = at + tb["end_s"] if tb["end_s"] > b_from / rate else ta["end_s"]
    m["trim"] = {"start_s": ta["start_s"], "end_s": round(max(ta["end_s"], min(end, total)), 2)}
    m["joined"] = list(a.get("joined") or []) + [b["take"]] + [t for t in b.get("joined") or []]
    m["quality"], m["overlong"] = None, None
    return m, b_from, gap


def safe(s):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s)


class ArchiveMissing(OSError):
    """The archive root or its masters/ isn't there (a share not mounted?)."""


def missing(root):
    """Why `root` isn't an archive (None when it is): it must be a directory holding masters/."""
    root = Path(root)
    if not root.is_dir():
        return f"the archive root {root} isn't there (share not mounted?)"
    if not (root / "masters").is_dir():
        return (f"{root} holds no masters/ (share not mounted? a new archive is made with "
                f"`python -m needlestack.archive.keeper --root {root} --init` or by `needlestack setup`)")
    return None


def require(root):
    why = missing(root)
    if why:
        raise ArchiveMissing(why)


def init(root):
    """Make a new archive in `root`, which must exist: masters/ and incoming/. -> True if anything was made."""
    root = Path(root)
    if not root.is_dir():
        raise ArchiveMissing(f"the archive root {root} isn't there: make the folder (or mount the share) first")
    made = False
    for d in (root / "masters", root / "incoming"):
        if not d.is_dir():
            d.mkdir()
            made = True
    return made


class Busy(Exception):
    """The keeper lock is held (a run is under way)."""


@contextmanager
def lock(root, wait=True):
    """The keeper's lock on the archive root (flock on .keeper.lock). wait=False raises Busy when it is held."""
    import fcntl
    f = open(Path(root) / ".keeper.lock", "a")
    try:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            raise Busy() from None
        yield
    finally:
        f.close()


def read_pin(side_dir):
    """The take chosen by hand as this side's master, or None."""
    try:
        t = json.loads((Path(side_dir) / "pin.json").read_text()).get("take")
        return t if isinstance(t, str) else None
    except (OSError, ValueError, AttributeError):
        return None


def score(m, expected_s=None, longest_s=None):
    """Higher is better: unclipped, then complete (vs the catalog's side length, else the longest take),
    then fingerprint quality, then the lower noise floor, then the newer recording."""
    t = m.get("trim") or {"start_s": 0, "end_s": m["audio"]["seconds"]}
    dur = t["end_s"] - t["start_s"]
    ref = expected_s or longest_s or dur or 1
    complete = max(0.0, 1 - abs(dur - ref) / ref) if expected_s else min(1.0, dur / ref)
    return (m["levels"]["clipped"] <= 4, complete >= 0.97, round(complete, 3), m.get("quality") or 0,
            -m["levels"]["floor_db"], m["recorded"]["start"])


def music_s(m):
    t = m.get("trim") or {"start_s": 0, "end_s": m["audio"]["seconds"]}
    return t["end_s"] - t["start_s"]


def overlong(m, limit_s):
    """The `overlong` note for a take holding more music than limit_s, else None."""
    dur = music_s(m)
    if not limit_s or dur <= limit_s:
        return None
    return {"music_s": round(dur, 1), "limit_s": round(limit_s, 1),
            "why": f"{dur / 60:.1f} min of music, the side holds at most {limit_s / 60:.1f}"}


class Keeper:
    def __init__(self, root, validate=None, log=print, join=ffmpeg_join, clock=time.time, splice=ffmpeg_splice,
                 create=False):
        """create=True makes a new archive (init) first; otherwise a missing root or masters/ is ArchiveMissing."""
        self.join, self.clock, self.splice = join, clock, splice
        self.root = Path(root)
        self.incoming, self.masters = self.root / "incoming", self.root / "masters"
        if create:
            init(self.root)
        require(self.root)
        self.incoming.mkdir(exist_ok=True)       # inside a real archive: the recorder's folder may just not exist yet
        self.validate, self.log = validate, log

    def manifests(self):
        for p in sorted(self.root.glob("incoming/take-*.json")) + sorted(self.root.glob("masters/*/*/take-*.json")):
            yield p, json.loads(p.read_text())

    def _save(self, path, m):
        if self.validate:
            self.validate(m)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(m))
        os.replace(tmp, path)

    def join_chunks(self):
        """Takes recorded in chunks: once the manifest is in (it comes last), join the chunks into the take's FLAC.
        Chunks nobody claims (a discarded take, a crash mid-take) go after ORPHAN_S. -> (joined, swept)."""
        joined, claimed = 0, set()
        for path in sorted(self.incoming.glob("take-*.json")):
            m = json.loads(path.read_text())
            chunks = m["audio"].get("chunks")
            if not chunks:
                continue
            files = [self.incoming / c for c in chunks]
            claimed.update(f.name for f in files)
            if not all(f.exists() for f in files):
                self.log(f"keeper: take {m['take']}: waiting for {sum(not f.exists() for f in files)} chunk(s)")
                continue
            out = self.incoming / m["audio"]["file"]
            tmp = out.with_name(out.name + ".joining")
            self.join(files, tmp)
            os.replace(tmp, out)
            m["audio"] = {**{k: v for k, v in m["audio"].items() if k != "chunks"}, "bytes": out.stat().st_size}
            self._save(path, m)
            for f in files:
                f.unlink()
            joined += 1
        swept = 0
        for f in self.incoming.glob("take-*.c[0-9][0-9][0-9].flac"):
            if f.name not in claimed and self.clock() - f.stat().st_mtime > ORPHAN_S:
                trash(f, self.clock())
                self.log(f"keeper: orphan chunk {f.name} -> trash (no take claimed it)")
                swept += 1
        return joined, swept

    def join_takes(self, index):
        """Takes the index says are `joined` into another (decision 82: one side the identifier took for several
        plays): spliced onto that take, in recording order, then deleted. The spliced audio goes to a new file and
        the manifest switches to it in one write, so a run cut short never splices twice. -> takes joined."""
        found = {m["take"]: (p, m) for p, m in self.manifests()}
        todo = sorted(((p, m, index[t]["into"]) for t, (p, m) in found.items()
                       if (index.get(t) or {}).get("status") == "joined" and index[t].get("into")),
                      key=lambda x: x[1]["recorded"]["start"])
        n = 0
        for bp, b, into in todo:
            if into not in found:
                self.log(f"keeper: take {b['take']} is part of take {into}, which isn't here: left as it is")
                continue
            ap, a = found[into]
            if a["audio"].get("chunks") or b["audio"].get("chunks"):
                continue
            if b["take"] in (a.get("joined") or []):                # spliced already; the run stopped before cleanup
                self._drop_take(bp, b)
                continue
            af, bf = ap.with_name(a["audio"]["file"]), bp.with_name(b["audio"]["file"])
            rate = a["audio"]["rate"]
            if b["audio"]["rate"] != rate or not af.exists() or not bf.exists():
                self.log(f"keeper: take {b['take']} can't be spliced onto take {into} (audio missing or another rate)")
                continue
            m, b_from, gap = spliced(a, b, samples(af) or round(a["audio"]["seconds"] * rate),
                                     samples(bf) or round(b["audio"]["seconds"] * rate), rate)
            out = ap.with_name(f"take-{safe(a['take'])}.j{len(m['joined'])}.flac")
            tmp = out.with_name(out.name + ".joining")
            self.splice(af, bf, tmp, rate, b_from, gap)
            os.replace(tmp, out)
            m["audio"] = {**m["audio"], "file": out.name, "bytes": out.stat().st_size}
            self._save(ap, m)
            if af != out:
                trash(af, self.clock())                  # the audio before the splice
            self._drop_take(bp, b)
            found[into] = (ap, m)
            n += 1
            self.log(f"keeper: take {b['take']} spliced onto take {into} ({gap / rate:.1f}s gap, "
                     f"{b_from / rate:.1f}s overlap)")
        return n

    def short_splits(self, index, expected):
        """Decision 83: a side the identifier split into several plays is filed only if it came out whole. -> {take:
        note} for a take spliced from pieces holding more than SHORT_S less music than its side's catalog length (once
        no piece is left to splice onto it), and for a piece whose first part isn't in the archive. Those go to (or
        stay in) incoming as `short`, shown in Unfiled as incomplete: deleting one is a person's choice."""
        found = list(self.manifests())
        here = {m["take"] for _, m in found}
        info = lambda m: index.get(m["take"]) or {}                                       # noqa: E731
        waiting = {info(m).get("into") for _, m in found if info(m).get("status") == "joined"}
        out = {}
        for p, m in found:
            if m["audio"].get("chunks"):
                continue
            i = info(m)
            if i.get("status") == "joined":
                if i.get("into") and i["into"] not in here:
                    out[m["take"]] = {"why": f"part of take {i['into']}, whose recording isn't in the archive"}
            elif m.get("joined") and expected and m["take"] not in waiting:
                rid, side = i.get("record_id") or m.get("record_id"), i.get("side") or m.get("side")
                exp = expected(rid, side) if rid and side else None
                if exp and music_s(m) < exp - SHORT_S:
                    out[m["take"]] = {"music_s": round(music_s(m), 1), "side_s": round(exp, 1),
                                      "why": f"{music_s(m) / 60:.1f} min of music, the side is {exp / 60:.1f}: "
                                             f"part of it never reached the archive"}
        return out

    def _drop_take(self, path, m, why="spliced onto another take"):
        """Decision 98: a take the keeper deletes goes to the trash (`.deleted.` files), never straight away."""
        trash(path.with_name(m["audio"]["file"]), self.clock())
        trash(path, self.clock())
        self.log(f"keeper: take {m['take']} -> trash ({why})")

    def _move(self, path, m, dest_dir):
        dest_dir.mkdir(parents=True, exist_ok=True)
        flac = path.with_name(m["audio"]["file"])
        os.replace(flac, dest_dir / flac.name)
        new = dest_dir / path.name
        self._save(new, m)
        path.unlink()
        return new

    def run(self, index=None, expected=None, now=None, grace_days=30, overlap=None, first=None, limit=None):
        """index: {take: info}; expected(record_id, side) -> seconds | None; overlap(record_id) -> bool | None;
        first(record_id, side, manifest) -> first song index | None; limit(record_id, side) -> most seconds of music
        a take of that side may hold | None (no check). An overlong take is not filed: it stays in (or goes back to)
        incoming with an `overlong` note, unless it is the side's pinned take."""
        import time
        now = time.time() if now is None else now
        index, report = index or {}, {"attributed": 0, "best": 0, "pruned": 0, "waiting": 0, "rejected": 0, "fill": 0,
                                      "overlong": 0}
        report["joined"], report["orphan_chunks"] = self.join_chunks()
        report["spliced"] = self.join_takes(index)
        shorts, report["short"] = self.short_splits(index, expected), 0
        sides = {}
        for path, m in list(self.manifests()):
            if m["audio"].get("chunks"):                 # not all its chunks are here yet: next run
                report["waiting"] += 1
                continue
            info, changed = index.get(m["take"]), {}
            if info:
                changed = {k: info[k] for k in ("status", "record_id", "side", "quality") if k in info and m.get(k) != info[k]}
                m.update(changed)
            if m["status"] == "rejected":            # the identifier threw it out (a false start, noise): so do we
                self._drop_take(path, m, "its play was rejected")
                report["rejected"] += 1
                continue
            where = self.masters / safe(m["record_id"]) / safe(m["side"]) if (
                m["status"] in KEEPABLE and m.get("record_id") and m.get("side")) else None
            note = None
            if where and limit and read_pin(where) != m["take"]:
                note = overlong(m, limit(m["record_id"], m["side"]))
                if note:
                    where = None
                    report["overlong"] += 1
            if m.get("overlong") != note:
                m["overlong"] = note
                changed = {**changed, "overlong": note}
            short = shorts.get(m["take"])
            if short and where and read_pin(where) == m["take"]:
                short = None                                     # filed by hand however much is missing
            if short:
                where = None
                report["short"] += 1
            if m.get("short") != short:
                m["short"] = short
                changed = {**changed, "short": short}
            if where and path.parent != where:
                path = self._move(path, m, where)
                report["attributed"] += 1
            elif not where and path.parent != self.root / "incoming":
                m["kept"] = None                 # un-attributed or re-labelled as not keepable: back to incoming, kept
                path = self._move(path, m, self.root / "incoming")
            elif changed:
                self._save(path, m)
            if where:
                sides.setdefault((m["record_id"], m["side"]), []).append((path, m))
            else:
                report["waiting"] += 1
        for (rid, side), takes in sides.items():
            exp = expected(rid, side) if expected else None
            longest = max((x[1].get("trim") or {"end_s": x[1]["audio"]["seconds"], "start_s": 0})["end_s"]
                          - (x[1].get("trim") or {"start_s": 0})["start_s"] for x in takes)
            ranked = sorted(takes, key=lambda x: score(x[1], exp, longest), reverse=True)
            pin = read_pin(ranked[0][0].parent)
            ranked.sort(key=lambda x: x[1]["take"] != pin)           # stable: a pinned take first, the rest as scored
            ov = overlap(rid) if overlap else None
            need = None                                  # first song the kept takes so far hold
            for i, (path, m) in enumerate(ranked):
                f = first(rid, side, m) if first else None
                if i == 0:
                    kept, need = "best", f
                elif need and (f or 0) < need:           # may start earlier than everything kept: songs nobody else has
                    kept, need = "fill", f
                    report["fill"] += 1
                else:
                    kept = "spare"
                if kept == "spare" and m["recorded"]["end"] < now - grace_days * 86400:
                    self._drop_take(path, m, f"spare, over {grace_days:g} days old")
                    report["pruned"] += 1
                    continue
                if m.get("kept") != kept or m.get("overlap") != ov:
                    m["kept"], m["overlap"] = kept, ov
                    self._save(path, m)
            report["best"] += 1
        self.log(f"archive keeper: {report['best']} side(s) with a best take, {report['attributed']} newly attributed, "
                 f"{report['waiting']} waiting for their record, {report['pruned']} spare take(s) pruned, "
                 f"{report['fill']} kept for songs the best take lacks, "
                 f"{report['rejected']} rejected take(s) deleted, "
                 f"{report['overlong']} too long for their side (not filed), "
                 f"{report['spliced']} spliced onto the take before (one side, several plays), "
                 f"{report['short']} incomplete split side(s) left in incoming")
        return report


def side_of(position):
    """'A1' -> 'A', 'B' -> 'B', 'ONE 2' -> 'ONE'; letterless positions ('7', '2-3') have no side."""
    m = re.match(r"^([A-Z]+)(?: ?[0-9]{1,2})?$", position or "")
    return m.group(1) if m else None


def side_lengths(catalog):
    """{(record id, side): seconds} from catalog.json, for sides whose every track has a published length."""
    out, bad = {}, set()
    for a in catalog.get("albums", []):
        for t in a.get("tracks", []):
            s = side_of(t.get("n"))
            if not s:
                continue
            k = (a["id"], s)
            if t.get("len") is None:
                bad.add(k)
            else:
                out[k] = out.get(k, 0.0) + t["len"]
    return {k: v for k, v in out.items() if k not in bad}


def index_version(url, known=None):
    """The take index's version from its provider: If-None-Match with the one we have, so an unchanged index is a 304
    and nothing is sent. A provider without versions: a hash of its takes (not its `generated` time)."""
    import hashlib
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, headers={"If-None-Match": f'"{known}"'} if known else {})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            doc = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 304 and known:
            return known
        raise
    return doc.get("version") or hashlib.sha1(json.dumps(doc.get("takes"), sort_keys=True).encode()).hexdigest()


def signature(root, index=None, known=None):
    """What a keeper run depends on that changes when a take arrives or the identifier learns something: incoming/
    (names + sizes), the index (its version from the store, or the file's size + mtime) and the masters chosen by hand
    (pin files + mtime). Cheap: directory listings and a 304, no audio read. `known`: the index version last seen."""
    inc = Path(root) / "incoming"
    entries = sorted([e.name, e.stat().st_size] for e in inc.iterdir() if not e.name.startswith(".")) if inc.is_dir() else []
    idx = None
    if index and str(index).startswith(("http://", "https://")):
        try:                                 # the store's answer (decision 81)
            idx = index_version(str(index), known)
        except (OSError, ValueError):
            idx = "unreachable"              # the store is down: a run would change nothing it doesn't know
    elif index and Path(index).exists():
        st = Path(index).stat()
        idx = [st.st_size, round(st.st_mtime, 3)]
    pins = sorted([str(q.relative_to(root)), round(q.stat().st_mtime, 3)] for q in Path(root).glob("masters/*/*/pin.json"))
    return {"incoming": entries, "index": idx, "pins": pins}


def gate(root, index, state, every=3600, now=None):
    """Should a keeper run happen now? Yes when signature() changed since the last yes, or `every` seconds passed
    (pruning, catalog changes). Records the yes. -> (bool, why). The unit runs this as ExecCondition, often."""
    now = time.time() if now is None else now
    state = Path(state)
    try:
        last = json.loads(state.read_text())
    except (OSError, ValueError):
        last = {}
    known = (last.get("sig") or {}).get("index")
    sig = signature(root, index, known if isinstance(known, str) and known != "unreachable" else None)
    if last.get("sig") == sig and now - last.get("at", 0) < every:
        return False, "nothing new"
    why = "first run" if not last else "changed" if last.get("sig") != sig else f"{every / 60:.0f} min since the last run"
    state.parent.mkdir(parents=True, exist_ok=True)
    tmp = state.with_suffix(".tmp")
    tmp.write_text(json.dumps({"sig": sig, "at": now}))
    os.replace(tmp, state)
    return True, why


def settle(root, index, state):
    """After a run (decision 104): record what the run itself moved (incoming/, pins) as already seen, so the next
    gate doesn't run again for it. Not when the index changed meanwhile: that is news the run may not have used."""
    state = Path(state)
    try:
        last = json.loads(state.read_text())
    except (OSError, ValueError):
        return False
    old = last.get("sig") or {}
    known = old.get("index")
    sig = signature(root, index, known if isinstance(known, str) and known != "unreachable" else None)
    if sig["index"] != known:
        return False
    tmp = state.with_suffix(".tmp")
    tmp.write_text(json.dumps({"sig": sig, "at": last.get("at")}))
    os.replace(tmp, state)
    return True


def _load(src):
    if src.startswith(("http://", "https://")):
        import urllib.request
        with urllib.request.urlopen(src, timeout=30) as r:
            return json.load(r)
    return json.loads(Path(src).read_text())


def side_limits(catalog, lengths=None):
    """limit(record_id, side) for Keeper.run: SLACK over the side's catalog length, else the record's format cap."""
    lengths = side_lengths(catalog) if lengths is None else lengths
    kinds = {a["id"]: a.get("kind") for a in catalog.get("albums", [])}

    def limit(rid, side):
        exp = lengths.get((rid, side))
        if exp:
            return SLACK[0] * exp + SLACK[1]
        return FORMAT_CAP_S.get(kinds.get(rid), SIDE_CAP_S)
    return limit


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="python -m needlestack.archive.keeper", description=__doc__.splitlines()[0])
    ap.add_argument("--root", required=True, help="archive root (holds incoming/ and masters/)")
    ap.add_argument("--index", help="take index JSON (archive_index contract), path or URL")
    ap.add_argument("--catalog", help="catalog.json, path or URL: expected side lengths")
    ap.add_argument("--grace-days", type=float, default=30)
    ap.add_argument("--gate", metavar="STATE", help="don't run: exit 0 if a run is due (incoming/ or the index changed, "
                    "or --every passed), else 1 - for a frequent timer's ExecCondition")
    ap.add_argument("--every", type=float, default=3600, help="with --gate: run at least this often (seconds)")
    ap.add_argument("--init", action="store_true", help="make a new archive in --root (an existing folder): masters/ "
                    "and incoming/, then stop. Without it a root with no masters/ is refused (a share not mounted?)")
    a = ap.parse_args(argv)
    if a.init:
        print(f"archive keeper: {'made a new archive in' if init(a.root) else 'already an archive:'} {a.root}")
        return
    if a.gate:
        go, why = gate(a.root, a.index, a.gate, every=a.every)
        if go:
            print(f"archive keeper: running ({why})")
        raise SystemExit(0 if go else 1)
    keep(a.root, a.index, a.catalog, a.grace_days)


def keep(root, index=None, catalog=None, grace_days=30, log=print):
    """One keeper run under the lock (the CLI's and the archive component's, decision 104) -> Keeper.run's report.
    index / catalog: path or URL, or None."""
    import needlestack.contracts as vc
    require(root)                            # before the lock file: an unmounted share gets nothing written to it
    idx = None
    if index:
        try:
            doc = _load(index)
            vc.validate("archive_index", doc)
            idx = doc["takes"]
        except FileNotFoundError:
            log(f"archive keeper: no index at {index} yet")
    cat = _load(catalog) if catalog else {}
    lengths = side_lengths(cat)
    with lock(root):
        return Keeper(root, validate=lambda m: vc.validate("archive", m), log=log).run(
            index=idx, expected=lambda r, s: lengths.get((r, s)), grace_days=grace_days, first=first_song(cat),
            limit=side_limits(cat, lengths) if cat else None)


def first_song(catalog):
    """first(record_id, side, manifest) for Keeper.run: where the take starts among the side's songs. A Shazam mark
    near the take start says so directly; otherwise the export's length prediction (decision 52) without the audio.
    None when the songs can't be placed."""
    from needlestack.archive import split
    albums = {x["id"]: x for x in catalog.get("albums", [])}

    def first(rid, side, m):
        a = albums.get(rid)
        if a is None:
            return None
        tracks = split.side_tracks(a, side)
        if len(tracks) < 2:
            return None
        o = split.opener(m, tracks)
        if o is not None:
            return o
        try:
            return split.predict(m, tracks)["first"]
        except ValueError:
            return None
    return first


if __name__ == "__main__":
    main()
