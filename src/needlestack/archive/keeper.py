"""Keep each side's best take (decision 48). Layout under the archive root:

    incoming/take-N.{flac,json}               uploaded, not yet known which record/side
    masters/<record>/<side>/take-N.{flac,json} attributed; one per side has kept = "best", the rest "spare"

`index` = what the identifier knows now about each take ({take: {status, record_id, side, quality}}): takes
recorded before their record was in the catalog get attributed later. Spare takes are deleted `grace_days` after
they were recorded; best takes and unattributed takes never are. Records are never pruned."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

KEEPABLE = {"labelled", "provisional"}


def safe(s):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s)


def score(m, expected_s=None, longest_s=None):
    """Higher is better: unclipped, then complete (vs the catalog's side length, else the longest take),
    then fingerprint quality, then the lower noise floor, then the newer recording."""
    t = m.get("trim") or {"start_s": 0, "end_s": m["audio"]["seconds"]}
    dur = t["end_s"] - t["start_s"]
    ref = expected_s or longest_s or dur or 1
    complete = max(0.0, 1 - abs(dur - ref) / ref) if expected_s else min(1.0, dur / ref)
    return (m["levels"]["clipped"] <= 4, complete >= 0.97, round(complete, 3), m.get("quality") or 0,
            -m["levels"]["floor_db"], m["recorded"]["start"])


class Keeper:
    def __init__(self, root, validate=None, log=print):
        self.root = Path(root)
        self.incoming, self.masters = self.root / "incoming", self.root / "masters"
        for d in (self.incoming, self.masters):
            d.mkdir(parents=True, exist_ok=True)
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

    def _move(self, path, m, dest_dir):
        dest_dir.mkdir(parents=True, exist_ok=True)
        flac = path.with_name(m["audio"]["file"])
        os.replace(flac, dest_dir / flac.name)
        new = dest_dir / path.name
        self._save(new, m)
        path.unlink()
        return new

    def run(self, index=None, expected=None, now=None, grace_days=30, overlap=None):
        """index: {take: info}; expected(record_id, side) -> seconds | None; overlap(record_id) -> bool | None."""
        import time
        now = time.time() if now is None else now
        index, report = index or {}, {"attributed": 0, "best": 0, "pruned": 0, "waiting": 0}
        sides = {}
        for path, m in list(self.manifests()):
            info = index.get(m["take"])
            if info:
                changed = {k: info[k] for k in ("status", "record_id", "side", "quality") if k in info and m.get(k) != info[k]}
                m.update(changed)
            where = self.masters / safe(m["record_id"]) / safe(m["side"]) if (
                m["status"] in KEEPABLE and m.get("record_id") and m.get("side")) else None
            if where and path.parent != where:
                path = self._move(path, m, where)
                report["attributed"] += 1
            elif info and changed:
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
            ov = overlap(rid) if overlap else None
            for i, (path, m) in enumerate(ranked):
                kept = "best" if i == 0 else "spare"
                if kept == "spare" and m["recorded"]["end"] < now - grace_days * 86400:
                    path.with_name(m["audio"]["file"]).unlink(missing_ok=True)
                    path.unlink()
                    report["pruned"] += 1
                    continue
                if m.get("kept") != kept or m.get("overlap") != ov:
                    m["kept"], m["overlap"] = kept, ov
                    self._save(path, m)
            report["best"] += 1
        self.log(f"archive keeper: {report['best']} side(s) with a best take, {report['attributed']} newly attributed, "
                 f"{report['waiting']} waiting for their record, {report['pruned']} spare take(s) pruned")
        return report
