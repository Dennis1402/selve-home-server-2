#!/bin/sh
# Create .venv with everything the checks in CLAUDE.md need, as in the workflow
# "Validate". Does nothing if it is already there. To renew it, delete .venv first.
set -eu
cd "$(dirname "$0")/.."
# The newest version with test helpers, see .github/workflows/validate.yml
version="${1:-2026.10}"
if [ -e .venv/ready ]; then
    echo "Ready: .venv"
    exit 0
fi
export UV_PYTHON="$PWD/.venv/bin/python"
uv venv --quiet --clear --python 3.14 .venv
uv pip install --quiet "homeassistant==$version.*"
constraints=$("$UV_PYTHON" -c "import homeassistant as h; print(h.__path__[0])")/package_constraints.txt
uv pip install --quiet --constraint "$constraints" \
    "homeassistant==$version.*" pytest-homeassistant-custom-component ruff mypy
touch .venv/ready
echo "Ready: .venv"
