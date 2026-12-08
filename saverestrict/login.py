"""/userlogin and /userlogout: per-user Telegram account login via an on-demand Pyrogram (pyrofork)
user client. The session string is stored encrypted in MongoDB. No bot client is created here."""
from __future__ import annotations

import contextlib
import logging
import re
from typing import Any, Callable, Optional

from telegram import KeyboardButton, ReplyKeyboardMarkup, ReplyKeyboardRemove
from telegram.error import TelegramError

from . import config, strings
from .db import get_db

logger = logging.getLogger("extract-bot")

CANCEL_TEXT = "❌ Cancel"
_CANCEL_KB = ReplyKeyboardMarkup([[KeyboardButton(CANCEL_TEXT)]], resize_keyboard=True)
_REMOVE_KB = ReplyKeyboardRemove()

# user_id -> {"step": "phone"|"code"|"password", "client": ..., "phone": str, "hash": str}
LOGIN_STATE: dict[int, dict[str, Any]] = {}
_client_factory: Optional[Callable[..., Any]] = None


def set_client_factory(factory: Optional[Callable[..., Any]]) -> None:
    """Tests inject a fake: factory(name, session_string=None) -> client."""
    global _client_factory
    _client_factory = factory


def make_client(name: str, session_string: Optional[str] = None):
    if _client_factory is not None:
        return _client_factory(name, session_string=session_string)
    from pyrogram import Client
    kwargs = dict(name=name, api_id=config.api_id(), api_hash=config.api_hash(), in_memory=True,
                  no_updates=True)
    if session_string:
        kwargs["session_string"] = session_string
        kwargs["max_concurrent_transmissions"] = 4
    return Client(**kwargs)


def is_pending(user_id: int) -> bool:
    return user_id in LOGIN_STATE


async def _drop(user_id: int) -> None:
    st = LOGIN_STATE.pop(user_id, None)
    client = (st or {}).get("client")
    if client is not None:
        with contextlib.suppress(Exception):
            await client.disconnect()


async def cancel(update, context) -> bool:
    user = update.effective_user
    if not user or user.id not in LOGIN_STATE:
        return False
    await _drop(user.id)
    await update.message.reply_text(strings.LOGIN_CANCELLED, reply_markup=_REMOVE_KB)
    return True


def _private(update) -> bool:
    chat = update.effective_chat
    return getattr(chat, "type", None) == "private"


async def cmd_userlogin(update, context) -> None:
    msg, user = update.message, update.effective_user
    if not msg or not user:
        return
    if not _private(update):
        await msg.reply_text(strings.PRIVATE_ONLY)
        return
    db = get_db()
    if db is None:
        await msg.reply_text(strings.UNAVAILABLE)
        return
    if not config.api_id() or not config.api_hash():
        await msg.reply_text(strings.LOGIN_NOT_CONFIGURED)
        return
    await db.ensure_user(user.id, user.first_name or "")
    if await db.get_session(user.id):
        await msg.reply_text(strings.LOGIN_ALREADY)
        return
    await _drop(user.id)
    LOGIN_STATE[user.id] = {"step": "phone"}
    await msg.reply_text(strings.LOGIN_START, reply_markup=_CANCEL_KB)


async def cmd_userlogout(update, context) -> None:
    msg, user = update.message, update.effective_user
    if not msg or not user:
        return
    db = get_db()
    if db is None:
        await msg.reply_text(strings.UNAVAILABLE)
        return
    await _drop(user.id)
    if not await db.get_session(user.id):
        await msg.reply_text(strings.LOGOUT_NONE, reply_markup=_REMOVE_KB)
        return
    await db.set_session(user.id, None)
    await msg.reply_text(strings.LOGOUT_OK, reply_markup=_REMOVE_KB)


def normalize_phone(text: str) -> Optional[str]:
    s = re.sub(r"[\s()-]", "", (text or "").strip())
    return s if re.fullmatch(r"\+[1-9]\d{6,14}", s) else None


def normalize_code(text: str) -> str:
    return re.sub(r"\D", "", text or "")


async def _delete_quietly(msg) -> None:
    with contextlib.suppress(TelegramError, AttributeError, Exception):
        await msg.delete()


def _err_text(base: str, exc: Exception) -> str:
    return f"{base}\n{type(exc).__name__}: {exc}" if config.error_message() else base


async def handle_text(update, context) -> bool:
    """Consume a message that belongs to a pending /userlogin. Returns True if handled."""
    msg, user = update.message, update.effective_user
    if not msg or not user or user.id not in LOGIN_STATE or not msg.text:
        return False
    text = msg.text.strip()
    if text == CANCEL_TEXT:
        await _drop(user.id)
        await msg.reply_text(strings.LOGIN_CANCELLED, reply_markup=_REMOVE_KB)
        return True
    from pyrogram import errors as perr

    st = LOGIN_STATE[user.id]
    step = st.get("step")
    if step == "phone":
        phone = normalize_phone(text)
        if not phone:
            await msg.reply_text(strings.LOGIN_BAD_PHONE)
            return True
        client = make_client(f"sr_login_{user.id}")
        try:
            await client.connect()
            sent = await client.send_code(phone)
        except Exception as exc:  # noqa: BLE001
            with contextlib.suppress(Exception):
                await client.disconnect()
            LOGIN_STATE.pop(user.id, None)
            await msg.reply_text(_err_text(strings.LOGIN_FAILED, exc), reply_markup=_REMOVE_KB)
            return True
        st.update(step="code", client=client, phone=phone, hash=sent.phone_code_hash)
        await msg.reply_text(strings.LOGIN_CODE_SENT)
        return True
    if step == "code":
        code = normalize_code(text)
        await _delete_quietly(msg)
        client = st["client"]
        try:
            await client.sign_in(st["phone"], st["hash"], code)
        except perr.PhoneCodeInvalid:
            await msg.reply_text(strings.LOGIN_CODE_INVALID)
            return True
        except perr.PhoneCodeExpired:
            await _drop(user.id)
            await msg.reply_text(strings.LOGIN_CODE_EXPIRED, reply_markup=_REMOVE_KB)
            return True
        except perr.SessionPasswordNeeded:
            st["step"] = "password"
            await msg.reply_text(strings.LOGIN_NEED_PASSWORD)
            return True
        except Exception as exc:  # noqa: BLE001
            await _drop(user.id)
            await msg.reply_text(_err_text(strings.LOGIN_FAILED, exc), reply_markup=_REMOVE_KB)
            return True
        await _finalize(update, user.id)
        return True
    if step == "password":
        await _delete_quietly(msg)
        client = st["client"]
        try:
            await client.check_password(text)
        except perr.PasswordHashInvalid:
            await msg.reply_text(strings.LOGIN_BAD_PASSWORD)
            return True
        except Exception as exc:  # noqa: BLE001
            await _drop(user.id)
            await msg.reply_text(_err_text(strings.LOGIN_FAILED, exc), reply_markup=_REMOVE_KB)
            return True
        await _finalize(update, user.id)
        return True
    LOGIN_STATE.pop(user.id, None)
    return False


async def _finalize(update, user_id: int) -> None:
    st = LOGIN_STATE.get(user_id) or {}
    client = st.get("client")
    try:
        session = await client.export_session_string()
        await get_db().set_session(user_id, session)
        await update.message.reply_text(strings.LOGIN_OK, reply_markup=_REMOVE_KB)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Save Restricted: simpan sesi gagal (%s)", type(exc).__name__)
        await update.message.reply_text(_err_text(strings.LOGIN_FAILED, exc), reply_markup=_REMOVE_KB)
    finally:
        await _drop(user_id)
