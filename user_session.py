"""Owner-only Telegram user-account session (Telethon) for Amoii.

Used as a fallback to fetch t.me/c/ posts when @AmoiibOT is not a member
of the private group/channel. Never bypasses noforwards / protected content.
The StringSession is stored encrypted at rest and synced to the Cloudflare
Durable Object via /state (same path as access.json and batches.json).
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import tempfile
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from cryptography.fernet import Fernet, InvalidToken
from telegram.error import TelegramError

import access
from extract import DISK_RESERVE_BYTES, DiskFull, ensure_disk_space, max_download_bytes

logger = logging.getLogger("extract-bot")

OWNER_ID = access.IAMBERGS_ID  # 1139859641 — user-session features are owner-only
MAX_ACCOUNT_BYTES = 2 * 1024 * 1024 * 1024  # hard 2 GB cap
ACCOUNT_BATCH_PAUSE = 2.0

_LOGIN: dict[int, dict[str, Any]] = {}
_client_factory: Optional[Callable] = None


def session_path() -> Path:
    env = os.environ.get("AMOII_USER_SESSION_FILE", "").strip()
    if env:
        return Path(env)
    state = os.environ.get("AMOII_STATE_DIR", "").strip()
    if state:
        return Path(state) / "user_session.enc"
    access_file = os.environ.get("AMOII_ACCESS_FILE", "").strip()
    if access_file:
        return Path(access_file).resolve().parent / "user_session.enc"
    return Path(__file__).resolve().parent / "user_session.enc"


def set_client_factory(factory: Optional[Callable]) -> None:
    """Tests inject a mock Telethon client factory: async (session_str) -> client."""
    global _client_factory
    _client_factory = factory


def clear_login_state() -> None:
    _LOGIN.clear()


def login_pending(user_id: int) -> bool:
    return user_id in _LOGIN


def _key_material() -> str:
    return (
        os.environ.get("AMOII_INTERNAL_SECRET", "").strip()
        or os.environ.get("TELEGRAM_EXTRACT_BOT_TOKEN", "").strip()
    )


def _fernet() -> Fernet:
    secret = _key_material()
    if not secret:
        raise RuntimeError("no session encryption key")
    digest = hashlib.sha256(b"amoii-user-session-v1:" + secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_session(session_str: str) -> str:
    return _fernet().encrypt(session_str.encode("utf-8")).decode("ascii")


def decrypt_session(token: str) -> str:
    return _fernet().decrypt(token.encode("ascii")).decode("utf-8")


def mask_phone(phone: Optional[str]) -> str:
    raw = (phone or "").strip()
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return "tidak diketahui"
    prefix = "+" + digits[:2] if len(digits) > 4 else "+"
    if len(digits) <= 4:
        return prefix + "*" * len(digits)
    return prefix + "***" + digits[-4:]


def normalize_phone(text: str) -> Optional[str]:
    s = re.sub(r"[\s()-]", "", (text or "").strip())
    if not re.fullmatch(r"\+[1-9]\d{6,14}", s):
        return None
    return s


def normalize_code(text: str) -> str:
    return re.sub(r"\D", "", text or "")


def is_owner_dm(update) -> bool:
    user = getattr(update, "effective_user", None)
    chat = getattr(update, "effective_chat", None)
    if not user or getattr(user, "id", None) != OWNER_ID:
        return False
    typ = getattr(chat, "type", None)
    return typ == "private"


def has_session() -> bool:
    p = session_path()
    if not p.is_file():
        return False
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(isinstance(data, dict) and data.get("ct"))


def load_envelope() -> Optional[dict]:
    p = session_path()
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("user session file unreadable")
        return None
    if not isinstance(data, dict) or not data.get("ct"):
        return None
    return data


def load_session_str() -> Optional[str]:
    env = load_envelope()
    if not env:
        return None
    try:
        return decrypt_session(env["ct"])
    except (InvalidToken, ValueError, TypeError):
        logger.warning("user session decrypt failed")
        return None


def save_session(session_str: str, *, name: str = "", masked_phone: str = "") -> None:
    p = session_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    envelope = {
        "v": 1,
        "alg": "fernet",
        "ct": encrypt_session(session_str),
        "name": name or "",
        "masked_phone": masked_phone or "",
    }
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(envelope), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)
    os.chmod(p, 0o600)


def wipe_session() -> None:
    p = session_path()
    with suppress(OSError):
        if p.is_file():
            p.write_text("", encoding="utf-8")
            p.unlink()
    with suppress(OSError):
        tmp = p.with_suffix(".tmp")
        if tmp.is_file():
            tmp.unlink()


def export_for_sync() -> Optional[dict]:
    """Envelope to persist in the Durable Object. None means 'clear stored session'."""
    env = load_envelope()
    return env if env else None


def display_name(me) -> str:
    parts = [getattr(me, "first_name", None) or "", getattr(me, "last_name", None) or ""]
    name = " ".join(p for p in parts if p).strip()
    uname = getattr(me, "username", None)
    if name and uname:
        return f"{name} (@{uname})"
    if name:
        return name
    if uname:
        return f"@{uname}"
    return "akaun Telegram"


def inaccessible_hint(update) -> str:
    if is_owner_dm(update):
        return MSG["private_inaccessible_owner"]
    import tlink
    return tlink.MSG["private_inaccessible"]


def can_fallback(update) -> bool:
    return is_owner_dm(update) and has_session()


MSG = {
    "owner_only": "Perintah ini hanya untuk pemilik, dalam DM @AmoiibOT sahaja.",

    "private_inaccessible_owner": (
        "🔒 @AmoiibOT tidak ada dalam group/channel peribadi itu.\n\n"
        "Pilihan:\n"
        "• Masukkan @AmoiibOT sebagai ahli atau admin, ATAU\n"
        "• Taip /login dalam DM ini supaya Amoii guna akaun anda sebagai sandaran.\n\n"
        "Kandungan dilindungi (Restrict Saving Content): taip /userlogin untuk ambil melalui akaun anda sendiri."
    ),
    "protected": (
        "🔒 Kandungan dilindungi (Restrict Saving Content). Taip /userlogin (DM) untuk ambil melalui akaun anda sendiri. "
        "Jika group/channel ini milik sendiri, matikan Restrict Saving Content dahulu."
    ),
    "ask_phone": (
        "Log masuk akaun Telegram (pemilik, DM sahaja).\n\n"
        "Hantar nombor telefon dalam format antarabangsa, contoh: `+60123456789`\n\n"
        "Mesej anda akan dipadam serta-merta jika Telegram membenarkan. "
        "Taip /batal untuk batal."
    ),
    "ask_code": (
        "Kod log masuk telah dihantar ke Telegram anda.\n\n"
        "*Penting:* taip kod dengan *jarak* atau *sengkang* supaya Telegram "
        "tidak membatalkan kod secara automatik, contoh: `1 2 3 4 5` atau `12-345`\n\n"
        "Mesej anda akan dipadam serta-merta jika Telegram membenarkan. "
        "Taip /batal untuk batal."
    ),
    "ask_2fa": (
        "Akaun ini ada kata laluan 2FA (Cloud Password). Hantar kata laluan itu sekarang.\n\n"
        "Mesej anda akan dipadam serta-merta jika Telegram membenarkan. "
        "Taip /batal untuk batal."
    ),
    "login_ok": "Log masuk berjaya. Akaun: {name} ({phone}).\n\n"
    "Kini Amoii boleh muat turun pautan t.me/c/… sebagai sandaran jika bot tiada "
    "dalam group/channel itu. Untuk kandungan dilindungi, taip /userlogin.",
    "login_cancel": "Log masuk dibatalkan. Tiada sesi disimpan.",
    "already_in": "Akaun Telegram sudah log masuk. Taip /akaun untuk status, atau /logout untuk keluar.",
    "in_progress": "Log masuk sedang berjalan. Teruskan langkah semasa, atau taip /batal untuk mula semula.",
    "bad_phone": "Nombor tidak sah. Hantar semula dalam format antarabangsa, contoh: `+60123456789`",
    "bad_code": "Kod tidak sah. Taip semula dengan jarak atau sengkang, contoh: `1 2 3 4 5`",
    "bad_2fa": "Kata laluan 2FA tidak betul. Hantar semula, atau taip /batal.",
    "code_expired": "Kod telah tamat tempoh. Taip /login untuk minta kod baharu.",
    "no_api": "TELEGRAM_API_ID / TELEGRAM_API_HASH belum ditetapkan. Tidak boleh log masuk sekarang.",
    "logged_out": "Akaun telah dilog keluar. Sesi dipadam.",
    "not_logged_in": "Tiada akaun log masuk. Taip /login dalam DM ini untuk log masuk.",
    "akaun_ok": "Akaun log masuk: {name} ({phone}).",
    "account_no_access": (
        "🔒 Akaun yang log masuk juga tidak dapat akses group/channel ini. "
        "Masukkan @AmoiibOT sebagai ahli/admin, atau pastikan akaun anda ahli di situ."
    ),
    "too_large": "⚠️ Fail melebihi had 2 GB dan tidak dimuat turun.",
    "missing": "⚠️ Post tidak dijumpai atau sudah dipadam.",
    "delete_hint": "Sila padam mesej itu sendiri (bot tidak dapat padam mesej pengguna dalam DM).",
}


def _api_credentials() -> tuple[int, str]:
    raw_id = os.environ.get("TELEGRAM_API_ID", "").strip()
    api_hash = os.environ.get("TELEGRAM_API_HASH", "").strip()
    try:
        api_id = int(raw_id)
    except (TypeError, ValueError):
        api_id = 0
    if not api_id or not api_hash:
        raise RuntimeError("missing api credentials")
    return api_id, api_hash


async def _new_client(session_str: str = ""):
    if _client_factory is not None:
        return await _client_factory(session_str)
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    api_id, api_hash = _api_credentials()
    client = TelegramClient(StringSession(session_str or ""), api_id, api_hash)
    await client.connect()
    return client


def _save_client_session(client) -> str:
    sess = getattr(client, "session", None)
    if sess is None:
        return ""
    return sess.save() or ""


async def _safe_disconnect(client) -> None:
    if client is None:
        return
    with suppress(Exception):
        await client.disconnect()


async def _delete_user_message(msg) -> bool:
    if msg is None or not hasattr(msg, "delete"):
        return False
    try:
        await msg.delete()
        return True
    except TelegramError:
        return False
    except Exception:  # noqa: BLE001
        return False


async def _reply(msg, text: str, *, deleted: Optional[bool] = None) -> None:
    extra = ""
    if deleted is False:
        extra = "\n\n_" + MSG["delete_hint"] + "_"
    if msg is None:
        return
    await msg.reply_text(text + extra, parse_mode="Markdown")


def _refuse_non_owner(update) -> bool:
    return not is_owner_dm(update)


async def cmd_login(update, context) -> None:
    msg = update.message
    if not msg:
        return
    if _refuse_non_owner(update):
        await msg.reply_text(MSG["owner_only"])
        return
    user_id = update.effective_user.id
    if has_session():
        await msg.reply_text(MSG["already_in"])
        return
    if user_id in _LOGIN:
        await msg.reply_text(MSG["in_progress"])
        return
    try:
        _api_credentials()
    except RuntimeError:
        await msg.reply_text(MSG["no_api"])
        return
    _LOGIN[user_id] = {"step": "phone"}
    await msg.reply_text(MSG["ask_phone"], parse_mode="Markdown")


async def cmd_akaun(update, context) -> None:
    msg = update.message
    if not msg:
        return
    if _refuse_non_owner(update):
        await msg.reply_text(MSG["owner_only"])
        return
    env = load_envelope()
    if not env:
        await msg.reply_text(MSG["not_logged_in"])
        return
    await msg.reply_text(
        MSG["akaun_ok"].format(
            name=env.get("name") or "akaun Telegram",
            phone=env.get("masked_phone") or "****",
        )
    )


async def cmd_logout(update, context) -> None:
    msg = update.message
    if not msg:
        return
    if _refuse_non_owner(update):
        await msg.reply_text(MSG["owner_only"])
        return
    user_id = update.effective_user.id
    _LOGIN.pop(user_id, None)
    session_str = load_session_str()
    if session_str:
        client = None
        try:
            client = await _new_client(session_str)
            with suppress(Exception):
                await client.log_out()
        except Exception:  # noqa: BLE001
            logger.info("user session logout: remote log_out failed (session wiped anyway)")
        finally:
            await _safe_disconnect(client)
    wipe_session()
    await msg.reply_text(MSG["logged_out"])


async def cmd_batal_login(update, context) -> bool:
    """Abort an in-progress login. Returns True if a login was cancelled."""
    user = getattr(update, "effective_user", None)
    msg = update.message
    if not user or user.id not in _LOGIN:
        return False
    if not is_owner_dm(update):
        return False
    state = _LOGIN.pop(user.id)
    await _safe_disconnect(state.get("client"))
    if msg:
        await msg.reply_text(MSG["login_cancel"])
    return True


async def handle_login_text(update, context) -> bool:
    """Consume a DM text message if the owner is mid-login. Returns True if handled."""
    user = getattr(update, "effective_user", None)
    msg = update.message
    if not user or not msg or not msg.text or user.id not in _LOGIN:
        return False
    if not is_owner_dm(update):
        return False
    state = _LOGIN[user.id]
    step = state.get("step")
    text = msg.text.strip()
    if step == "phone":
        phone = normalize_phone(text)
        deleted = await _delete_user_message(msg)
        if not phone:
            await _reply(msg, MSG["bad_phone"], deleted=deleted)
            return True
        client = None
        try:
            client = await _new_client("")
            result = await client.send_code_request(phone)
            state["step"] = "code"
            state["phone"] = phone
            state["phone_code_hash"] = getattr(result, "phone_code_hash", None)
            state["session_str"] = _save_client_session(client)
            state["client"] = client
            await _reply(msg, MSG["ask_code"], deleted=deleted)
        except Exception as exc:  # noqa: BLE001
            await _safe_disconnect(client)
            _LOGIN.pop(user.id, None)
            logger.info("user session login: send_code failed (%s)", type(exc).__name__)
            await _reply(msg, "⚠️ Gagal hantar kod log masuk. Cuba /login semula.", deleted=deleted)
        return True
    if step == "code":
        code = normalize_code(text)
        deleted = await _delete_user_message(msg)
        if not code:
            await _reply(msg, MSG["bad_code"], deleted=deleted)
            return True
        await _finish_sign_in(msg, user.id, state, code=code, password=None, deleted=deleted)
        return True
    if step == "2fa":
        password = text
        deleted = await _delete_user_message(msg)
        if not password:
            await _reply(msg, MSG["bad_2fa"], deleted=deleted)
            return True
        await _finish_sign_in(msg, user.id, state, code=state.get("code"), password=password, deleted=deleted)
        return True
    return False


async def _finish_sign_in(msg, user_id: int, state: dict, *, code: Optional[str], password: Optional[str], deleted: bool) -> None:
    from telethon.errors import (
        PhoneCodeExpiredError,
        PhoneCodeInvalidError,
        PasswordHashInvalidError,
        SessionPasswordNeededError,
    )

    client = state.get("client")
    try:
        if client is None:
            client = await _new_client(state.get("session_str") or "")
            state["client"] = client
        kwargs: dict[str, Any] = {}
        if password is not None:
            kwargs["password"] = password
        else:
            kwargs["phone"] = state.get("phone")
            kwargs["code"] = code
            if state.get("phone_code_hash"):
                kwargs["phone_code_hash"] = state["phone_code_hash"]
        await client.sign_in(**kwargs)
        me = await client.get_me()
        session_str = _save_client_session(client)
        name = display_name(me)
        masked = mask_phone(getattr(me, "phone", None) or state.get("phone"))
        save_session(session_str, name=name, masked_phone=masked)
        _LOGIN.pop(user_id, None)
        await _safe_disconnect(client)
        await _reply(msg, MSG["login_ok"].format(name=name, phone=masked), deleted=deleted)
    except SessionPasswordNeededError:
        state["step"] = "2fa"
        if code:
            state["code"] = code
        state["session_str"] = _save_client_session(client) or state.get("session_str")
        await _reply(msg, MSG["ask_2fa"], deleted=deleted)
    except PhoneCodeExpiredError:
        await _safe_disconnect(client)
        _LOGIN.pop(user_id, None)
        await _reply(msg, MSG["code_expired"], deleted=deleted)
    except PhoneCodeInvalidError:
        await _reply(msg, MSG["bad_code"], deleted=deleted)
    except PasswordHashInvalidError:
        await _reply(msg, MSG["bad_2fa"], deleted=deleted)
    except Exception as exc:  # noqa: BLE001
        await _safe_disconnect(client)
        _LOGIN.pop(user_id, None)
        logger.info("user session login: sign_in failed (%s)", type(exc).__name__)
        await _reply(msg, "⚠️ Log masuk gagal. Cuba /login semula.", deleted=deleted)


class ProtectedContent(Exception):
    """Chat or message has noforwards / protected content."""


class MessageMissing(Exception):
    """Message id does not exist."""


class AccountAccessError(Exception):
    """Logged-in account cannot see this chat."""


class FileTooLarge(Exception):
    """Media exceeds the 2 GB cap."""


@dataclass
class AccountPost:
    text: str = ""
    files: list[Path] = field(default_factory=list)


def max_account_download_bytes() -> int:
    cap = MAX_ACCOUNT_BYTES
    configured = max_download_bytes()
    if configured and configured > 0:
        return min(cap, configured)
    return cap


@asynccontextmanager
async def connected_client():
    session_str = load_session_str()
    if not session_str:
        raise AccountAccessError("no session")
    client = await _new_client(session_str)
    try:
        yield client
    finally:
        await _safe_disconnect(client)


def _message_size(msg) -> int:
    f = getattr(msg, "file", None)
    size = getattr(f, "size", None) if f is not None else None
    if size:
        return int(size)
    media = getattr(msg, "media", None)
    doc = getattr(media, "document", None) if media is not None else None
    if doc is not None and getattr(doc, "size", None):
        return int(doc.size)
    return 0


def _file_name(msg) -> str:
    f = getattr(msg, "file", None)
    name = getattr(f, "name", None) if f is not None else None
    if name:
        return Path(str(name)).name
    return "media"


async def fetch_post(client, source_chat_id: int, msg_id: int, tmpdir: Path) -> AccountPost:
    """Download one message via the user account. Never bypasses noforwards."""
    from telethon.errors import ChannelPrivateError, FloodWaitError, UsernameNotOccupiedError

    try:
        entity = await client.get_entity(source_chat_id)
    except (ChannelPrivateError, UsernameNotOccupiedError, ValueError) as exc:
        raise AccountAccessError(str(type(exc).__name__)) from exc
    except Exception as exc:  # noqa: BLE001
        name = type(exc).__name__
        if "FloodWait" in name:
            raise
        logger.info("user session get_entity failed (%s)", name)
        raise AccountAccessError(name) from exc

    if getattr(entity, "noforwards", False):
        raise ProtectedContent()

    try:
        msg = await client.get_messages(entity, ids=msg_id)
    except FloodWaitError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.info("user session get_messages failed (%s)", type(exc).__name__)
        raise MessageMissing() from exc

    if msg is None or getattr(msg, "id", None) is None:
        raise MessageMissing()
    if type(msg).__name__ == "MessageEmpty" or getattr(msg, "empty", False):
        raise MessageMissing()
    if getattr(msg, "noforwards", False):
        raise ProtectedContent()
    # Some media objects also carry the flag
    media = getattr(msg, "media", None)
    if media is not None and getattr(media, "noforwards", False):
        raise ProtectedContent()

    text = (getattr(msg, "message", None) or getattr(msg, "text", None) or "").strip()
    post = AccountPost(text=text)
    if not getattr(msg, "media", None):
        return post

    size = _message_size(msg)
    cap = max_account_download_bytes()
    if size and size > cap:
        raise FileTooLarge()
    ensure_disk_space(tmpdir, size or 0, label="muat turun akaun")

    dest_dir = tmpdir / f"msg_{msg_id}"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / _file_name(msg)
    path = await client.download_media(msg, file=str(dest))
    if path:
        p = Path(path)
        if p.is_file():
            if p.stat().st_size > cap:
                p.unlink(missing_ok=True)
                raise FileTooLarge()
            post.files.append(p)
    return post


async def fetch_with_flood_retry(client, source_chat_id: int, msg_id: int, tmpdir: Path, *, sleep=None) -> AccountPost:
    from telethon.errors import FloodWaitError

    sleeper = sleep or __import__("asyncio").sleep
    for attempt in range(4):
        try:
            return await fetch_post(client, source_chat_id, msg_id, tmpdir)
        except FloodWaitError as exc:
            wait = int(getattr(exc, "seconds", 0) or 0) + 1
            if attempt >= 3:
                raise
            logger.info("user session flood wait %ss", wait)
            await sleeper(wait)
    raise AccountAccessError("flood")
