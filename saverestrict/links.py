"""Fetch t.me posts through the user's own logged-in account (on-demand Pyrogram user client) and
send them back through Amoii's bot. Used only when the allowed user has a Save Restricted session."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import shutil
import tempfile
import time
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from telegram.error import RetryAfter, TelegramError, TimedOut

import tlink
from extract import DiskFull, ensure_disk_space, max_upload_bytes
from upload import input_file
from . import config, strings
from .db import get_db
from .login import make_client

logger = logging.getLogger("extract-bot")

TMP_PREFIX = "tgsr_"
MAX_DOWNLOAD_BYTES = 4 * 1024 * 1024 * 1024  # user accounts (premium) can carry up to 4 GB

_LINK_RE = re.compile(
    r"https?://(?:www\.)?(?:t|telegram)\.me/"
    r"(?:(?P<c>c)/(?P<cid>\d+)|(?P<b>b)/(?P<bname>[A-Za-z0-9_]{3,})|(?P<uname>[A-Za-z0-9_]{4,}))"
    r"(?:/\d+)?/(?P<from>\d+)(?:\s*-\s*(?P<to>\d+))?",
)

# user_id -> asyncio.Event (set = cancel requested). One job per user (also while it waits for a slot).
RUNNING: dict[int, asyncio.Event] = {}
_SLOTS: Optional[asyncio.Semaphore] = None  # global limit on concurrent jobs (SR_MAX_JOBS, default 2)
ACTIVE = 0
_bulk_sender: Optional[Callable[..., Awaitable[dict]]] = None


def set_bulk_sender(fn: Optional[Callable[..., Awaitable[dict]]]) -> None:
    """Amoii's _send_items (splits files larger than the upload limit)."""
    global _bulk_sender
    _bulk_sender = fn


@dataclass
class SRLink:
    chat: Any          # int (-100…) or username
    first: int
    last: int
    ref: str


def parse(text: str) -> Optional[SRLink]:
    m = _LINK_RE.search(text or "")
    if not m:
        return None
    first = int(m.group("from"))
    last = int(m.group("to") or first)
    if last < first:
        first, last = last, first
    if m.group("c"):
        chat: Any = int("-100" + m.group("cid"))
        ref = f"t.me/c/{m.group('cid')}"
    elif m.group("b"):
        chat = m.group("bname")
        ref = f"t.me/b/{chat}"
    else:
        chat = m.group("uname")
        ref = f"t.me/{chat}"
    return SRLink(chat=chat, first=first, last=last, ref=ref)


def parse_text(text: str) -> Optional[SRLink]:
    """Link, range (a-b), two links, or "/batch l1 l2" -> SRLink (reuses Amoii's batch parser)."""
    try:
        rng = tlink.parse_batch(text)
    except tlink.LinkError:
        rng = None
    if rng is not None:
        if rng.is_private:
            return SRLink(chat=rng.chat_id, first=rng.start, last=rng.end, ref=f"t.me/c/{rng.internal_id}")
        return SRLink(chat=rng.username, first=rng.start, last=rng.end, ref=f"t.me/{rng.username}")
    return parse(text)


def is_running(user_id: int) -> bool:
    return user_id in RUNNING


def cancel(user_id: int) -> bool:
    ev = RUNNING.get(user_id)
    if ev is None:
        return False
    ev.set()
    return True


def humanbytes(size: float) -> str:
    size = float(size or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.2f} {unit}"
        size /= 1024
    return f"{size:.2f} TB"


def apply_words(text: str, delete_words: list, replace_words: dict) -> str:
    for w in delete_words or []:
        if w:
            text = text.replace(w, "")
    for old, new in (replace_words or {}).items():
        if old:
            text = text.replace(old, new)
    return text


def build_caption(*, custom: Optional[str], filename: str, size: int, original: str,
                  delete_words: list, replace_words: dict) -> str:
    if custom:
        try:
            cap = custom.format(filename=filename, size=humanbytes(size))
        except (KeyError, IndexError, ValueError):
            cap = custom
    else:
        cap = original or ""
    return apply_words(cap, delete_words, replace_words)[:1024]


