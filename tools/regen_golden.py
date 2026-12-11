"""Rewrite tests/golden/prints-<engine>.json. Run only when a generator/engine change is intended,
and say so in the commit message."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from contract.test_fingerprint_contract import ENGINES, SPECS  # noqa: E402
from needlestack.testkit import synth  # noqa: E402

(ROOT / "tests" / "golden").mkdir(exist_ok=True)
for eng in ENGINES:
    out = {}
    for name, spec in SPECS.items():
        pcm, _ = synth.render(spec, eng.sample_rate)
        out[name] = [[round(t, 3), h] for t, h in eng.prints(pcm)]
    p = ROOT / "tests" / "golden" / f"prints-{eng.name}.json"
    p.write_text(json.dumps(out, separators=(",", ":")) + "\n")
    print(p.name, {k: len(v) for k, v in out.items()})
