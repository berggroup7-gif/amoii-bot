#!/usr/bin/env bash
# Run local telegram-bot-api (--local) on 127.0.0.1:8081 with auto-restart.
# Credentials read from /workspace/.tg_api_amoiibot.env (TG_API_ID, TG_API_HASH); never echoed.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SERVER_DIR="$ROOT/telegram-bot-api-server"
BIN="$SERVER_DIR/bin/telegram-bot-api"
DATA_DIR="$SERVER_DIR/data"
TEMP_DIR="$SERVER_DIR/tmp"
LOG="$SERVER_DIR/server.log"
PIDFILE="$SERVER_DIR/supervisor.pid"
CRED="${TG_API_CRED_FILE:-/workspace/.tg_api_amoiibot.env}"

case "${1:-start}" in
  stop)
    if [[ -f "$PIDFILE" ]]; then
      SPID="$(cat "$PIDFILE")"; pkill -P "$SPID" 2>/dev/null || true; kill "$SPID" 2>/dev/null || true; rm -f "$PIDFILE"
    fi
    pkill -f "telegram-bot-api.real" 2>/dev/null || true
    echo "telegram-bot-api dihentikan."; exit 0 ;;
  status)
    if [[ -f "$PIDFILE" ]] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then echo "berjalan (supervisor PID $(cat "$PIDFILE"))"; else echo "tidak berjalan"; fi
    exit 0 ;;
esac

[[ -x "$BIN" ]] || { echo "Binary tiada: $BIN" >&2; exit 1; }
[[ -r "$CRED" ]] || { echo "Fail kredensial tiada: $CRED" >&2; exit 1; }
if [[ -f "$PIDFILE" ]] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
  echo "Sudah berjalan (PID $(cat "$PIDFILE"))"; exit 0
fi
mkdir -p "$DATA_DIR" "$TEMP_DIR"

nohup bash -c '
  set -a; . "'"$CRED"'"; set +a
  echo $$ > "'"$PIDFILE"'"
  while true; do
    echo "$(date -Iseconds) starting telegram-bot-api" >> "'"$LOG"'"
    TELEGRAM_API_ID="$TG_API_ID" TELEGRAM_API_HASH="$TG_API_HASH" "'"$BIN"'" \
      --local --http-ip-address=127.0.0.1 --http-port=8081 \
      --dir="'"$DATA_DIR"'" --temp-dir="'"$TEMP_DIR"'" \
      --log="'"$SERVER_DIR"'/tdlib.log" --verbosity=1 >> "'"$LOG"'" 2>&1 || true
    echo "$(date -Iseconds) telegram-bot-api exited; restart in 5s" >> "'"$LOG"'"
    sleep 5
  done
' >/dev/null 2>&1 &
sleep 1
echo "telegram-bot-api supervisor dimulakan (PID $(cat "$PIDFILE" 2>/dev/null || echo ?))"
