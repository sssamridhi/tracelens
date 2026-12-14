#!/usr/bin/env bash
# One-shot setup for a new macOS/Linux machine: virtualenv, dependencies, embedded test PostgreSQL,
# full test run. Safe to re-run. Usage: bash scripts/setup.sh
set -euo pipefail
cd "$(dirname "$0")/.."

python=""
for candidate in python3.12 python3.11 python3.10 python3 python; do
  if command -v "$candidate" >/dev/null 2>&1; then python="$candidate"; break; fi
done
[[ -n "$python" ]] || { echo "Python 3.10+ is required and was not found on PATH" >&2; exit 1; }
version="$("$python" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
"$python" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
  || { echo "Python $version found; 3.10 or newer is required" >&2; exit 1; }
echo "Using Python $version ($(command -v "$python"))"

if [[ ! -d .venv ]]; then
  "$python" -m venv .venv
  echo "Created .venv"
fi
venv_python=".venv/bin/python"

"$venv_python" -m pip install --upgrade pip --quiet
"$venv_python" -m pip install -e ".[dev,localdb]" --quiet
echo "Installed tracelens with dev + localdb extras"

if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "Created .env from .env.example (edit TRACELENS_DATABASE_URL if you run the API locally)"
fi

echo "Running lint, type-check and the full test suite (the first run starts an embedded PostgreSQL)..."
"$venv_python" -m ruff check .
"$venv_python" -m ruff format --check .
"$venv_python" -m mypy
"$venv_python" -m pytest -q

echo
echo "Ready. Activate with:  . .venv/bin/activate"
echo "Then e.g.:  uvicorn tracelens.main:app --reload   (needs a PostgreSQL in .env)"
echo "Or with Docker:  docker compose up --build"
