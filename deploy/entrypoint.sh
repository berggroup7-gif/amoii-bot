#!/usr/bin/env bash
# Container entrypoint: local Bot API server + Amoii bot. Secrets come from env; never echoed.
set -uo pipefail
: "${TELEGRAM_EXTRACT_BOT_TOKEN:?missing}" "${TELEGRAM_API_ID:?missing}" "${TELEGRAM_API_HASH:?missing}"
STATE="${AMOII_STATE_DIR:-/data}"
mkdir -p "$STATE" /tmp/tgapi-data /tmp/tgapi-tmp
export AMOII_ACCESS_FILE="$STATE/access.json" AMOII_BATCH_FILE="$STATE/batches.json"
if [[ ! -s "$AMOII_ACCESS_FILE" && -n "${ACCESS_JSON_B64:-}" ]]; then
  echo "$ACCESS_JSON_B64" | base64 -d > "$AMOII_ACCESS_FILE" && chmod 600 "$AMOII_ACCESS_FILE"
  echo "access.json seeded"
fi
if [[ ! -s "$AMOII_BATCH_FILE" && -n "${BATCHES_JSON_B64:-}" ]]; then
  echo "$BATCHES_JSON_B64" | base64 -d > "$AMOII_BATCH_FILE" && echo "batches.json seeded"
fi
unset ACCESS_JSON_B64 BATCHES_JSON_B64
export TELEGRAM_API_BASE_URL=http://127.0.0.1:8081
export TELEGRAM_BOT_API_DATA_DIR=/tmp/tgapi-data
export MAX_DOWNLOAD_MB="${MAX_DOWNLOAD_MB:-0}" MAX_UPLOAD_MB="${MAX_UPLOAD_MB:-2000}" SPLIT_PART_MB="${SPLIT_PART_MB:-1900}"
export PATH="/app/bin:$PATH"

# Restore an already-authorised Bot API session (avoids a fresh bot login on every cold start).
if [[ -n "${TGAPI_SESSION_B64:-}" ]]; then
  if echo "$TGAPI_SESSION_B64" | base64 -d | tar -xz -C /tmp/tgapi-data 2>/dev/null && [[ -d /tmp/tgapi-data/BOTDIR ]]; then
    mv /tmp/tgapi-data/BOTDIR "/tmp/tgapi-data/$TELEGRAM_EXTRACT_BOT_TOKEN"
    echo "Bot API session restored"
  else
    echo "Bot API session restore failed; fresh login"
  fi
fi
unset TGAPI_SESSION_B64
rm -f /tmp/tgapi.stop

tgapi() {
  while [[ ! -f /tmp/tgapi.stop ]]; do
    /opt/tgapi/lib/ld-musl-x86_64.so.1 --library-path /opt/tgapi/lib:/opt/tgapi/usrlib /opt/tgapi/telegram-bot-api \
      --local --http-ip-address=127.0.0.1 --http-port=8081 \
      --dir=/tmp/tgapi-data --temp-dir=/tmp/tgapi-tmp --verbosity=1
    echo "telegram-bot-api exited ($?)"; [[ -f /tmp/tgapi.stop ]] && break; sleep 5
  done
}
tgapi &
for _ in $(seq 1 30); do curl -s -o /dev/null http://127.0.0.1:8081/ && break; sleep 1; done
echo "local Bot API up"
while true; do
  python -u /app/bot.py
  echo "bot exited ($?); restart in 5s"; sleep 5
done
