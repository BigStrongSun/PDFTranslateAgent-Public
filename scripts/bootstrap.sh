#!/usr/bin/env bash
set -euo pipefail

PYTHON_BIN="${1:-python3}"
VENV_DIR="${2:-.venv}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
VENV_PATH="$REPO_ROOT/$VENV_DIR"

echo "[bootstrap] repo:   $REPO_ROOT"
echo "[bootstrap] python: $PYTHON_BIN"
echo "[bootstrap] venv:   $VENV_PATH"

if [[ ! -d "$VENV_PATH" ]]; then
  "$PYTHON_BIN" -m venv "$VENV_PATH"
fi

VENV_PY="$VENV_PATH/bin/python"
if [[ ! -x "$VENV_PY" ]]; then
  echo "[bootstrap] venv python not found: $VENV_PY"
  exit 1
fi

"$VENV_PY" -m pip install --upgrade pip
"$VENV_PY" -m pip install -r "$REPO_ROOT/requirements.txt"

echo "[bootstrap] done."
echo "[bootstrap] test: $VENV_PY -m app.debug_tools.diagnose --profile quick --base-url http://127.0.0.1:5000/v1"