def media_kind(msg) -> Optional[str]:
    for kind in ("document", "video", "photo", "audio", "voice", "animation", "video_note"):
        if getattr(msg, kind, None):
            return kind
    if getattr(msg, "text", None):
        return "text"
    return None


def _media_size(msg, kind: str) -> int:
    obj = getattr(msg, kind, None)
    return int(getattr(obj, "file_size", 0) or 0)


async def _retry(coro_factory, attempts: int = 5):
    for i in range(attempts):
        try:
            return await coro_factory()
        except RetryAfter as exc:
            await asyncio.sleep(float(exc.retry_after) + 0.5)
        except TimedOut:
            await asyncio.sleep(min(2 * (i + 1), 15))
    return await coro_factory()


async def _get_message(acc, chat, msg_id):
    try:
        return await acc.get_messages(chat, msg_id)
    except Exception as exc:  # noqa: BLE001
        from pyrogram import errors as perr
        if isinstance(exc, (perr.AuthKeyUnregistered, perr.SessionRevoked, perr.UserDeactivated)):
            raise
        if not isinstance(chat, int):
            raise
        # in-memory sessions have no peer cache: load dialogs once so t.me/c/ ids resolve
        async for _ in acc.get_dialogs():
            pass
        return await acc.get_messages(chat, msg_id)


async def _thumb_path(context, acc, user_id: int, msg, kind: str, work: Path) -> Optional[Path]:
    db = get_db()
    thumb_id = await db.get_thumbnail(user_id) if db else None
    if thumb_id:
        with contextlib.suppress(Exception):
            f = await context.bot.get_file(thumb_id)
            dest = work / "custom_thumb.jpg"
            await f.download_to_drive(dest)
            if dest.is_file():
                return dest
    obj = getattr(msg, kind, None)
    thumbs = getattr(obj, "thumbs", None)
    if kind in ("video", "document") and thumbs:
        with contextlib.suppress(Exception):
            p = await acc.download_media(thumbs[0].file_id, file_name=str(work / "thumb.jpg"))
            if p and Path(p).is_file():
                return Path(p)
    return None


async def _send_file(context, chat_id: int, kind: str, path: Path, caption: str, thumb: Optional[Path], msg):
    async def _do():
        # stream from disk: never read the whole file into memory (see upload.py)
        with contextlib.ExitStack() as stack:
            doc = input_file(stack, path)
            tkw = {"thumbnail": input_file(stack, thumb, "thumb.jpg")} if thumb else {}
            common = dict(chat_id=chat_id, caption=caption or None, read_timeout=600, write_timeout=600)
            if kind == "photo":
                return await context.bot.send_photo(photo=doc, **common)
            if kind == "video":
                v = msg.video
                return await context.bot.send_video(video=doc, duration=getattr(v, "duration", None),
                                                    width=getattr(v, "width", None),
                                                    height=getattr(v, "height", None),
                                                    supports_streaming=True, **tkw, **common)
            if kind == "audio":
                return await context.bot.send_audio(audio=doc, **tkw, **common)
            return await context.bot.send_document(document=doc, **tkw, **common)
    return await _retry(_do)


async def _copy_to_dump(context, user_id: int, sent) -> None:
    db = get_db()
    dump = await db.get_dump_chat(user_id) if db else None
    if not dump or sent is None:
        return
    with contextlib.suppress(TelegramError):
        await context.bot.copy_message(chat_id=dump, from_chat_id=sent.chat_id, message_id=sent.message_id)


