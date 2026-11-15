#!/usr/bin/env bash
# Build & run a local telegram-bot-api server (raises file limits to ~2 GB upload / large download).
# REQUIRES: TELEGRAM_API_ID and TELEGRAM_API_HASH from https://my.telegram.org
# This script REFUSES to start the server if those are missing — it will only prepare/build.
#
# Usage:
#   export TELEGRAM_API_ID=...
#   export TELEGRAM_API_HASH=...
#   ./scripts/setup-telegram-bot-api.sh          # prepare / status
#   ./scripts/setup-telegram-bot-api.sh build    # build from source
#   ./scripts/setup-telegram-bot-api.sh run      # build (if needed) + run
#
# After the server is up (default http://127.0.0.1:8081):
#   export TELEGRAM_API_BASE_URL=http://127.0.0.1:8081
#   # defaults then become MAX_DOWNLOAD_MB=5120, MAX_UPLOAD_MB=2000
#   ./start.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SERVER_DIR="${TELEGRAM_BOT_API_DIR:-$ROOT/telegram-bot-api-server}"
DATA_DIR="${TELEGRAM_BOT_API_DATA:-$SERVER_DIR/data}"
BIN="$SERVER_DIR/bin/telegram-bot-api"
PORT="${TELEGRAM_BOT_API_PORT:-8081}"
ACTION="${1:-prepare}"

mkdir -p "$SERVER_DIR" "$DATA_DIR"

have_creds() {
  [[ -n "${TELEGRAM_API_ID:-}" && -n "${TELEGRAM_API_HASH:-}" ]]
}

build_from_source() {
  echo "==> Menyediakan sumber telegram-bot-api…"
  if [[ ! -d "$SERVER_DIR/src/.git" ]]; then
    rm -rf "$SERVER_DIR/src"
    git clone --recursive https://github.com/tdlib/telegram-bot-api.git "$SERVER_DIR/src"
  else
    git -C "$SERVER_DIR/src" pull --ff-only || true
    git -C "$SERVER_DIR/src" submodule update --init --recursive || true
  fi

  echo "==> Semak kebergantungan binaan (g++ cmake gperf openssl zlib)…"
  local missing=()
  for c in g++ cmake gperf; do
    command -v "$c" >/dev/null 2>&1 || missing+=("$c")
  done
  if ((${#missing[@]})); then
    echo "Pakej hilang: ${missing[*]}"
    echo "Cuba: sudo apt-get install -y make git zlib1g-dev libssl-dev gperf cmake g++"
    echo "(atau pasang setara). Kemudian jalankan semula skrip ini."
    return 1
  fi

  echo "==> Membina…"
  mkdir -p "$SERVER_DIR/build"
  cd "$SERVER_DIR/build"
  cmake -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$SERVER_DIR" "$SERVER_DIR/src"
  cmake --build . --target install -j"$(nproc 2>/dev/null || echo 2)"
  echo "==> Binary: $BIN"
}

try_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    return 1
  fi
  echo "==> Docker dijumpai — imej aiogram/telegram-bot-api boleh digunakan."
  echo "    Contoh (TIDAK dijalankan automatik tanpa kredensial):"
  echo "    docker run -d --name telegram-bot-api -p ${PORT}:8081 \\"
  echo "      -e TELEGRAM_API_ID -e TELEGRAM_API_HASH \\"
  echo "      -v \"$DATA_DIR\":/var/lib/telegram-bot-api \\"
  echo "      aiogram/telegram-bot-api:latest --local"
  return 0
}

prepare() {
  if [[ -x "$BIN" ]]; then
    echo "Binary sedia: $BIN"
  else
    if try_docker; then
      echo "Guna Docker (lihat arahan di atas) ATAU bina dari sumber."
    fi
    echo "Binary belum wujud. Untuk bina dari sumber:"
    echo "  $0 build"
  fi
  if have_creds; then
    echo "TELEGRAM_API_ID / TELEGRAM_API_HASH: ditetapkan."
  else
    echo "TELEGRAM_API_ID / TELEGRAM_API_HASH: BELUM ditetapkan."
    echo "Dapatkan di https://my.telegram.org — skrip TIDAK akan start server tanpa ini."
  fi
  echo
  echo "Selepas server hidup:"
  echo "  export TELEGRAM_API_BASE_URL=http://127.0.0.1:${PORT}"
  echo "  # pilihan: MAX_DOWNLOAD_MB=5120 MAX_UPLOAD_MB=2000 (auto jika BASE_URL diset)"
  echo "  cd \"$ROOT\" && ./stop.sh; ./start.sh"
}

run_server() {
  if ! have_creds; then
    echo "ERROR: Tetapkan TELEGRAM_API_ID dan TELEGRAM_API_HASH dahulu." >&2
    echo "Tiada start tanpa kredensial. Lihat https://my.telegram.org" >&2
    exit 2
  fi
  if [[ ! -x "$BIN" ]]; then
    echo "Binary tiada — cuba bina…"
    build_from_source
  fi
  mkdir -p "$DATA_DIR"
  echo "Menjalankan telegram-bot-api pada port ${PORT} (local mode)…"
  exec "$BIN" \
    --api-id="$TELEGRAM_API_ID" \
    --api-hash="$TELEGRAM_API_HASH" \
    --local \
    --http-port="$PORT" \
    --dir="$DATA_DIR"
}

case "$ACTION" in
  prepare|status) prepare ;;
  build) build_from_source ;;
  run) run_server ;;
  docker-hint) try_docker; prepare ;;
  *)
    echo "Usage: $0 {prepare|build|run|docker-hint}"
    exit 1
    ;;
esac
