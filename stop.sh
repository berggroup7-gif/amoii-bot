#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
PIDFILE="$ROOT/bot.pid"
if [[ -f "$PIDFILE" ]]; then
  SPID="$(cat "$PIDFILE" 2>/dev/null || true)"
  if [[ -n "${SPID:-}" ]]; then
    pkill -P "$SPID" 2>/dev/null || true
    kill "$SPID" 2>/dev/null || true
  fi
  rm -f "$PIDFILE"
fi
pkill -f "$ROOT/.venv/bin/python -u $ROOT/bot.py" 2>/dev/null || true
echo "Dihentikan."
