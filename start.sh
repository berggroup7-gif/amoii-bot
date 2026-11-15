#!/usr/bin/env bash
# Supervisor: run bot with auto-restart. Token from env only — never echoed.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
LOG="$ROOT/bot.log"
PIDFILE="$ROOT/bot.pid"
PYTHON="$ROOT/.venv/bin/python"
export PATH="$ROOT/bin:$PATH"

if [[ -z "${TELEGRAM_EXTRACT_BOT_TOKEN:-}" ]]; then
  echo "TELEGRAM_EXTRACT_BOT_TOKEN tidak ditetapkan." >&2
  exit 1
fi

if [[ ! -x "$PYTHON" ]]; then
  echo "Venv tidak dijumpai. Jalankan: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
  exit 1
fi

# Local Bot API mode: settings in local-api.env (no secrets). Remove that file to revert to cloud.
if [[ -f "$ROOT/local-api.env" ]]; then
  set -a; . "$ROOT/local-api.env"; set +a
  export TELEGRAM_BOT_API_DATA_DIR
  "$ROOT/scripts/tgapi-supervisor.sh" start || true
  for _ in $(seq 1 20); do
    curl -s -o /dev/null "http://127.0.0.1:8081/" && break; sleep 1
  done
fi

# If already running, exit
if [[ -f "$PIDFILE" ]]; then
  old="$(cat "$PIDFILE" 2>/dev/null || true)"
  if [[ -n "$old" ]] && kill -0 "$old" 2>/dev/null; then
    echo "Sudah berjalan (PID $old)"
    exit 0
  fi
fi

# Pass through optional local Bot API / limit env vars (never echo secrets)
# TELEGRAM_API_BASE_URL, TELEGRAM_API_BASE_FILE_URL
# MAX_DOWNLOAD_MB, MAX_UPLOAD_MB, SPLIT_PART_MB

nohup bash -c '
  ROOT="'"$ROOT"'"
  LOG="'"$LOG"'"
  PIDFILE="'"$PIDFILE"'"
  PYTHON="'"$PYTHON"'"
  export PATH="$ROOT/bin:$PATH"
  export TELEGRAM_EXTRACT_BOT_TOKEN
  export TELEGRAM_API_BASE_URL="${TELEGRAM_API_BASE_URL:-}"
  export TELEGRAM_API_BASE_FILE_URL="${TELEGRAM_API_BASE_FILE_URL:-}"
  export MAX_DOWNLOAD_MB="${MAX_DOWNLOAD_MB:-}"
  export MAX_UPLOAD_MB="${MAX_UPLOAD_MB:-}"
  export SPLIT_PART_MB="${SPLIT_PART_MB:-}"
  export TELEGRAM_BOT_API_DATA_DIR="${TELEGRAM_BOT_API_DATA_DIR:-}"
  echo $$ > "$PIDFILE"
  while true; do
    echo "$(date -Iseconds) starting bot" >> "$LOG"
    "$PYTHON" -u "$ROOT/bot.py" >> "$LOG" 2>&1 || true
    code=$?
    echo "$(date -Iseconds) bot exited code=$code; restart in 5s" >> "$LOG"
    sleep 5
  done
' >> "$LOG" 2>&1 &

echo "Supervisor dimulakan. Log: $LOG"
sleep 1
if [[ -f "$PIDFILE" ]]; then
  echo "PID $(cat "$PIDFILE")"
fi
