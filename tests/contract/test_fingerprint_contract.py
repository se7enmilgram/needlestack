"""The fingerprinting boundary: engine-agnostic properties + 'this audio produced these prints'.

ENGINES holds the (t, hash) engines (the toy one); Olaf yields raw prints and is checked where it is built
(test_identifier_live.py, NEEDLESTACK_OLAF_DIR). The
golden file records, per engine, the prints each synthetic spec produced."""
import json
from pathlib import Path

import pytest

from needlestack.testkit import fingerprint as fpk
from needlestack.testkit import synth

GOLDEN = Path(__file__).resolve().parents[1] / "golden"
ENGINES = [fpk.ToyFingerprinter()]
SPECS = {
    "song1-clean": synth.Side([synth.Song(1, 8)], play_seed=1),
    "song1-other-play": synth.Side([synth.Song(1, 8)], play_seed=2),
    "song2-quiet-intro": synth.Side([synth.Song(2, 8, intro_s=3)], play_seed=1),
    "runout": synth.Side([synth.RunOut(8)], play_seed=1),
}


@pytest.mark.parametrize("engine", ENGINES, ids=lambda e: e.name)
@pytest.mark.parametrize("prop", ["deterministic", "repeatable", "discriminative", "quiet_on_noise", "timed"])
def test_property(engine, prop):
    value, limit, ok = fpk.check_properties(engine)[prop]
    assert ok, f"{engine.name}: {prop} = {value:.3f} (limit {limit})"


def jaccard(a, b):
    a, b = set(map(tuple, a)), set(map(tuple, b))
    return 1.0 if not (a or b) else len(a & b) / len(a | b)


@pytest.mark.parametrize("engine", ENGINES, ids=lambda e: e.name)
@pytest.mark.parametrize("spec", list(SPECS))
def test_golden_prints(engine, spec):
    """Same synthetic audio -> same prints as recorded. Tolerates float noise across CPUs
    (Jaccard >= 0.97), catches real changes to the generator or the engine."""
    path = GOLDEN / f"prints-{engine.name}.json"
    golden = json.loads(path.read_text())
    pcm, _ = synth.render(SPECS[spec], engine.sample_rate)
    got = [[round(t, 3), h] for t, h in engine.prints(pcm)]
    assert jaccard(got, golden[spec]) >= 0.97, f"{path.name}: regenerate with tools/regen_golden.py only if the change is intended"
