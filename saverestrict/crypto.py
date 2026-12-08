"""Encrypt per-user Pyrogram session strings at rest (same approach as user_session.py:
Fernet key = SHA-256 of a label + AMOII_INTERNAL_SECRET, or the bot token if that is unset)."""
from __future__ import annotations

import base64
import hashlib
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

import user_session

PREFIX = "enc:v1:"
_LABEL = b"amoii-saverestrict-session-v1:"


def _fernet() -> Fernet:
    secret = user_session._key_material()
    if not secret:
        raise RuntimeError("no session encryption key")
    digest = hashlib.sha256(_LABEL + secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt(session_str: str) -> str:
    return PREFIX + _fernet().encrypt(session_str.encode("utf-8")).decode("ascii")


def is_encrypted(value: Optional[str]) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def decrypt(value: Optional[str]) -> Optional[str]:
    """Return the plaintext session, or None if missing / undecryptable.
    A value without PREFIX is a legacy plaintext session (old SAVE-RESTRICT-BOT DB) and is returned as-is."""
    if not value:
        return None
    if not is_encrypted(value):
        return value
    try:
        return _fernet().decrypt(value[len(PREFIX):].encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        return None
