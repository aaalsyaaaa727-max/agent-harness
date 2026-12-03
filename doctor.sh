#!/usr/bin/env bash
set -euo pipefail
TARGET_HOME="${1:-$HOME}"
AP_DIR="$TARGET_HOME/workspace/agent-phase1"
PY_BIN="python3"
if [[ -x "$AP_DIR/.venv/bin/python" ]]; then
  PY_BIN="$AP_DIR/.venv/bin/python"
fi
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERIFY_PY="$SCRIPT_DIR/scripts/verify_install.py"
[[ -f "$VERIFY_PY" ]] || VERIFY_PY="$AP_DIR/verify_install.py"
exec "$PY_BIN" "$VERIFY_PY" "$TARGET_HOME" "$PY_BIN"
