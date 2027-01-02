#!/bin/sh
# The one CI entry point; GitHub Actions and Forgejo Actions both just run this.
set -eu
python3 -m venv .venv
.venv/bin/pip install -q -e '.[test]'
.venv/bin/pytest -rfEs -n auto    # in parallel, one worker per core (about 15 s on 32 cores; 4 min serially)

# The wheel: built, installed into its own venv, and read from outside the clone (tests/test_packaging.py checks
# package-data lists every file the code reads; this checks the build honours it).
rm -rf .venv/dist .venv/wheel
.venv/bin/pip wheel -q --no-deps -w .venv/dist .
python3 -m venv .venv/wheel
.venv/wheel/bin/pip install -q .venv/dist/needlestack-*.whl
repo=$(pwd)
cd "${TMPDIR:-/tmp}"
"$repo/.venv/wheel/bin/needlestack" --version
"$repo/.venv/wheel/bin/python" -c '
import sys, needlestack.contracts as vc, needlestack.setup as st
from needlestack.publisher import service as pub
from pathlib import Path
assert vc.CONTRACTS.resolve().is_relative_to(Path(sys.prefix).resolve()) and not vc.CONTRACTS.is_symlink(), vc.CONTRACTS
vc.load_config(); vc.operations(); st.manifests()
assert pub.page_files(pub.SHIPPED_PAGE)
n = sum(len(vc.examples(k)) + len(vc.examples(k, valid=False)) for k in vc.kinds())
print("wheel: contracts, manifests and page from", vc.CONTRACTS.parent.parent, f"({n} fixtures)")'
