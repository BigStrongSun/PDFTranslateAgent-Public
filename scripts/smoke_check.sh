#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${1:-http://127.0.0.1:5000/v1}"
SKIP_LLM_CHECK="${2:-false}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

if [[ "$SKIP_LLM_CHECK" == "true" ]]; then
  echo "[smoke] skipping LLM endpoint check (--skip-llm-check)"
else
  echo "[smoke] checking LLM endpoint: ${BASE_URL%/}/models"
  curl -fsSL "${BASE_URL%/}/models" >/dev/null
fi

cd "$REPO_ROOT"
if [[ "$SKIP_LLM_CHECK" == "true" ]]; then
  python -m app.debug_tools.diagnose --profile quick --base-url "$BASE_URL" --skip-llm-check
else
  python -m app.debug_tools.diagnose --profile quick --base-url "$BASE_URL"
fi