async def fetch_one(context, acc, user_id: int, chat_id: int, link: SRLink, msg_id: int,
                    cancel_ev: asyncio.Event, status) -> bool:
    """Fetch one post via the user account and send it via the bot. Returns True if something was sent."""
    db = get_db()
    msg = await _get_message(acc, link.chat, msg_id)
    if msg is None or getattr(msg, "empty", False):
        return False
    kind = media_kind(msg)
    if kind is None:
        return False
    if kind == "text":
        text = getattr(msg.text, "html", None) or str(msg.text)
        sent = await _retry(lambda: context.bot.send_message(chat_id, text[:4096], parse_mode="HTML"))
        await _copy_to_dump(context, user_id, sent)
        return True
    size = _media_size(msg, kind)
    if size and size > MAX_DOWNLOAD_BYTES:
        await context.bot.send_message(chat_id, strings.TOO_LARGE)
        return False
    if size:
        ensure_disk_space(Path(tempfile.gettempdir()), size, "muat turun")  # raises DiskFull
    work = Path(tempfile.mkdtemp(prefix=TMP_PREFIX))
    try:
        last = {"t": 0.0}

        async def _progress(current, total):
            if cancel_ev.is_set():
                acc.stop_transmission()
            now = time.monotonic()
            if status is not None and total and now - last["t"] > 5:
                last["t"] = now
                with contextlib.suppress(TelegramError):
                    await status.edit_text(f"⬇️ Memuat turun #{msg_id}: {current * 100 / total:.0f}% "
                                           f"({humanbytes(current)} / {humanbytes(total)})")

        path = await acc.download_media(msg, file_name=str(work) + "/", progress=_progress)
        if cancel_ev.is_set() or not path:
            return False
        path = Path(path)
        dw = await db.get_delete_words(user_id) if db else []
        rw = await db.get_replace_words(user_id) if db else {}
        new_name = apply_words(path.name, dw, rw).strip() or path.name
        if new_name != path.name:
            target = path.with_name(new_name)
            path.rename(target)
            path = target
        caption = build_caption(
            custom=await db.get_caption(user_id) if db else None,
            filename=path.name, size=path.stat().st_size,
            original=str(msg.caption) if getattr(msg, "caption", None) else "",
            delete_words=dw, replace_words=rw,
        )
        if status is not None:
            with contextlib.suppress(TelegramError):
                await status.edit_text(f"⬆️ Memuat naik #{msg_id}…")
        if path.stat().st_size > max_upload_bytes() and _bulk_sender is not None:
            res = await _bulk_sender(context, chat_id, [(path, caption or path.name)], work_dir=work)
            return bool(res.get("sent"))
        thumb = await _thumb_path(context, acc, user_id, msg, kind, work)
        send_kind = kind if kind in ("photo", "video", "audio") else "document"
        sent = await _send_file(context, chat_id, send_kind, path, caption, thumb, msg)
        await _copy_to_dump(context, user_id, sent)
        return True
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _slots() -> asyncio.Semaphore:
    global _SLOTS
    if _SLOTS is None:
        _SLOTS = asyncio.Semaphore(config.max_jobs())
    return _SLOTS


async def _acquire_slot(cancel_ev: asyncio.Event, status) -> bool:
    """Wait for a global job slot. False if cancelled while waiting."""
    global ACTIVE
    sem = _slots()
    told = False
    while True:
        if cancel_ev.is_set():
            return False
        try:
            await asyncio.wait_for(sem.acquire(), timeout=2)
            ACTIVE += 1
            return True
        except asyncio.TimeoutError:
            if not told and status is not None:
                told = True
                with contextlib.suppress(TelegramError):
                    await status.edit_text(strings.QUEUED.format(n=ACTIVE))


def _release_slot() -> None:
    global ACTIVE
    ACTIVE = max(0, ACTIVE - 1)
    _slots().release()


