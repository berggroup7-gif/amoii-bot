#!/usr/bin/env python3
"""Persistent access control for AmoiibOT. Super-owners plus a managed allow-list."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("extract-bot")

ACCESS_FILE = Path(os.environ.get("AMOII_ACCESS_FILE") or (Path(__file__).resolve().parent / "access.json"))

IAMBERGS_ID = 1139859641
IAMBERGS_USERNAME = "iambergs"
HELLOJAJA_USERNAME = "helloojaja"

_lock = threading.Lock()


def _norm(username: Optional[str]) -> Optional[str]:
    if not username:
        return None
    s = str(username).strip()
    if s.startswith("@"):
        s = s[1:]
    s = s.strip().lstrip()
    if not s:
        return None
    # Telegram usernames: 5–32 chars, letters, digits, underscore
    s = s.lower()
    if not all(c.isalnum() or c == "_" for c in s):
        return None
    return s


def _default() -> dict[str, Any]:
    return {"helloojaja_id": None, "allowed": []}


def _load() -> dict[str, Any]:
    if not ACCESS_FILE.exists():
        return _default()
    try:
        data = json.loads(ACCESS_FILE.read_text(encoding="utf-8"))
    except Exception:
        logger.exception("access.json rosak; guna tetapan lalai (fail tidak ditulis semula)")
        data = _default()
        data["_readonly"] = True
        return data
    if not isinstance(data, dict):
        return _default()
    hid = data.get("helloojaja_id")
    if hid is not None:
        try:
            data["helloojaja_id"] = int(hid)
        except (TypeError, ValueError):
            data["helloojaja_id"] = None
    else:
        data["helloojaja_id"] = None
    allowed = data.get("allowed")
    if not isinstance(allowed, list):
        allowed = []
    cleaned = []
    for item in allowed:
        if not isinstance(item, dict):
            continue
        eid = item.get("id")
        if eid is not None:
            try:
                eid = int(eid)
            except (TypeError, ValueError):
                eid = None
        uname = _norm(item.get("username"))
        if eid is None and not uname:
            continue
        cleaned.append({"id": eid, "username": uname})
    data["allowed"] = cleaned
    return data


def _save(data: dict[str, Any]) -> None:
    if data.get("_readonly"):
        logger.error("access.json rosak; perubahan tidak disimpan")
        return
    ACCESS_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {
            "helloojaja_id": data.get("helloojaja_id"),
            "allowed": data.get("allowed") or [],
        },
        indent=2,
        ensure_ascii=False,
    ) + "\n"
    fd, tmp = tempfile.mkstemp(prefix="access.", suffix=".tmp", dir=str(ACCESS_FILE.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp, ACCESS_FILE)
        try:
            os.chmod(ACCESS_FILE, 0o600)
        except OSError:
            pass
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _hello_id(data: dict[str, Any]) -> Optional[int]:
    hid = data.get("helloojaja_id")
    return int(hid) if hid is not None else None


def _is_super(user_id: Optional[int], username: Optional[str], data: dict[str, Any]) -> bool:
    if user_id is not None and user_id == IAMBERGS_ID:
        return True
    hid = _hello_id(data)
    if user_id is not None and hid is not None and user_id == hid:
        return True
    # Only treat username helloojaja as super before the id is bound
    if hid is None and _norm(username) == HELLOJAJA_USERNAME:
        return True
    return False


def _md(s: str) -> str:
    return (
        str(s)
        .replace("\\", "\\\\")
        .replace("`", "\\`")
        .replace("*", "\\*")
        .replace("_", "\\_")
        .replace("[", "\\[")
    )


def _fmt_entry(user_id: Optional[int], username: Optional[str], pending: bool = False, markdown: bool = False) -> str:
    uname = _norm(username)
    label = f"@{uname}" if uname else "pengguna"
    if markdown:
        label = _md(label)
    if user_id is not None and not pending:
        return f"{label} ({user_id})"
    if user_id is not None and pending:
        return f"{label} ({user_id}, belum diikat)"
    return f"{label} (belum diikat)"


def _bind_and_check(user_id: int, username: Optional[str]) -> tuple[bool, bool]:
    """Return (allowed, is_super). May persist a username→id binding."""
    uname = _norm(username)
    data = _load()
    changed = False
    is_super = False
    allowed = False

    if user_id == IAMBERGS_ID:
        is_super = True
        allowed = True
    else:
        hid = _hello_id(data)
        if hid is not None:
            if user_id == hid:
                is_super = True
                allowed = True
        elif uname == HELLOJAJA_USERNAME and not data.get("_readonly"):
            data["helloojaja_id"] = user_id
            changed = True
            is_super = True
            allowed = True
            logger.info("Ikat @%s ke id %s", HELLOJAJA_USERNAME, user_id)

    if not allowed:
        for entry in data["allowed"]:
            eid = entry.get("id")
            euser = _norm(entry.get("username"))
            if eid is not None and int(eid) == user_id:
                if uname and euser != uname:
                    entry["username"] = uname
                    changed = True
                allowed = True
                break
            if eid is None and euser and uname and euser == uname:
                entry["id"] = user_id
                changed = True
                allowed = True
                logger.info("Ikat @%s ke id %s", euser, user_id)
                break

    if changed:
        _save(data)
    return allowed, is_super


def is_allowed(user_id: int, username: Optional[str] = None) -> bool:
    with _lock:
        allowed, _ = _bind_and_check(user_id, username)
        return allowed


def is_super_owner(user_id: int, username: Optional[str] = None) -> bool:
    with _lock:
        _, is_super = _bind_and_check(user_id, username)
        return is_super


def add_allowed(user_id: Optional[int], username: Optional[str]) -> str:
    uname = _norm(username)
    if user_id is None and not uname:
        return "Sila beri id, @username, atau balas mesej seseorang."
    if user_id is not None and user_id <= 0:
        return "Id tidak sah."
    with _lock:
        data = _load()
        if data.get("_readonly"):
            return "Fail akses rosak; perubahan tidak disimpan."
        if _is_super(user_id, uname, data):
            return "Pengguna itu sudah jadi pemilik dan tak perlu ditambah."
        # username still reserved even after helloojaja is bound
        if uname in {IAMBERGS_USERNAME, HELLOJAJA_USERNAME}:
            return "Pengguna itu sudah jadi pemilik dan tak perlu ditambah."
        if user_id == IAMBERGS_ID or (user_id is not None and user_id == _hello_id(data)):
            return "Pengguna itu sudah jadi pemilik dan tak perlu ditambah."
        for entry in data["allowed"]:
            eid = entry.get("id")
            euser = _norm(entry.get("username"))
            same_id = user_id is not None and eid is not None and int(eid) == user_id
            same_name = uname and euser and euser == uname
            if same_id or same_name:
                # Upgrade a pending username entry with a known id
                if eid is None and user_id is not None and same_name:
                    entry["id"] = user_id
                    _save(data)
                    return f"Ditambah: {_fmt_entry(user_id, uname or euser)}"
                if euser is None and uname and same_id:
                    entry["username"] = uname
                    _save(data)
                    return f"Ditambah: {_fmt_entry(user_id if user_id is not None else eid, uname)}"
                return "Pengguna itu sudah ada dalam senarai."
        data["allowed"].append({"id": user_id, "username": uname})
        _save(data)
        return f"Ditambah: {_fmt_entry(user_id, uname)}"


def remove_allowed(user_id: Optional[int], username: Optional[str]) -> str:
    uname = _norm(username)
    if user_id is None and not uname:
        return "Sila beri id, @username, atau balas mesej seseorang."
    with _lock:
        data = _load()
        if data.get("_readonly"):
            return "Fail akses rosak; perubahan tidak disimpan."
        if _is_super(user_id, uname, data) or uname in {IAMBERGS_USERNAME, HELLOJAJA_USERNAME}:
            return "Pemilik tak boleh dibuang."
        if user_id == IAMBERGS_ID or (user_id is not None and user_id == _hello_id(data)):
            return "Pemilik tak boleh dibuang."
        kept = []
        removed = None
        for entry in data["allowed"]:
            eid = entry.get("id")
            euser = _norm(entry.get("username"))
            same_id = user_id is not None and eid is not None and int(eid) == user_id
            same_name = uname and euser and euser == uname
            if same_id or same_name:
                removed = entry
                continue
            kept.append(entry)
        if removed is None:
            return "Pengguna itu tiada dalam senarai."
        data["allowed"] = kept
        _save(data)
        return f"Dibuang: {_fmt_entry(removed.get('id'), removed.get('username'))}"


def format_list() -> str:
    with _lock:
        data = _load()
        hid = _hello_id(data)
        lines = [
            "*Pemilik:*",
            f"• {_fmt_entry(IAMBERGS_ID, IAMBERGS_USERNAME, markdown=True)}",
            f"• {_fmt_entry(hid, HELLOJAJA_USERNAME, pending=hid is None, markdown=True)}",
            "",
            "*Pengguna dibenarkan:*",
        ]
        if not data["allowed"]:
            lines.append("• (tiada)")
        else:
            for entry in data["allowed"]:
                eid = entry.get("id")
                lines.append(f"• {_fmt_entry(eid, entry.get('username'), pending=eid is None, markdown=True)}")
        return "\n".join(lines)


def parse_target(raw: Optional[str], reply_user_id: Optional[int] = None, reply_username: Optional[str] = None) -> tuple[Optional[int], Optional[str], Optional[str]]:
    """Parse an /izin target. Returns (user_id, username, error). Reply takes precedence if no token given, or if only action was given."""
    token = (raw or "").strip()
    if token:
        if token.startswith("@") or not _is_int(token):
            uname = _norm(token)
            if not uname:
                return None, None, "Username tidak sah."
            return None, uname, None
        try:
            uid = int(token)
        except ValueError:
            return None, None, "Id atau username tidak sah."
        if uid <= 0:
            return None, None, "Id tidak sah."
        return uid, None, None
    if reply_user_id is not None:
        return reply_user_id, _norm(reply_username), None
    return None, None, "Sila beri id, @username, atau balas mesej seseorang."


def _is_int(s: str) -> bool:
    if not s:
        return False
    if s[0] in "+-":
        return s[1:].isdigit()
    return s.isdigit()
