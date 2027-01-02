"""Repo hygiene: nothing site-specific in the public tree.

Common components (Home Assistant, Tailscale Funnel, Fastly, Loki, MQTT...) are fine by name;
local details are not. Always checked: private (RFC 1918, CGNAT) addresses, tailnet (*.ts.net) names and email
addresses other than placeholders and noreply. Private words live OUTSIDE the repo, one per line, in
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


EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})")
# Placeholders only: reserved names (RFC 2606/6761), a LAN's own suffixes, and GitHub's noreply addresses.
PLACEHOLDER_DOMAIN = re.compile(r"(^|\.)(example(\.(com|org|net))?|invalid|test|localhost|local|lan)$|(^|\.)noreply\.", re.I)
TAILNET = re.compile(r"\b(?:[\w-]+\.)*([\w-]+)\.ts\.net\b", re.I)
PLACEHOLDER_TAILNET = {"tail", "tail1234", "example"}


def test_no_real_email_addresses():
    """The always-on half of the private-words check: an address in the tree is a placeholder or a noreply."""
    hits = sorted({(p.relative_to(ROOT).as_posix(), m.group()) for p in tracked() for m in EMAIL.finditer(text(p))
                   if not PLACEHOLDER_DOMAIN.search(m.group(1)) and not m.group().lower().startswith("noreply@")})
    assert not hits, hits


def test_no_tailnet_names():
    """A *.ts.net name is a real tailnet (and names the machine): only the documented placeholders."""
    hits = sorted({(p.relative_to(ROOT).as_posix(), m.group()) for p in tracked() for m in TAILNET.finditer(text(p))
                   if m.group(1).lower() not in PLACEHOLDER_TAILNET})
    assert not hits, hits


def test_the_patterns_catch_what_they_are_for():
    dot = "."                                            # built here, so this file doesn't trip its own scan
    assert PRIVATE_IP.search(f"http://192{dot}168.1.20:8080") and PRIVATE_IP.search(f"10{dot}0.3.7")
    assert not PRIVATE_IP.search("8.8.8.8")
    assert [m.group(1) for m in EMAIL.finditer("me@example.org a@b.example x@users.noreply.github.com")] \
        and all(PLACEHOLDER_DOMAIN.search(m.group(1)) for m in EMAIL.finditer("me@example.org a@b.example x@users.noreply.github.com"))
    assert not PLACEHOLDER_DOMAIN.search("gmail.com") and not PLACEHOLDER_DOMAIN.search("examples.com")
    assert TAILNET.search("https://pi.tail1234.ts.net/").group(1) == "tail1234"
    assert TAILNET.search(f"turntable.my-house{dot}ts.net").group(1) == "my-house"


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
