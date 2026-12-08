"""Save Restricted settings/admin commands and `sr:` callbacks as python-telegram-bot handlers.
All of them run after Amoii's allow-list gate (group -1), so unknown users never reach them."""
from __future__ import annotations

import contextlib
import io
import json
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError

import access
from . import config, strings
from .db import get_db

logger = logging.getLogger("extract-bot")


async def _db_or_reply(update):
    db = get_db()
    if db is None:
        if update.effective_message:
            await update.effective_message.reply_text(strings.UNAVAILABLE)
        return None
    user = update.effective_user
    if user:
        if await db.ensure_user(user.id, user.first_name or ""):
            await log_new_user(update.get_bot(), user)
    return db


async def log_new_user(bot, user) -> None:
    ch = config.log_channel()
    if not ch:
        return
    with contextlib.suppress(TelegramError):
        await bot.send_message(ch, f"#NewUser Save Restricted\nUser: {user.full_name}\nID: {user.id}")


def _private(update) -> bool:
    return getattr(update.effective_chat, "type", None) == "private"


def _args(context) -> list:
    return list(getattr(context, "args", None) or [])


# ---------------- settings ----------------
def _settings_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📜 Senarai perintah", callback_data="sr:cmds")],
        [InlineKeyboardButton("🗑 Dump chat", callback_data="sr:dump")],
        [InlineKeyboardButton("🖼 Thumbnail", callback_data="sr:thumb"),
         InlineKeyboardButton("📝 Kapsyen", callback_data="sr:caption")],
        [InlineKeyboardButton("❌ Tutup", callback_data="sr:close")],
    ])


_BACK = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Kembali", callback_data="sr:back"),
                               InlineKeyboardButton("❌ Tutup", callback_data="sr:close")]])


async def _settings_text(db, user_id: int) -> str:
    logged = "✅ log masuk" if await db.get_session(user_id) else "❌ belum log masuk (/userlogin)"
    return f"⚙️ Tetapan Save Restricted\n\nID: {user_id}\nAkaun: {logged}"


async def cmd_settings(update, context) -> None:
    if not _private(update):
        return
    db = await _db_or_reply(update)
    if db is None:
        return
    await update.message.reply_text(await _settings_text(db, update.effective_user.id),
                                    reply_markup=_settings_kb())


async def cmd_commands(update, context) -> None:
    if not _private(update):
        return
    await update.message.reply_text(strings.COMMANDS_TXT, disable_web_page_preview=True)


async def on_callback(update, context) -> None:
    q = update.callback_query
    if q is None:
        return
    data = q.data or ""
    db = get_db()
    with contextlib.suppress(TelegramError):
        await q.answer()
    if db is None:
        with contextlib.suppress(TelegramError):
            await q.edit_message_text(strings.UNAVAILABLE)
        return
    uid = q.from_user.id
    if data == "sr:close":
        with contextlib.suppress(TelegramError):
            await q.message.delete()
        return
    if data == "sr:back":
        text, kb = await _settings_text(db, uid), _settings_kb()
    elif data == "sr:cmds":
        text, kb = strings.COMMANDS_TXT, _BACK
    elif data == "sr:dump":
        cur = await db.get_dump_chat(uid)
        text = (f"🗑 Dump chat: {cur}\nSalinan setiap fail dihantar ke sini. /setchat clear untuk buang."
                if cur else "🗑 Tiada dump chat. Guna /setchat <chat_id>.")
        kb = _BACK
    elif data == "sr:thumb":
        text = ("🖼 Thumbnail tersuai aktif. /view_thumb untuk lihat, /del_thumb untuk padam."
                if await db.get_thumbnail(uid) else "🖼 Tiada thumbnail tersuai. Balas foto dengan /set_thumb.")
        kb = _BACK
    elif data == "sr:caption":
        cap = await db.get_caption(uid)
        text = f"📝 Kapsyen tersuai:\n{cap}" if cap else "📝 Tiada kapsyen tersuai. Guna /set_caption <teks>."
        kb = _BACK
    else:
        return
    with contextlib.suppress(TelegramError):
        await q.edit_message_text(text, reply_markup=kb, disable_web_page_preview=True)


