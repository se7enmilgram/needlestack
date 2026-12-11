"""One-off helper: seed contracts/examples/event/ from the scaffold evening (first event of each
type, plus named variants). Fixtures are committed and reviewed by hand afterwards; rerunning
overwrites only the generated names."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from needlestack.testkit import scenario  # noqa: E402

out = ROOT / "contracts" / "examples" / "event"
out.mkdir(parents=True, exist_ok=True)
seen = {}
for i, e in enumerate(scenario.evening(), 1):
    ev = {"v": 1, "seq": i, **{k: e[k] for k in ("ts", "type", "source", "data")}}
    name = e["type"]
    if name == "track.identified":
        name += "." + e["data"]["method"]
    if name == "play.started" and "announced" in e["data"]:
        name += ".announced"
    if name == "party.changed":
        name += ".on" if e["data"]["active"] else ".off"
    if name in seen:
        continue
    seen[name] = ev
    (out / f"{name}.json").write_text(json.dumps(ev, indent=1, ensure_ascii=False) + "\n")
print(len(seen), "fixtures:", ", ".join(sorted(seen)))
