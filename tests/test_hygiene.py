"""Repo hygiene: nothing site-specific in the public tree.

Common components (Home Assistant, Tailscale Funnel, Fastly, Loki, MQTT...) are fine by name;
local details are not. Private words live OUTSIDE the repo, one per line, in
~/.config/needlestack/private-words (or $NEEDLESTACK_PRIVATE_WORDS) - the test skips that part if absent."""
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PRIVATE_IP = re.compile(r"\b(10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3})\b")


SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", "golden"}


def tracked():
    """Every file in the working tree (not just git-tracked: untracked files get published too)."""
    files = [p for p in ROOT.rglob("*") if p.is_file() and not SKIP_DIRS & set(p.relative_to(ROOT).parts)
             and not p.name.endswith(".egg-info") and not any(x.endswith(".egg-info") for x in p.parts)
             and p.name != "LICENSE"]
    assert len(files) > 20, "hygiene scan found almost nothing - wrong root?"
    return files


def text(p):
    try:
        return p.read_text()
    except UnicodeDecodeError:
        return ""


def test_no_private_addresses():
    hits = [(p.name, m.group()) for p in tracked() for m in PRIVATE_IP.finditer(text(p))]
    assert not hits, hits


def test_no_private_words():
    f = Path(os.environ.get("NEEDLESTACK_PRIVATE_WORDS", Path.home() / ".config" / "needlestack" / "private-words"))
    if not f.exists():
        pytest.skip(f"no {f}")
    words = [w.strip() for w in f.read_text().splitlines() if w.strip() and not w.startswith("#")]
    pat = re.compile(r"\b(" + "|".join(map(re.escape, words)) + r")\b", re.I)
    hits = sorted({(p.relative_to(ROOT).as_posix(), m.group()) for p in tracked() for m in pat.finditer(text(p))})
    assert not hits, hits


def test_ci_workflows_agree():
    """GitHub and Forgejo run the same steps (tools/ci.sh); only the runner label may differ."""
    gh = (ROOT / ".github/workflows/test.yml").read_text()
    fj = (ROOT / ".forgejo/workflows/test.yml").read_text()
    norm = lambda s: re.sub(r"runs-on:.*", "runs-on: X", s)
    assert norm(gh) == norm(fj) and "tools/ci.sh" in gh
