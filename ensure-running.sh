#!/usr/bin/env bash
# Auto-start Amoii if not running (box reboot). Token read from owner-only file, never echoed.
ROOT=/workspace/telegram-extract-bot
exec 9>/tmp/amoii-ensure.lock
flock -n 9 || exit 0
cd "$ROOT" || exit 0
[[ -f AUTOSTART_DISABLED && -z "${AMOII_FORCE:-}" ]] && exit 0  # moved to Cloudflare; AMOII_FORCE=1 to revert
if [[ -f bot.pid ]] && kill -0 "$(cat bot.pid 2>/dev/null)" 2>/dev/null; then exit 0; fi
[[ -s /workspace/.tg_token_amoii ]] || exit 0
if [[ ! -x .venv/bin/python ]]; then
  python3 -m venv .venv >>"$ROOT/ensure.log" 2>&1 && .venv/bin/pip install -q -r requirements.txt >>"$ROOT/ensure.log" 2>&1 || exit 0
fi
echo "$(date -Iseconds) auto-start" >> "$ROOT/ensure.log"
TELEGRAM_EXTRACT_BOT_TOKEN="$(cat /workspace/.tg_token_amoii)" ./start.sh 9>&- >>"$ROOT/ensure.log" 2>&1
