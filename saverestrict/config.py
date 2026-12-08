"""Save Restricted settings. Reuses Amoii's Telegram credentials (no duplicate env vars)."""
from __future__ import annotations

import os


def api_id() -> int:
    try:
        return int(os.environ.get("TELEGRAM_API_ID", "0") or 0)
    except ValueError:
        return 0


def api_hash() -> str:
    return os.environ.get("TELEGRAM_API_HASH", "").strip()


def db_uri() -> str:
    return os.environ.get("DB_URI", "").strip()


def db_name() -> str:
    return os.environ.get("DB_NAME", "").strip() or "SaveRestricted2"


def log_channel() -> int:
    try:
        return int(os.environ.get("LOG_CHANNEL", "0") or 0)
    except ValueError:
        return 0


def error_message() -> bool:
    """True: show error details to users; False: generic message only."""
    return os.environ.get("ERROR_MESSAGE", "True").strip().lower() == "true"


def max_jobs() -> int:
    """Global cap on concurrent Save Restricted jobs (memory/disk safety on the small container)."""
    try:
        return max(1, int(os.environ.get("SR_MAX_JOBS", "2") or 2))
    except ValueError:
        return 2
