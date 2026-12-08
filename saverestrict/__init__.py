"""Save Restricted features (ported from SAVE-RESTRICT-BOT-V2) for Amoii.

One update receiver: Amoii's python-telegram-bot Application. Pyrogram (pyrofork) is used only as an
on-demand per-user MTProto client. Everything is behind Amoii's allow-list gate (group -1)."""
from __future__ import annotations

import asyncio
import contextlib
import logging

from telegram.error import TelegramError
from telegram.ext import CallbackQueryHandler, CommandHandler

from . import commands, config, links, login, strings
from .db import get_db

logger = logging.getLogger("extract-bot")

HELP_SECTION = strings.HELP_SECTION
START_NOTE = strings.START_NOTE
TMP_PREFIX = links.TMP_PREFIX
SRLink = links.SRLink
fallback_protected = links.fallback_protected

COMMANDS = {
    "userlogin": login.cmd_userlogin,
    "userlogout": login.cmd_userlogout,
    "settings": commands.cmd_settings,
    "commands": commands.cmd_commands,
    "setchat": commands.cmd_setchat,
    "set_caption": commands.cmd_set_caption,
    "see_caption": commands.cmd_see_caption,
    "del_caption": commands.cmd_del_caption,
    "set_thumb": commands.cmd_set_thumb,
    "view_thumb": commands.cmd_view_thumb,
    "see_thumb": commands.cmd_view_thumb,
    "del_thumb": commands.cmd_del_thumb,
    "delete_thumb": commands.cmd_del_thumb,
    "thumb_mode": commands.cmd_thumb_mode,
    "set_del_word": commands.cmd_set_del_word,
    "rem_del_word": commands.cmd_rem_del_word,
    "set_repl_word": commands.cmd_set_repl_word,
    "rem_repl_word": commands.cmd_rem_repl_word,
    "users": commands.cmd_users,
    "broadcast": commands.cmd_broadcast,
}
CALLBACK_PATTERN = r"^sr:"


def register(app, *, send_items=None) -> None:
    """Add handlers to Amoii's Application (group 0, after the allow-list gate)."""
    links.set_bulk_sender(send_items)
    for name, fn in COMMANDS.items():
        app.add_handler(CommandHandler(name, fn))
    app.add_handler(CallbackQueryHandler(commands.on_callback, pattern=CALLBACK_PATTERN))


def available() -> bool:
    return get_db() is not None


def busy_count() -> int:
    return len(links.RUNNING) + len(login.LOGIN_STATE)


async def cancel(update, context) -> bool:
    """/cancel: cancel a pending Save Restricted login or running task first. True if handled."""
    if await login.cancel(update, context):
        return True
    user = update.effective_user
    if user and links.cancel(user.id):
        await update.message.reply_text(strings.TASK_CANCELLED)
        return True
    return False


async def handle_text(update, context) -> bool:
    return await login.handle_text(update, context)


async def try_handle_link(update, context) -> bool:
    return await links.try_handle_link(update, context)


async def on_startup(app) -> None:
    db = get_db()
    if db is None:
        logger.info("Save Restricted: DB_URI tidak ditetapkan; ciri dimatikan")
        return
    try:
        n = await db.total_users_count()
        logger.info("Save Restricted: MongoDB OK (%s pengguna)", n)
    except Exception as exc:  # noqa: BLE001
        logger.error("Save Restricted: MongoDB gagal (%s)", type(exc).__name__)
    ch = config.log_channel()
    if ch:
        with contextlib.suppress(TelegramError):
            await app.bot.send_message(ch, "🤖 Amoii dimulakan (Save Restricted aktif)")


_BG: set = set()


def start_background(app) -> None:
    """Run on_startup without blocking Amoii's start-up (keeps a reference so the task is not GC'd)."""
    if get_db() is None:
        logger.info("Save Restricted: DB_URI tidak ditetapkan; ciri dimatikan")
        return
    task = asyncio.get_running_loop().create_task(on_startup(app))
    _BG.add(task)
    task.add_done_callback(_BG.discard)
