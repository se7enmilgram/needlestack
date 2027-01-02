import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

import os

import pytest


@pytest.fixture(autouse=True)
def _setup_tests_write_only_under_tmp(request, tmp_path_factory):
    """A setup test runs in an empty directory of its own and must leave it empty, and the repo root as it was: a path
    left relative ({data}/olaf before {data} was expanded) once built Olaf into the checkout and got committed."""
    if not request.module.__name__.rsplit(".", 1)[-1].startswith("test_setup"):
        yield
        return
    cwd = tmp_path_factory.mktemp("cwd")
    before = set(os.listdir(ROOT))
    old = os.getcwd()
    os.chdir(cwd)
    try:
        yield
    finally:
        os.chdir(old)
    stray = sorted(os.listdir(cwd))
    new = sorted(set(os.listdir(ROOT)) - before)
    assert not stray, f"a setup test wrote into the directory it ran in (a relative path): {stray}"
    assert not new, f"a setup test wrote into the repo: {new}"
