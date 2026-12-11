"""tools/conformance.py against local fixture files (no network)."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "contracts" / "examples"


def run(tmp_path, checks, *extra):
    t = tmp_path / "targets.toml"
    t.write_text(checks)
    return subprocess.run([sys.executable, str(ROOT / "tools" / "conformance.py"), str(t), *extra],
                          capture_output=True, text=True)


def doc(name, schema, path, extra=""):
    return f'[[check]]\nname = "{name}"\nkind = "document"\nschema = "{schema}"\npath = "{path}"\n{extra}'


def test_passes_on_valid_documents_and_config(tmp_path):
    r = run(tmp_path, doc("catalog", "catalog", EX / "catalog" / "small.json") + doc("now", "now", EX / "now" / "party.json"),
            "--config", str(ROOT / "needlestack.example.toml"))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "3/3 passed" in r.stdout


def test_legacy_now_needs_allow_missing(tmp_path):
    legacy = EX / "now" / "invalid" / "legacy-without-v-seq.json"
    assert run(tmp_path, doc("now", "now", legacy)).returncode == 1
    r = run(tmp_path, doc("now", "now", legacy, 'allow_missing = ["v", "seq"]\n'))
    assert r.returncode == 0 and "still lacks" in r.stdout


def test_fails_on_invalid_document(tmp_path):
    r = run(tmp_path, doc("c", "catalog", EX / "catalog" / "invalid" / "bad-kind.json"))
    assert r.returncode == 1 and "FAIL" in r.stdout


def test_fails_on_bad_config(tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text('[exposure]\npublic_operations = ["labelPlay"]\n')
    r = run(tmp_path, doc("now", "now", EX / "now" / "idle.json"), "--config", str(bad))
    assert r.returncode == 1 and "FAIL  config" in r.stdout
