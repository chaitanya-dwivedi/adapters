#!/usr/bin/env bash
# Symmetric upstream AndroidWorld T3A parity runner.
# Runs upstream android_world T3A against the exact same 35-task --split parity list
# and fixed seeds from src/androidworld/tasks.json.
#
# Usage:
#   ./original_parity_runner/run_parity.sh [--dry-run] [extra args passed to run_parity.py]
#
# Env overrides:
#   ANDROIDWORLD_PARITY_MODEL   Pinned dated model ID (required unless --model passed)
#   ANDROIDWORLD_PARITY_SPLIT   parity (default) or full
#   ANDROID_WORLD_PATH          Path to upstream android_world checkout (or pass --aw-path)
#   OPENAI_BASE_URL / OPENAI_API_KEY
#   ANTHROPIC_BASE_URL / ANTHROPIC_API_KEY
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SPLIT="${ANDROIDWORLD_PARITY_SPLIT:-parity}"
MODEL="${ANDROIDWORLD_PARITY_MODEL:-}"

ARGS=(--split "$SPLIT")
if [[ -n "$MODEL" ]]; then
  ARGS+=(--model "$MODEL")
fi
ARGS+=("$@")

exec python3 "$SCRIPT_DIR/run_parity.py" "${ARGS[@]}"
