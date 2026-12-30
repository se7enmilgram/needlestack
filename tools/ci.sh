#!/bin/sh
# The one CI entry point; GitHub Actions and Forgejo Actions both just run this.
set -eu
python3 -m venv .venv
.venv/bin/pip install -q -e '.[test]'
.venv/bin/pytest -rfEs -n auto    # in parallel, one worker per core (about 15 s on 32 cores; 4 min serially)