# ---------------- dump chat ----------------
async def cmd_setchat(update, context) -> None:
    if not _private(update):
        return
    db = await _db_or_reply(update)
    if db is None:
        return
    args = _args(context)
    msg, uid = update.message, update.effective_user.id
    if not args:
        await msg.reply_text("🗑 /setchat <chat_id> — hantar salinan ke chat itu\n/setchat clear — buang\n"
                             "Contoh: /setchat -1001234567890")
        return
    if args[0].lower() == "clear":
        await db.set_dump_chat(uid, None)
        await msg.reply_text("✅ Dump chat dibuang.")
        return
    try:
        chat_id = int(args[0])
    except ValueError:
        await msg.reply_text("❌ Chat ID tidak sah (mesti nombor, contoh -1001234567890).")
        return
    title = "Tidak diketahui"
    with contextlib.suppress(TelegramError):
        title = (await context.bot.get_chat(chat_id)).title or "Chat peribadi"
    await db.set_dump_chat(uid, chat_id)
    await msg.reply_text(f"✅ Dump chat ditetapkan: {chat_id} ({title})")


# ---------------- caption ----------------
async def cmd_set_caption(update, context) -> None:
    if not _private(update):
        return
    db = await _db_or_reply(update)
    if db is None:
        return
    parts = (update.message.text or "").split(" ", 1)
    if len(parts) < 2 or not parts[1].strip():
        await update.message.reply_text("Guna: /set_caption <teks>\nPemegang tempat: {filename}, {size}")
        return
    await db.set_caption(update.effective_user.id, parts[1].strip())
    await update.message.reply_text(f"✅ Kapsyen disimpan:\n{parts[1].strip()}")


async def cmd_see_caption(update, context) -> None:
    if not _private(update):
        return
    db = await _db_or_reply(update)
    if db is None:
        return
    cap = await db.get_caption(update.effective_user.id)
    await update.message.reply_text(f"📝 Kapsyen anda:\n{cap}" if cap else "Tiada kapsyen tersuai.")


async def cmd_del_caption(update, context) -> None:
    if not _private(update):
        return
    db = await _db_or_reply(update)
    if db is None:
        return
    await db.del_caption(update.effective_user.id)
    await update.message.reply_text("✅ Kapsyen tersuai dipadam.")


# ---------------- thumbnail ----------------
async def cmd_set_thumb(update, context) -> None:
    if not _private(update):
        return
    db = await _db_or_reply(update)
    if db is None:
        return
    rep = update.message.reply_to_message
    if not rep or not rep.photo:
        await update.message.reply_text("🖼 Balas sebarang foto dengan /set_thumb.")
        return
    await db.set_thumbnail(update.effective_user.id, rep.photo[-1].file_id)
    await update.message.reply_text("✅ Thumbnail tersuai disimpan. /view_thumb • /del_thumb")


async def cmd_view_thumb(update, context) -> None:
    if not _private(update):
        return
    db = await _db_or_reply(update)
    if db is None:
        return
    fid = await db.get_thumbnail(update.effective_user.id)
    if not fid:
        await update.message.reply_text("Tiada thumbnail tersuai.")
        return
    await update.message.reply_photo(fid, caption="🖼 Thumbnail tersuai anda")


async def cmd_del_thumb(update, context) -> None:
    if not _private(update):
        return
    db = await _db_or_reply(update)
    if db is None:
        return
    await db.del_thumbnail(update.effective_user.id)
    await update.message.reply_text("✅ Thumbnail tersuai dipadam.")


