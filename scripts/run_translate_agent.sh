#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <pdf_path> [out_dir] [base_url] [model]"
  exit 2
fi

PDF_PATH="$1"
OUT_DIR="${2:-}"
BASE_URL="${3:-http://127.0.0.1:5000/v1}"
MODEL="${4:-auto}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

if [[ ! -f "$PDF_PATH" ]]; then
  echo "[run_translate_agent] PDF not found: $PDF_PATH"
  exit 2
fi

if [[ -z "$OUT_DIR" ]]; then
  STEM="$(basename "$PDF_PATH")"
  STEM="${STEM%.*}"
  SAFE="$(echo "$STEM" | sed 's/[^a-zA-Z0-9_-]/_/g' | sed 's/^_\\+//; s/_\\+$//' | tr '[:upper:]' '[:lower:]')"
  [[ -n "$SAFE" ]] || SAFE="paper"
  OUT_DIR="$REPO_ROOT/artifacts/agent_${SAFE}"
fi
mkdir -p "$OUT_DIR"

JSON_REPORT="$OUT_DIR/run_report.json"

echo "[run_translate_agent] repo: $REPO_ROOT"
echo "[run_translate_agent] pdf:  $PDF_PATH"
echo "[run_translate_agent] out:  $OUT_DIR"
echo "[run_translate_agent] base_url: $BASE_URL"

cd "$REPO_ROOT"
python -m app.debug_tools.local_translate_runner \
  "$PDF_PATH" \
  --out-dir "$OUT_DIR" \
  --base-url "$BASE_URL" \
  --model "$MODEL" \
  --json-report "$JSON_REPORT"