async def process_range(bot, user_id: int, chat_id: int, link: SRLink, session: str, reply=None) -> str:
    """Fetch link.first..link.last through the user's session and send them to chat_id via the bot.
    Returns "busy" if this user already has a job, else "done"."""
    if user_id in RUNNING:  # check + set without an await in between: one job per user
        return "busy"
    cancel_ev = asyncio.Event()
    RUNNING[user_id] = cancel_ev
    context = types.SimpleNamespace(bot=bot)

    async def say(text: str):
        return await (reply(text) if reply is not None else bot.send_message(chat_id, text))

    acc = None
    status = None
    got_slot = False
    ok = fail = 0
    try:
        status = await say("⏳ Mengambil post melalui akaun anda…")
        if not await _acquire_slot(cancel_ev, status):
            with contextlib.suppress(TelegramError):
                await status.edit_text(strings.TASK_CANCELLED)
            return "done"
        got_slot = True
        acc = make_client(f"sr_{user_id}", session_string=session)
        try:
            await acc.connect()
        except Exception as exc:  # noqa: BLE001
            logger.info("Save Restricted: sambung akaun gagal (%s)", type(exc).__name__)
            with contextlib.suppress(TelegramError):
                await status.edit_text(strings.SESSION_EXPIRED)
            return "done"
        for mid in range(link.first, link.last + 1):
            if cancel_ev.is_set():
                break
            try:
                if await fetch_one(context, acc, user_id, chat_id, link, mid, cancel_ev, status):
                    ok += 1
                else:
                    fail += 1
                    if link.first == link.last and not cancel_ev.is_set():
                        await say(strings.NOT_FOUND.format(ref=f"{link.ref}/{mid}"))
            except DiskFull as exc:
                fail += 1
                with contextlib.suppress(TelegramError):
                    await say(f"⚠️ {exc}")
            except Exception as exc:  # noqa: BLE001
                fail += 1
                from pyrogram import errors as perr
                if isinstance(exc, (perr.AuthKeyUnregistered, perr.SessionRevoked, perr.UserDeactivated)):
                    await say(strings.SESSION_EXPIRED)
                    break
                if isinstance(exc, perr.FloodWait):
                    await asyncio.sleep(int(getattr(exc, "value", 5) or 5) + 1)
                    continue
                logger.info("Save Restricted: post %s gagal (%s)", mid, type(exc).__name__)
                text = strings.NOT_FOUND.format(ref=f"{link.ref}/{mid}")
                if config.error_message():
                    text += f"\n{type(exc).__name__}: {exc}"
                with contextlib.suppress(TelegramError):
                    await say(text)
            await asyncio.sleep(1 if link.first != link.last else 0)
        with contextlib.suppress(TelegramError):
            if cancel_ev.is_set():
                await status.edit_text(strings.TASK_CANCELLED)
            elif link.first != link.last:
                await status.edit_text(strings.DONE_RANGE.format(ok=ok, fail=fail))
            else:
                await status.delete()
        return "done"
    finally:
        RUNNING.pop(user_id, None)
        if got_slot:
            _release_slot()
        if acc is not None:
            with contextlib.suppress(Exception):
                await acc.disconnect()


async def fallback_protected(bot, user_id: int, chat_id: int, link: SRLink, reply=None) -> str:
    """Amoii hit protected content: use the user's Save Restricted session if there is one.
    Returns "done", "busy", "nosession" (user must /userlogin) or "unavailable" (no database)."""
    db = get_db()
    if db is None:
        return "unavailable"
    session = await db.get_session(user_id)
    logger.info("Save Restricted: protected-content fallback user=%s session=%s", user_id, "yes" if session else "no")
    if not session:
        return "nosession"
    return await process_range(bot, user_id, chat_id, link, session, reply)


async def try_handle_link(update, context) -> bool:
    """Handle a t.me link with the user's own session. Returns False (Amoii's path continues) when
    there is no link, the DB is unavailable, or the user has no Save Restricted session."""
    msg, user, chat = update.message, update.effective_user, update.effective_chat
    if not msg or not user or not msg.text or getattr(chat, "type", None) != "private":
        return False
    link = parse_text(msg.text)
    if link is None:
        return False
    db = get_db()
    if db is None:
        logger.info("Save Restricted: link from user=%s but DB unavailable", user.id)
        return False
    session = await db.get_session(user.id)
    logger.info("Save Restricted: link from user=%s session=%s", user.id, "yes" if session else "no")
    if not session:
        return False
    if await process_range(context.bot, user.id, chat.id, link, session, msg.reply_text) == "busy":
        await msg.reply_text(strings.TASK_BUSY)
    return True