async def cmd_thumb_mode(update, context) -> None:
    if not _private(update):
        return
    db = await _db_or_reply(update)
    if db is None:
        return
    on = await db.get_thumbnail(update.effective_user.id)
    await update.message.reply_text("🟢 Thumbnail tersuai aktif." if on else "🔴 Tiada thumbnail tersuai.")


# ---------------- words ----------------
async def cmd_set_del_word(update, context) -> None:
    if not _private(update):
        return
    db = await _db_or_reply(update)
    if db is None:
        return
    words = _args(context)
    if not words:
        await update.message.reply_text("Guna: /set_del_word perkataan1 perkataan2 …")
        return
    await db.add_delete_words(update.effective_user.id, words)
    await update.message.reply_text(f"✅ {len(words)} perkataan akan dibuang daripada kapsyen dan nama fail.")


async def cmd_rem_del_word(update, context) -> None:
    if not _private(update):
        return
    db = await _db_or_reply(update)
    if db is None:
        return
    words = _args(context)
    if not words:
        await update.message.reply_text("Guna: /rem_del_word perkataan1 perkataan2 …")
        return
    await db.remove_delete_words(update.effective_user.id, words)
    await update.message.reply_text(f"✅ {len(words)} perkataan dibuang daripada senarai.")


async def cmd_set_repl_word(update, context) -> None:
    if not _private(update):
        return
    db = await _db_or_reply(update)
    if db is None:
        return
    args = _args(context)
    if len(args) < 2:
        await update.message.reply_text("Guna: /set_repl_word <asal> <ganti>")
        return
    await db.set_replace_word(update.effective_user.id, args[0], args[1])
    await update.message.reply_text(f"✅ {args[0]} → {args[1]}")


async def cmd_rem_repl_word(update, context) -> None:
    if not _private(update):
        return
    db = await _db_or_reply(update)
    if db is None:
        return
    args = _args(context)
    if not args:
        await update.message.reply_text("Guna: /rem_repl_word <asal>")
        return
    await db.remove_replace_words(update.effective_user.id, args[:1])
    await update.message.reply_text(f"✅ Penggantian untuk {args[0]} dibuang.")


# ---------------- owner (admin) ----------------
def _is_owner(update) -> bool:
    u = update.effective_user
    return bool(u and access.is_super_owner(u.id, u.username))


async def cmd_users(update, context) -> None:
    if not _is_owner(update):
        await update.message.reply_text(strings.OWNER_ONLY)
        return
    db = await _db_or_reply(update)
    if db is None:
        return
    rows = []
    async for u in db.all_users():
        rows.append({"id": u.get("id"), "name": u.get("name", ""),
                     "logged_in": bool(u.get("session"))})
    buf = io.BytesIO(json.dumps(rows, indent=2, ensure_ascii=False).encode("utf-8"))
    await update.message.reply_document(buf, filename="SaveRestricted_users.json",
                                        caption=f"👥 {len(rows)} pengguna Save Restricted")


async def cmd_broadcast(update, context) -> None:
    if not _is_owner(update):
        await update.message.reply_text(strings.OWNER_ONLY)
        return
    db = await _db_or_reply(update)
    if db is None:
        return
    src = update.message.reply_to_message
    if not src:
        await update.message.reply_text("Balas mesej yang mahu disiarkan dengan /broadcast.")
        return
    sts = await update.message.reply_text("📣 Menyiarkan…")
    ok = bad = 0
    async for u in db.all_users():
        uid = u.get("id")
        if not uid:
            continue
        for _ in range(3):
            try:
                await context.bot.copy_message(chat_id=uid, from_chat_id=src.chat_id, message_id=src.message_id)
                ok += 1
                break
            except RetryAfter as exc:
                import asyncio
                await asyncio.sleep(float(exc.retry_after) + 0.5)
            except (Forbidden, BadRequest, TelegramError):
                bad += 1
                break
    await sts.edit_text(f"📣 Siaran selesai: {ok} berjaya, {bad} gagal.")
