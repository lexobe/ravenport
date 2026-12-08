#!/bin/sh
# Rebuild vectors.json from the spec-only implementation and run the tests. Usage: experiments/blind/run.sh [--write]
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv 2>/dev/null || {
    rm -rf .venv
    python3 -m venv --without-pip .venv
    curl -sS https://bootstrap.pypa.io/get-pip.py | .venv/bin/python - -q
  }
fi
.venv/bin/python -m pip install -q -r requirements.txt
[ "$1" = "--write" ] && .venv/bin/python gen_vectors.py
.venv/bin/python -m pytest -q tests
