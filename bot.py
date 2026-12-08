#!/usr/bin/env python3
"""Telegram bot: extract archives and send ALL files back (Bahasa Melayu)."""

from __future__ import annotations

import asyncio
import collections
import contextlib
import json
import logging
import os
import shutil
import tempfile
from pathlib import Path
from typing import Optional

from telegram import (
    Document, InlineKeyboardButton, InlineKeyboardMarkup, InputFile, InputMediaAudio,
    InputMediaPhoto, InputMediaVideo, Update,
)
from telegram.constants import ChatAction
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError, TimedOut
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)
from telegram.request import HTTPXRequest

import httpx

import access
import saverestrict
from upload import input_file, open_upload
import media as mediamod
import tlink
import user_session
import voice as voicemod
import videonote as vnmod
from extract import (
    DiskFull,
    ExtractError,
    PasswordRequired,
    detect_format,
    extract_archive,
    free_disk_bytes,
    max_download_bytes,
    max_upload_bytes,
    split_file_to_volumes,
    split_part_bytes,
    using_local_api,
)

# Logging — never log the token
logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("extract-bot")


class _RedactTokenFilter(logging.Filter):
    """Strip bot token from any log record (httpx logs full URLs)."""

    def filter(self, record: logging.LogRecord) -> bool:
        token = os.environ.get("TELEGRAM_EXTRACT_BOT_TOKEN", "")
        if not token:
            return True
        try:
            msg = record.getMessage()
        except Exception:
            return True
        if token in msg:
            record.msg = msg.replace(token, "[REDACTED]")
            record.args = ()
        return True


def _install_log_redaction() -> None:
    filt = _RedactTokenFilter()
    root = logging.getLogger()
    root.addFilter(filt)
    for h in root.handlers:
        h.addFilter(filt)
    logging.getLogger("httpx").addFilter(filt)
    logging.getLogger("httpcore").addFilter(filt)


_install_log_redaction()


def _limits_help_lines() -> str:
    dl = max_download_bytes()
    ul = max_upload_bytes()
    mode = "local Bot API" if using_local_api() else "cloud Bot API"
    dl_line = f"• Muat turun arkib: maks {_fmt_size(dl)}\n" if dl else "• Muat turun arkib: tiada had\n"
    return (
        f"• Mod: {mode}\n"
        + dl_line
        + f"• Muat naik setiap fail: maks {_fmt_size(ul)}\n"
        f"• Fail lebih besar daripada had muat naik → dipecah kepada bahagian "
        f"(~{_fmt_size(split_part_bytes())})\n"
        f"• Tiada had bilangan fail; semua fail dihantar satu persatu\n"
        f"• Tiada had saiz ekstrak tetap — semakan ruang cakera sahaja\n"
        f"• Dilindungi path traversal (zip-slip)"
    )


START_TEXT = """♾️ *Download Tanpa Had* | Batch Download
👋 Selamat datang ke *Bot Ekstrak Arkib*!

Hantar fail arkib sebagai *dokumen*, dan saya akan ekstrak serta hantar balik *semua* fail di dalamnya. Tiada had saiz — fail melebihi 2GB dipecah automatik. Foto, video, audio dan GIF dihantar balik sebagai *media* (album bila banyak), fail lain sebagai dokumen.

*Format disokong:*
ZIP · RAR · 7z · TAR · TAR.GZ/TGZ · TAR.BZ2 · TAR.XZ · GZ

*Kata laluan:*
• Letak kata laluan dalam *caption* fail, ATAU
• Jika arkib berkunci, saya akan minta kata laluan — balas dengan teks.

*Link post Telegram:*
• Public: https://t.me/namachannel/123
• Peribadi (t.me/c/…): https://t.me/c/1234567890/123 — @AmoiibOT sebagai ahli/admin, *atau* (pemilik) `/login` akaun jika bot tiada dalam chat. Kandungan *tidak* dilindungi.

*Batch download:*
• Julat public: https://t.me/namachannel/1-500
• Julat peribadi: https://t.me/c/1234567890/1-500
• Atau 2 link (pertama & terakhir) dalam satu mesej
• Atau /batch <link pertama> <link terakhir>
• Kawal: butang ⏸ Pause / ▶️ Sambung / ⏹ Stop, atau /pause, /sambung, /cancel

_Kandungan dilindungi (Restrict Saving Content) tidak disalin oleh bot. Untuk mengambilnya melalui akaun Telegram anda sendiri, taip /userlogin (DM). Untuk t.me/c/…, masukkan @AmoiibOT sebagai ahli/admin, atau (pemilik, DM) taip /login._

Taip /help untuk maklumat had & tip.
"""


def _help_text() -> str:
    return f"""📖 *Bantuan — Bot Ekstrak Arkib*

1. Hantar arkib sebagai *dokumen* (bukan foto/media).
2. Saya muat turun, ekstrak, dan hantar *setiap* fail semula.
3. Laluan relatif fail dipaparkan dalam *caption*.

*Had Telegram & bot:*
{_limits_help_lines()}

*Kata laluan:*
• Caption pada fail = kata laluan, atau
• Balas mesej permintaan kata laluan dengan teks kata laluan

*Link post Telegram:*
• Public: https://t.me/namachannel/123
• Peribadi: https://t.me/c/1234567890/123 (dan julat / 2 link / /batch)
• @AmoiibOT sebagai ahli/admin, *atau* (pemilik, DM) `/login` akaun jika bot tiada dalam chat
• Kandungan dilindungi (Restrict Saving Content): bot tidak menyalinnya; guna /userlogin untuk ambil melalui akaun anda sendiri

*Perintah:*
/start — mula
/help — bantuan ini
/batch — muat turun julat post (public atau t.me/c/…)
/login — log masuk akaun Telegram (pemilik, DM sahaja)
/akaun — status akaun log masuk
/logout — log keluar dan padam sesi
/izin — urus senarai pengguna (pemilik sahaja)

*Voice note:* hantar fail audio (MP3, M4A, WAV, OGG…) dan saya hantar balik sebagai voice note Telegram.
*Video bulat:* hantar video, saya tukar jadi video bulat (60 s pertama). Caption *semua* = pecah setiap 60 s (maks 20). Caption *asal* = jangan tukar.
"""


def _token() -> str:
    token = os.environ.get("TELEGRAM_EXTRACT_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("TELEGRAM_EXTRACT_BOT_TOKEN tidak ditetapkan.")
    return token


async def gate_access(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Ignore all updates from anyone not on the allow-list. Runs in group -1."""
    user = update.effective_user
    if user is None or user.is_bot:
        raise ApplicationHandlerStop
    if access.is_allowed(user.id, user.username):
        return
    raise ApplicationHandlerStop


_IZIN_USAGE = (
    "*Perintah /izin* (pemilik sahaja)\n"
    "/izin list — senarai pengguna dibenarkan\n"
    "/izin add <id|@username> — tambah (atau balas mesej seseorang)\n"
    "/izin remove <id|@username> — buang (atau balas mesej seseorang)"
)


async def cmd_izin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    user = update.effective_user
    if not msg or not user:
        return
    if not access.is_super_owner(user.id, user.username):
        await msg.reply_text("Hanya pemilik boleh guna /izin.")
        return
    args = list(context.args or [])
    action = args[0].lower() if args else ""
    reply = msg.reply_to_message.from_user if msg.reply_to_message else None
    if action in ("", "help", "bantuan"):
        await msg.reply_text(_IZIN_USAGE, parse_mode="Markdown")
        return
    if action == "list":
        await msg.reply_text(access.format_list(), parse_mode="Markdown")
        return
    if action in ("add", "tambah", "remove", "rm", "buang", "padam"):
        token = args[1] if len(args) > 1 else ""
        uid, uname, err = access.parse_target(
            token,
            reply_user_id=(reply.id if reply else None),
            reply_username=(reply.username if reply else None),
        )
        if err:
            await msg.reply_text(err)
            return
        if action in ("add", "tambah"):
            await msg.reply_text(access.add_allowed(uid, uname))
        else:
            await msg.reply_text(access.remove_allowed(uid, uname))
        return
    await msg.reply_text(_IZIN_USAGE, parse_mode="Markdown")


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(START_TEXT, parse_mode="Markdown")
        await update.message.reply_text(saverestrict.START_NOTE)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(_help_text(), parse_mode="Markdown")
        await update.message.reply_text(saverestrict.HELP_SECTION, disable_web_page_preview=True)


def _pending(context: ContextTypes.DEFAULT_TYPE) -> dict:
    return context.application.bot_data.setdefault("pending_password", {})


async def _send_with_retry(coro_factory, *, label: str, max_attempts: int = 6):
    """Call coro_factory() with RetryAfter / TimedOut handling."""
    attempt = 0
    while True:
        attempt += 1
        try:
            return await coro_factory()
        except RetryAfter as exc:
            wait = float(exc.retry_after) + 0.5
            logger.warning("RetryAfter on %s — sleep %.1fs", label, wait)
            await asyncio.sleep(wait)
            if attempt >= max_attempts:
                raise
        except TimedOut:
            logger.warning("TimedOut on %s — retry %s", label, attempt)
            await asyncio.sleep(min(2 * attempt, 15))
            if attempt >= max_attempts:
                raise


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if not msg or not msg.document:
        return
    doc: Document = msg.document
    user = update.effective_user
    chat = update.effective_chat
    if not user or not chat:
        return

    await asyncio.to_thread(_sweep_stale)
    filename = doc.file_name or "arkib.bin"
    file_size = doc.file_size or 0
    dl_limit = max_download_bytes()

    if dl_limit and file_size and file_size > dl_limit:
        await msg.reply_text(
            f"❌ Fail terlalu besar ({_fmt_size(file_size)}). "
            f"Had muat turun ialah {_fmt_size(dl_limit)}. "
            "Sila hantar arkib yang lebih kecil, atau guna pelayan Bot API tempatan."
        )
        return

    fmt = detect_format(filename)
    if not fmt and voicemod.is_audio(filename, doc.mime_type):
        await _handle_audio_to_voice(update, context, doc.file_id, filename, file_size)
        return
    if not fmt and vnmod.is_video(filename, doc.mime_type):
        await _handle_video_to_note(update, context, doc.file_id, filename, file_size, msg.caption)
        return
    if not fmt:
        await msg.reply_text(
            "❌ Format tidak dikenali. Hantar ZIP, RAR, 7z, TAR, TAR.GZ/TGZ, "
            "TAR.BZ2, TAR.XZ atau GZ sebagai dokumen."
        )
        return

    # Disk: need room for archive download + generous extract headroom
    needed = max(file_size or 0, 1) * 3  # archive + ~2x extract estimate
    free = free_disk_bytes(Path(tempfile.gettempdir()))
    if free < needed + 512 * 1024 * 1024:
        await msg.reply_text(
            f"❌ Ruang cakera tidak mencukupi. "
            f"Perlu ~{_fmt_size(needed)}, tersedia {_fmt_size(free)}."
        )
        return

    password = (msg.caption or "").strip() or None
    status = await msg.reply_text("⏳ Memuat turun arkib…")

    work_dir = Path(tempfile.mkdtemp(prefix="tgextract_"))
    archive_path = work_dir / filename

    try:
        await context.bot.send_chat_action(chat.id, ChatAction.UPLOAD_DOCUMENT)

        async def _dl():
            tg_file = await context.bot.get_file(doc.file_id)
            if using_local_api() and tg_file.file_path and os.path.isabs(tg_file.file_path):
                # Local server: file already on disk — move it (no copy, frees server cache)
                _move_local_file(tg_file.file_path, archive_path)
            else:
                await tg_file.download_to_drive(custom_path=str(archive_path))

        await _send_with_retry(_dl, label=f"download:{filename}")
    except TelegramError as exc:
        shutil.rmtree(work_dir, ignore_errors=True)
        err = str(exc).lower()
        if "file is too big" in err or "too large" in err:
            await status.edit_text(
                f"❌ Fail terlalu besar untuk dimuat turun "
                f"(had {_fmt_size(dl_limit)})."
            )
        else:
            await status.edit_text(f"❌ Gagal muat turun: {exc}")
        return
    except Exception as exc:
        shutil.rmtree(work_dir, ignore_errors=True)
        logger.exception("download failed")
        await status.edit_text(f"❌ Gagal muat turun: {exc}")
        return

    try:
        actual = archive_path.stat().st_size
        if dl_limit and actual > dl_limit:
            shutil.rmtree(work_dir, ignore_errors=True)
            await status.edit_text(
                f"❌ Fail terlalu besar ({_fmt_size(actual)}). "
                f"Had: {_fmt_size(dl_limit)}."
            )
            return
    except OSError:
        pass

    await _do_extract_and_send(
        update=update,
        context=context,
        status_message=status,
        work_dir=work_dir,
        archive_path=archive_path,
        filename=filename,
        password=password,
        user_id=user.id,
    )



# ---------- audio -> voice note ----------
async def handle_audio(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if not msg or not msg.audio:
        return
    a = msg.audio
    await _handle_audio_to_voice(update, context, a.file_id, a.file_name or "audio.mp3", a.file_size or 0)


async def _handle_audio_to_voice(update: Update, context: ContextTypes.DEFAULT_TYPE,
                                 file_id: str, filename: str, file_size: int) -> None:
    msg = update.message
    chat = update.effective_chat
    if not msg or not chat:
        return
    await asyncio.to_thread(_sweep_stale)
    dl_limit = max_download_bytes()
    if dl_limit and file_size and file_size > dl_limit:
        await msg.reply_text(f"❌ Fail audio terlalu besar ({_fmt_size(file_size)}). Had: {_fmt_size(dl_limit)}.")
        return
    if not voicemod.ffmpeg_available():
        await msg.reply_text("❌ Penukar audio (ffmpeg) tiada pada pelayan.")
        return
    free = free_disk_bytes(Path(tempfile.gettempdir()))
    if free < max(file_size, 1) * 2 + 256 * 1024 * 1024:
        await msg.reply_text(f"❌ Ruang cakera tidak mencukupi (tersedia {_fmt_size(free)}).")
        return
    status = await msg.reply_text("🎙️ Menukar audio kepada voice note…")
    work_dir = Path(tempfile.mkdtemp(prefix="tgvoice_"))
    src = work_dir / ("in" + (Path(filename).suffix.lower() or ".bin"))
    try:
        async def _dl():
            tg_file = await context.bot.get_file(file_id)
            if using_local_api() and tg_file.file_path and os.path.isabs(tg_file.file_path):
                _move_local_file(tg_file.file_path, src)
            else:
                await tg_file.download_to_drive(custom_path=str(src))
        await _send_with_retry(_dl, label=f"download:{filename}")
        parts = await asyncio.to_thread(voicemod.convert, src, work_dir / "out")
        with contextlib.suppress(OSError):
            src.unlink()
        n = len(parts)
        for i, part in enumerate(parts, 1):
            cap = (f"🎙️ {filename}" + (f" ({i}/{n})" if n > 1 else ""))[:1024]
            dur = await asyncio.to_thread(voicemod.probe_duration, part)

            async def _do(part=part, cap=cap, dur=dur):
                with contextlib.suppress(TelegramError):
                    await context.bot.send_chat_action(chat.id, ChatAction.RECORD_VOICE)
                with open_upload(part) as up:
                    kw = {"duration": dur} if dur else {}
                    await context.bot.send_voice(chat_id=chat.id, voice=up,
                                                 caption=cap, **kw, **_timeouts())
            await _send_with_retry(_do, label=f"send_voice:{part.name}")
        with contextlib.suppress(TelegramError):
            await status.edit_text(f"✅ Siap: {n} voice note dihantar." if n > 1 else "✅ Voice note dihantar.")
    except voicemod.VoiceError as exc:
        with contextlib.suppress(TelegramError):
            await status.edit_text(f"❌ Gagal tukar audio: {exc}")
    except Exception as exc:  # noqa: BLE001
        logger.exception("voice conversion failed")
        with contextlib.suppress(TelegramError):
            await status.edit_text(f"❌ Gagal hantar voice note: {exc}")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)



# ---------- video -> round video note ----------
async def handle_video(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if not msg or not msg.video:
        return
    v = msg.video
    await _handle_video_to_note(update, context, v.file_id, v.file_name or "video.mp4", v.file_size or 0, msg.caption)


async def _handle_video_to_note(update: Update, context: ContextTypes.DEFAULT_TYPE, file_id: str,
                                filename: str, file_size: int, caption: Optional[str]) -> None:
    msg = update.message
    chat = update.effective_chat
    if not msg or not chat:
        return
    mode = vnmod.caption_mode(caption)
    if mode == "skip":
        await msg.reply_text("👌 Video dibiarkan seperti asal (tidak ditukar).")
        return
    await asyncio.to_thread(_sweep_stale)
    dl_limit = max_download_bytes()
    if dl_limit and file_size and file_size > dl_limit:
        await msg.reply_text(f"❌ Video terlalu besar ({_fmt_size(file_size)}). Had: {_fmt_size(dl_limit)}.")
        return
    if not voicemod.ffmpeg_available():
        await msg.reply_text("❌ Penukar video (ffmpeg) tiada pada pelayan.")
        return
    free = free_disk_bytes(Path(tempfile.gettempdir()))
    if free < max(file_size, 1) + 256 * 1024 * 1024:
        await msg.reply_text(f"❌ Ruang cakera tidak mencukupi (tersedia {_fmt_size(free)}).")
        return
    status = await msg.reply_text("⭕ Menukar video kepada video bulat…")
    work_dir = Path(tempfile.mkdtemp(prefix="tgvoice_"))
    src = work_dir / ("in" + (Path(filename).suffix.lower() or ".mp4"))
    try:
        async def _dl():
            tg_file = await context.bot.get_file(file_id)
            if using_local_api() and tg_file.file_path and os.path.isabs(tg_file.file_path):
                _move_local_file(tg_file.file_path, src)
            else:
                await tg_file.download_to_drive(custom_path=str(src))
        await _send_with_retry(_dl, label=f"download:{filename}")
        parts, dur = await asyncio.to_thread(vnmod.convert, src, work_dir / "out", mode)
        with contextlib.suppress(OSError):
            src.unlink()
        for part in parts:
            pdur = await asyncio.to_thread(voicemod.probe_duration, part)

            async def _do(part=part, pdur=pdur):
                with contextlib.suppress(TelegramError):
                    await context.bot.send_chat_action(chat.id, ChatAction.RECORD_VIDEO_NOTE)
                with open_upload(part) as up:
                    kw = {"duration": min(pdur, 60)} if pdur else {}
                    await context.bot.send_video_note(chat_id=chat.id, video_note=up,
                                                      length=vnmod.SIZE, **kw, **_timeouts())
            await _send_with_retry(_do, label=f"send_video_note:{part.name}")
        n = len(parts)
        done = f"✅ {n} video bulat dihantar." if n > 1 else "✅ Video bulat dihantar."
        if dur and dur > vnmod.MAX_SECONDS:
            if mode == "split":
                covered = min(dur, n * vnmod.MAX_SECONDS)
                done += f" Video asal {int(dur)} s dipecah setiap 60 s."
                if covered < dur:
                    done += f" Had {vnmod.MAX_PARTS} bahagian, baki selepas {int(covered)} s tidak dihantar."
            else:
                done += (f" Video asal {int(dur)} s, hanya 60 s pertama diambil (had video bulat). "
                         "Hantar semula dengan caption *semua* untuk pecah ikut 60 s.")
        with contextlib.suppress(TelegramError):
            await status.edit_text(done, parse_mode="Markdown")
    except vnmod.VideoNoteError as exc:
        with contextlib.suppress(TelegramError):
            await status.edit_text(f"❌ Gagal tukar video: {exc}")
    except Exception as exc:  # noqa: BLE001
        logger.exception("video note failed")
        with contextlib.suppress(TelegramError):
            await status.edit_text(f"❌ Gagal hantar video bulat: {exc}")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


async def _do_extract_and_send(
    *,
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    status_message,
    work_dir: Path,
    archive_path: Path,
    filename: str,
    password: Optional[str],
    user_id: int,
) -> None:
    out_dir = work_dir / "out"
    try:
        await status_message.edit_text("📦 Mengekstrak arkib…")
        result = await asyncio.to_thread(
            extract_archive, archive_path, out_dir, password, filename
        )
    except PasswordRequired:
        _pending(context)[user_id] = {
            "work_dir": str(work_dir),
            "archive_path": str(archive_path),
            "filename": filename,
            "chat_id": update.effective_chat.id if update.effective_chat else None,
            "status_id": status_message.message_id,
        }
        await status_message.edit_text(
            "🔐 Arkib ini dilindungi kata laluan.\n"
            "Sila balas dengan kata laluan (mesej teks seterusnya)."
        )
        return
    except DiskFull as exc:
        shutil.rmtree(work_dir, ignore_errors=True)
        _pending(context).pop(user_id, None)
        await status_message.edit_text(f"⛔ {exc}")
        return
    except ExtractError as exc:
        shutil.rmtree(work_dir, ignore_errors=True)
        _pending(context).pop(user_id, None)
        await status_message.edit_text(f"❌ {exc}")
        return
    except Exception as exc:
        logger.exception("extract failed")
        shutil.rmtree(work_dir, ignore_errors=True)
        _pending(context).pop(user_id, None)
        await status_message.edit_text(f"❌ Ralat semasa ekstrak: {exc}")
        return

    _pending(context).pop(user_id, None)

    if not result.files:
        shutil.rmtree(work_dir, ignore_errors=True)
        await status_message.edit_text("ℹ️ Arkib kosong — tiada fail untuk dihantar.")
        return

    await status_message.edit_text(
        f"✅ Diekstrak {len(result.files)} fail "
        f"({_fmt_size(result.total_bytes)}). Menghantar semua…"
    )

    chat_id = update.effective_chat.id
    items = []
    for rel in result.files:
        full = result.out_dir / rel
        items.append((full, str(rel).replace("\\", "/")))
    total = len(result.files)

    async def _progress(done: int, ok: int, bad: int) -> None:
        try:
            await status_message.edit_text(f"📤 Menghantar… {done}/{total} (berjaya {ok}, gagal {bad})")
        except TelegramError:
            pass

    res = await _send_items(context, chat_id, items, work_dir=work_dir, on_progress=_progress)
    sent, failed, split_sent = res["sent"], res["failed"], res["split_parts"]

    summary = (
        f"🏁 Selesai. Dihantar {sent}/{len(result.files)} fail."
    )
    if split_sent:
        summary += f" ({split_sent} bahagian pecahan)."
    if failed:
        summary += f" {failed} gagal."
    await context.bot.send_message(chat_id, summary)

    shutil.rmtree(work_dir, ignore_errors=True)


async def _send_one_document(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    path: Path,
    *,
    caption: str,
) -> bool:
    write_to = 600 if using_local_api() else 180

    async def _do():
        await context.bot.send_chat_action(chat_id, ChatAction.UPLOAD_DOCUMENT)
        with open_upload(path) as up:
            await context.bot.send_document(
                chat_id=chat_id,
                document=up,
                caption=caption[:1024],
                write_timeout=write_to,
                read_timeout=write_to,
                connect_timeout=60,
            )

    try:
        await _send_with_retry(_do, label=f"send:{path.name}")
        return True
    except TelegramError as exc:
        logger.warning("send_document failed for %s: %s", path.name, exc)
        try:
            await context.bot.send_message(
                chat_id,
                f"⚠️ Gagal hantar `{caption}`: {exc}",
                parse_mode="Markdown",
            )
        except TelegramError:
            pass
        return False



# ---------- media sending (photos/videos/audio/gif as media, never as document) ----------
_ACTION = {"photo": ChatAction.UPLOAD_PHOTO, "video": ChatAction.UPLOAD_VIDEO, "animation": ChatAction.UPLOAD_VIDEO,
           "audio": ChatAction.UPLOAD_VOICE}


def _timeouts() -> dict:
    t = 600 if using_local_api() else 180
    return {"write_timeout": t, "read_timeout": t, "connect_timeout": 60}


async def _send_as_media(context, chat_id: int, path: Path, kind: str, caption: str) -> None:
    """One media send (raises TelegramError on failure)."""
    cap = caption[:1024]

    async def _do():
        with contextlib.suppress(TelegramError):
            await context.bot.send_chat_action(chat_id, _ACTION.get(kind, ChatAction.UPLOAD_DOCUMENT))
        with open_upload(path) as f:
            if kind == "photo":
                await context.bot.send_photo(chat_id=chat_id, photo=f, caption=cap, **_timeouts())
            elif kind == "video":
                meta = await asyncio.to_thread(mediamod.probe_video, path)
                await context.bot.send_video(chat_id=chat_id, video=f, caption=cap, supports_streaming=True, **meta, **_timeouts())
            elif kind == "animation":
                await context.bot.send_animation(chat_id=chat_id, animation=f, caption=cap, **_timeouts())
            elif kind == "audio":
                await context.bot.send_audio(chat_id=chat_id, audio=f, caption=cap, **_timeouts())
            else:
                raise ValueError(kind)

    await _send_with_retry(_do, label=f"send_{kind}:{path.name}")


async def _send_media_file(context, chat_id: int, path: Path, *, caption: str, kind: Optional[str] = None) -> bool:
    """Send a file as media when it is a media type; document only as the last resort."""
    kind = kind if kind is not None else mediamod.kind_of(path)
    if kind is None:
        return await _send_one_document(context, chat_id, path, caption=caption)
    if kind == "photo" and not mediamod.photo_ok(path):
        small = await asyncio.to_thread(mediamod.compress_photo, path, path.with_name(path.stem + ".tg.jpg"))
        if small is not None:
            try:
                await _send_as_media(context, chat_id, small, "photo", caption)
                return True
            except TelegramError as exc:
                logger.warning("send_photo (compressed) failed for %s: %s", path.name, exc)
            finally:
                small.unlink(missing_ok=True)
        return await _send_one_document(context, chat_id, path, caption=caption)
    try:
        await _send_as_media(context, chat_id, path, kind, caption)
        return True
    except TelegramError as exc:
        logger.warning("send %s failed for %s: %s — fallback", kind, path.name, exc)
    if kind == "photo":
        small = await asyncio.to_thread(mediamod.compress_photo, path, path.with_name(path.stem + ".tg.jpg"))
        if small is not None:
            try:
                await _send_as_media(context, chat_id, small, "photo", caption)
                return True
            except TelegramError as exc:
                logger.warning("send_photo (compressed) failed for %s: %s", path.name, exc)
            finally:
                small.unlink(missing_ok=True)
    elif kind == "animation":
        try:
            await _send_as_media(context, chat_id, path, "video", caption)
            return True
        except TelegramError:
            pass
    return await _send_one_document(context, chat_id, path, caption=caption)


async def _send_media_group(context, chat_id: int, group: list) -> int:
    """Send 2..10 photos/videos (album) or audios as one media group. Falls back to one by
    one (still as media) if Telegram refuses the group. Returns number of files sent."""
    try:
        async def _do():
            with contextlib.ExitStack() as stack:
                items = []
                for path, caption, kind in group:
                    f = input_file(stack, path, attach=True)
                    cap = caption[:1024]
                    if kind == "photo":
                        items.append(InputMediaPhoto(media=f, caption=cap))
                    elif kind == "video":
                        meta = await asyncio.to_thread(mediamod.probe_video, path)
                        items.append(InputMediaVideo(media=f, caption=cap, supports_streaming=True, **meta))
                    else:
                        items.append(InputMediaAudio(media=f, caption=cap))
                with contextlib.suppress(TelegramError):
                    await context.bot.send_chat_action(chat_id, _ACTION.get(group[0][2], ChatAction.UPLOAD_PHOTO))
                await context.bot.send_media_group(chat_id=chat_id, media=items, **_timeouts())

        await _send_with_retry(_do, label=f"send_group:{len(group)}")
        return len(group)
    except TelegramError as exc:
        logger.warning("send_media_group failed (%s items): %s — one by one", len(group), exc)
    n = 0
    for path, caption, kind in group:
        if await _send_media_file(context, chat_id, Path(path), caption=caption, kind=kind):
            n += 1
        await asyncio.sleep(0.35)
    return n


async def _send_items(context, chat_id: int, items: list, *, work_dir: Optional[Path] = None,
                      on_progress=None, pause: float = 0.35, progress_every: int = 25) -> dict:
    """Send (path, caption) items in order: albums for consecutive photos/videos, media for
    other media files, documents only for non-media files and split parts of huge files."""
    ul_limit = max_upload_bytes()
    res = {"sent": 0, "failed": 0, "split_parts": 0}
    done = 0
    next_report = progress_every
    for mode, entry in mediamod.plan([(Path(p), c) for p, c in items], ul_limit):
        if mode == "split":
            path, caption = entry[0]
            try:
                size = path.stat().st_size
                await context.bot.send_message(
                    chat_id,
                    f"✂️ `{caption}` ({_fmt_size(size)}) melebihi had {_fmt_size(ul_limit)} — memecah kepada bahagian…",
                    parse_mode="Markdown",
                )
                parts_dir = (work_dir or path.parent) / f"parts_{done}_{path.name}"
                parts = await asyncio.to_thread(split_file_to_volumes, path, parts_dir)
                for pi, part in enumerate(parts, 1):
                    if await _send_one_document(context, chat_id, part, caption=f"{caption} — bahagian {pi}/{len(parts)}"):
                        res["split_parts"] += 1
                        res["sent"] += 1
                    else:
                        res["failed"] += 1
                    await asyncio.sleep(0.4)
            except Exception as exc:  # noqa: BLE001
                logger.exception("split/send failed for %s", caption)
                res["failed"] += 1
                with contextlib.suppress(TelegramError):
                    await context.bot.send_message(chat_id, f"⚠️ Gagal pecah/hantar `{caption}`: {exc}", parse_mode="Markdown")
            done += 1
        elif mode == "group":
            n = await _send_media_group(context, chat_id, entry)
            res["sent"] += n
            res["failed"] += len(entry) - n
            done += len(entry)
        else:
            path, caption, kind = entry[0]
            if await _send_media_file(context, chat_id, path, caption=caption, kind=kind):
                res["sent"] += 1
            else:
                res["failed"] += 1
            done += 1
        await asyncio.sleep(pause)
        if on_progress and done >= next_report and done < len(items):
            await on_progress(done, res["sent"], res["failed"])
            next_report = (done // progress_every + 1) * progress_every
    return res


async def handle_password_text(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    msg = update.message
    if not msg or not msg.text:
        return
    user = update.effective_user
    if not user:
        return
    if await saverestrict.handle_text(update, context):
        return
    if await user_session.handle_login_text(update, context):
        return
    pending = _pending(context)
    job = pending.get(user.id)
    if not job:
        # Save Restricted: t.me links go through the user's own session when they have one
        if await saverestrict.try_handle_link(update, context):
            return
        if tlink.find_link(msg.text) and update.effective_chat.type == "private":
            try:
                rng = tlink.parse_batch(msg.text)
            except tlink.LinkError as exc:
                await msg.reply_text(tlink.MSG[exc.code])
                return
            if rng:
                await _start_batch(update, context, rng)
            else:
                await handle_post_link(update, context)
        return

    password = msg.text.strip()
    if not password:
        await msg.reply_text("⚠️ Kata laluan kosong. Sila hantar semula.")
        return

    work_dir = Path(job["work_dir"])
    archive_path = Path(job["archive_path"])
    filename = job["filename"]

    if not archive_path.exists():
        pending.pop(user.id, None)
        shutil.rmtree(work_dir, ignore_errors=True)
        await msg.reply_text("❌ Sesi arkib tamat. Sila hantar fail semula.")
        return

    status = await msg.reply_text("🔐 Mencuba kata laluan…")
    pending.pop(user.id, None)

    await _do_extract_and_send(
        update=update,
        context=context,
        status_message=status,
        work_dir=work_dir,
        archive_path=archive_path,
        filename=filename,
        password=password,
        user_id=user.id,
    )


def _fmt_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    if n < 1024 * 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    return f"{n / (1024 * 1024 * 1024):.2f} GB"


async def _send_path_split(context, chat_id: int, path: Path, caption: str) -> None:
    """Send a file; anything over the upload limit is split into parts first."""
    size = path.stat().st_size
    if size <= max_upload_bytes():
        await _send_media_file(context, chat_id, path, caption=caption)
        return
    parts = await asyncio.to_thread(split_file_to_volumes, path, path.parent / f"parts_{path.name}")
    for pi, part in enumerate(parts, 1):
        await _send_one_document(context, chat_id, part, caption=f"{caption} — bahagian {pi}/{len(parts)}")
        await asyncio.sleep(0.4)


async def _download_url(client: httpx.AsyncClient, url: str, dest: Path) -> None:
    async with client.stream("GET", url) as r:
        r.raise_for_status()
        with open(dest, "wb") as fh:
            async for chunk in r.aiter_bytes(1024 * 1024):
                fh.write(chunk)


async def _fetch_post(client: httpx.AsyncClient, link: "tlink.PostLink") -> "tlink.PostContent":
    """Fetch a public post preview. Retries on 429/5xx; error set for missing/protected."""
    for attempt in range(4):
        try:
            r = await client.get(tlink.embed_url(link))
        except httpx.HTTPError:
            await asyncio.sleep(3 * (attempt + 1))
            continue
        if r.status_code == 429 or r.status_code >= 500:
            await asyncio.sleep(float(r.headers.get("retry-after", 5 * (attempt + 1))))
            continue
        if r.status_code != 200 or "tgme_widget_message" not in r.text:
            return tlink.PostContent(error="not_found")
        return tlink.parse_embed(r.text)
    return tlink.PostContent(error="not_found")


async def _send_post(ctx, chat_id: int, client: httpx.AsyncClient, link: "tlink.PostLink",
                     pc: "tlink.PostContent", *, batch: bool = False) -> bool:
    """Send a fetched post's text + media. Returns True if anything was sent."""
    media = [("foto", u, ".jpg") for u in pc.photos] + [("video", u, ".mp4") for u in pc.videos]
    if not pc.text and not media:
        return False
    work_dir = Path(tempfile.mkdtemp(prefix="tgextract_"))
    sent_any = False
    prefix = f"#{link.msg_id} " if batch else ""
    try:
        if pc.text:
            for i in range(0, len(pc.text), 4000):
                chunk = (prefix + pc.text)[i:i + 4000] if i == 0 else pc.text[i:i + 4000]
                await _send_with_retry(lambda c=chunk: ctx.bot.send_message(chat_id, c), label="post_text")
                sent_any = True
                if batch:
                    await asyncio.sleep(1.2)
        got = []
        for n, (kind, url, ext) in enumerate(media, 1):
            dest = work_dir / f"{link.username}_{link.msg_id}_{n}{ext}"
            try:
                await _download_url(client, url, dest)
                got.append((dest, f"{prefix}{kind} {n}/{len(media)}"))
            except Exception as exc:  # noqa: BLE001
                logger.warning("post media failed: %s", exc)
                if not batch:
                    await ctx.bot.send_message(chat_id, f"⚠️ Gagal ambil {kind} {n}.")
        if got:
            # Photos/videos of one post go out together as an album (media group), not documents.
            res = await _send_items(ctx, chat_id, got, work_dir=work_dir, pause=1.2 if batch else 0.35)
            sent_any = sent_any or res["sent"] > 0
        if pc.unsupported_media and not batch:
            await ctx.bot.send_message(
                chat_id, "ℹ️ Sebahagian media (dokumen/audio/fail besar) tidak tersedia dalam pratonton public.")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    return sent_any


def _http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(follow_redirects=True, timeout=httpx.Timeout(60.0, read=600.0),
                             headers={"User-Agent": "Mozilla/5.0"})


async def _chat_is_protected(bot, username: str) -> bool:
    try:
        info = await bot.get_chat("@" + username)
    except TelegramError:
        return False  # bot cannot see it; rely on public preview only
    return bool(getattr(info, "has_protected_content", False)) or getattr(info, "type", "") == "private"


def _classify_copy_error(exc: BaseException) -> str:
    """Classify a copy_message/get_chat failure: protected | missing | inaccessible | other."""
    s = str(exc).lower()
    if any(x in s for x in (
        "protected content",
        "can't be forwarded",
        "can't be copied",
        "cannot be forwarded",
        "cannot be copied",
        "chat_forwards_restricted",
        "forwards restricted",
        "noforwards",
    )):
        return "protected"
    if any(x in s for x in (
        "message to copy not found",
        "message to forward not found",
        "message_id_invalid",
        "message not found",
        "msgidinvalid",
        "msg_id_invalid",
    )):
        return "missing"
    if isinstance(exc, Forbidden) or any(x in s for x in (
        "not a member",
        "bot was kicked",
        "bot was blocked",
        "chat not found",
        "have no access",
        "chat_id_invalid",
        "peer_id_invalid",
    )):
        return "inaccessible"
    return "other"


async def _inspect_private_source(bot, source_chat_id: int) -> Optional[str]:
    """Return an error message if the private source cannot be copied, else None.

    Never attempts to bypass has_protected_content.
    """
    try:
        info = await _send_with_retry(lambda: bot.get_chat(source_chat_id), label="get_chat")
    except (Forbidden, BadRequest, TelegramError):
        return tlink.MSG["private_inaccessible"]
    if bool(getattr(info, "has_protected_content", False)):
        return tlink.MSG["protected"]
    return None


async def _copy_private_message(bot, target_chat_id: int, source_chat_id: int, message_id: int):
    return await _send_with_retry(
        lambda: bot.copy_message(
            chat_id=target_chat_id,
            from_chat_id=source_chat_id,
            message_id=message_id,
        ),
        label="copy_message",
    )


async def _copy_private_or_reason(bot, target_chat_id: int, source_chat_id: int, message_id: int):
    """Copy one message. Returns ('ok', None) or ('protected'|'missing'|'inaccessible'|'other', exc)."""
    try:
        await _copy_private_message(bot, target_chat_id, source_chat_id, message_id)
        return "ok", None
    except (Forbidden, BadRequest, TelegramError) as exc:
        return _classify_copy_error(exc), exc



async def _send_account_post(context, chat_id: int, post: "user_session.AccountPost", tmpdir: Path) -> bool:
    """Send text + downloaded media to the user via the bot (never via the user account)."""
    sent = False
    if post.text and not post.files:
        await _send_with_retry(lambda: context.bot.send_message(chat_id, post.text[:4096]), label="account_text")
        return True
    if post.text and post.files:
        if len(post.text) > 1024:
            await _send_with_retry(lambda: context.bot.send_message(chat_id, post.text[:4096]), label="account_text")
            post = user_session.AccountPost(text="", files=post.files)
    if post.files:
        items = []
        for i, path in enumerate(post.files):
            cap = post.text if i == 0 and post.text else path.name
            items.append((path, cap))
        res = await _send_items(context, chat_id, items, work_dir=tmpdir, pause=0.4)
        sent = res["sent"] > 0
    return sent


async def _send_account_private_post(update, context, chat_id: int, source_chat_id: int, msg_id: int,
                                     *, internal_id: Optional[str] = None, status=None) -> bool:
    """Owner-only Telethon fallback for a single t.me/c/ post. Returns True if something was sent."""
    msg = update.message
    if status is None and msg:
        status = await msg.reply_text("⏳ Mengambil post melalui akaun…")
    elif status is not None:
        with contextlib.suppress(TelegramError):
            await status.edit_text("⏳ Mengambil post melalui akaun…")
    tmpdir = Path(tempfile.mkdtemp(prefix="tgaccount_"))
    try:
        async with user_session.connected_client() as client:
            post = await user_session.fetch_with_flood_retry(client, source_chat_id, msg_id, tmpdir)
        ok = await _send_account_post(context, chat_id, post, tmpdir)
        label = f"t.me/c/{internal_id or '?'}/{msg_id}"
        if ok:
            if status is not None:
                with contextlib.suppress(TelegramError):
                    await status.edit_text(f"✅ Post {label} diambil melalui akaun.")
            return True
        if status is not None:
            with contextlib.suppress(TelegramError):
                await status.edit_text(tlink.MSG["empty"])
        return False
    except user_session.ProtectedContent:
        await _protected_to_saverestrict(context.bot, update.effective_user.id, chat_id,
                                         chat=source_chat_id, first=msg_id, last=msg_id,
                                         ref=f"t.me/c/{internal_id or source_chat_id}",
                                         reply=msg.reply_text if msg else None, status=status)
        return False
    except user_session.MessageMissing:
        if status is not None:
            await status.edit_text(tlink.MSG["missing"])
        elif msg:
            await msg.reply_text(tlink.MSG["missing"])
        return False
    except user_session.FileTooLarge:
        if status is not None:
            await status.edit_text(user_session.MSG["too_large"])
        elif msg:
            await msg.reply_text(user_session.MSG["too_large"])
        return False
    except DiskFull as exc:
        text = str(exc)
        if status is not None:
            await status.edit_text(text)
        elif msg:
            await msg.reply_text(text)
        return False
    except user_session.AccountAccessError:
        if status is not None:
            await status.edit_text(user_session.MSG["account_no_access"])
        elif msg:
            await msg.reply_text(user_session.MSG["account_no_access"])
        return False
    except Exception as exc:  # noqa: BLE001
        logger.info("account fallback failed (%s)", type(exc).__name__)
        text = "⚠️ Gagal mengambil post melalui akaun."
        if status is not None:
            await status.edit_text(text)
        elif msg:
            await msg.reply_text(text)
        return False
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


async def _protected_to_saverestrict(bot, user_id: int, chat_id: int, *, chat, first: int, last: int, ref: str,
                                     reply=None, status=None) -> None:
    """Protected content (bot cannot copy it): fetch it through the user's own Save Restricted session
    (/userlogin). Without a session the user is told to run /userlogin."""
    async def _say(text: str) -> None:
        if status is not None:
            try:
                await status.edit_text(text)
                return
            except TelegramError:
                pass
        if reply is not None:
            await reply(text)
        else:
            await bot.send_message(chat_id, text)

    link = saverestrict.SRLink(chat=chat, first=first, last=last, ref=ref)
    try:
        res = await saverestrict.fallback_protected(bot, user_id, chat_id, link, reply)
    except Exception:  # noqa: BLE001
        logger.exception("protected fallback failed")
        res = "unavailable"
    if res == "busy":
        await _say(saverestrict.strings.TASK_BUSY)
    elif res in ("nosession", "unavailable"):
        await _say(tlink.MSG["protected"])
    elif status is not None:
        with contextlib.suppress(TelegramError):
            await status.delete()


async def handle_post_link(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Fetch a public t.me post via web preview, or copy a private t.me/c/ post via Bot API."""
    msg = update.message
    chat_id = update.effective_chat.id
    try:
        link = tlink.parse_link(msg.text)
    except tlink.LinkError as exc:
        await msg.reply_text(tlink.MSG[exc.code])
        return
    if link.is_private:
        err = await _inspect_private_source(context.bot, link.chat_id)
        if err == tlink.MSG["protected"]:
            await _protected_to_saverestrict(context.bot, update.effective_user.id, chat_id,
                                             chat=link.chat_id, first=link.msg_id, last=link.msg_id,
                                             ref=f"t.me/c/{link.internal_id}", reply=msg.reply_text)
            return
        status = None
        if err is None:
            status = await msg.reply_text("⏳ Menyalin post peribadi…")
            kind, exc = await _copy_private_or_reason(context.bot, chat_id, link.chat_id, link.msg_id)
            if kind == "ok":
                await status.edit_text(f"✅ Post t.me/c/{link.internal_id}/{link.msg_id} disalin.")
                return
            if kind == "protected":
                await _protected_to_saverestrict(context.bot, update.effective_user.id, chat_id,
                                                 chat=link.chat_id, first=link.msg_id, last=link.msg_id,
                                                 ref=f"t.me/c/{link.internal_id}", reply=msg.reply_text,
                                                 status=status)
                return
            if kind == "missing":
                await status.edit_text(tlink.MSG["missing"])
                return
            if kind != "inaccessible":
                logger.warning("private copy failed: %s", exc)
                await status.edit_text(f"⚠️ Gagal salin post: {exc}")
                return
        elif err != tlink.MSG["private_inaccessible"]:
            await msg.reply_text(err)
            return
        if user_session.can_fallback(update):
            await _send_account_private_post(
                update, context, chat_id, link.chat_id, link.msg_id,
                internal_id=link.internal_id, status=status,
            )
            return
        hint = user_session.inaccessible_hint(update)
        if status is not None:
            await status.edit_text(hint)
        else:
            await msg.reply_text(hint)
        return
    if await _chat_is_protected(context.bot, link.username):
        await _protected_to_saverestrict(context.bot, update.effective_user.id, chat_id,
                                         chat=link.username, first=link.msg_id, last=link.msg_id,
                                         ref=f"t.me/{link.username}", reply=msg.reply_text)
        return
    status = await msg.reply_text("⏳ Mengambil post public…")
    try:
        async with _http_client() as client:
            pc = await _fetch_post(client, link)
            if pc.error:
                await status.edit_text(tlink.MSG[pc.error])
                return
            if not pc.text and not pc.photos and not pc.videos:
                await status.edit_text(tlink.MSG["unsupported" if pc.unsupported_media else "empty"])
                return
            await status.edit_text(f"📥 Post @{link.username}/{link.msg_id}")
            await _send_post(context, chat_id, client, link, pc)
    except Exception as exc:  # noqa: BLE001
        logger.exception("post link failed")
        await status.edit_text(f"⚠️ Gagal ambil post: {exc}")


# ------------------------------------------------------------------ batch
BATCH_FILE = Path(os.environ.get("AMOII_BATCH_FILE") or (Path(__file__).resolve().parent / "batches.json"))
BATCHES: dict[str, dict] = {}
_BATCH_TASKS: dict[str, asyncio.Task] = {}
PROGRESS_EVERY = 20


def _load_batches() -> None:
    global BATCHES
    try:
        BATCHES = json.loads(BATCH_FILE.read_text())
    except (OSError, ValueError):
        BATCHES = {}


def _save_batches() -> None:
    tmp = BATCH_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(BATCHES))
    os.replace(tmp, BATCH_FILE)


def _batch_kb(uid: str, paused: bool) -> InlineKeyboardMarkup:
    first = (InlineKeyboardButton("▶️ Sambung", callback_data=f"b:resume:{uid}") if paused
             else InlineKeyboardButton("⏸ Pause", callback_data=f"b:pause:{uid}"))
    return InlineKeyboardMarkup([[first, InlineKeyboardButton("⏹ Stop", callback_data=f"b:stop:{uid}")]])


def _batch_source_label(b: dict) -> str:
    if b.get("source_chat_id"):
        return f"t.me/c/{b.get('internal_id') or '?'}"
    return f"@{b['username']}"


def _batch_text(b: dict, state: str) -> str:
    done = b["next"] - b["start"]
    total = b["end"] - b["start"] + 1
    return (f"📦 Batch {_batch_source_label(b)} #{b['start']}–#{b['end']}\n"
            f"Status: {state}\n"
            f"Diproses: {done}/{total} (seterusnya #{b['next']})\n"
            f"Dihantar: {b['sent']} · Dilangkau: {b['skipped']}")


async def _batch_edit(bot, b: dict, state: str, kb: Optional[InlineKeyboardMarkup]) -> None:
    try:
        await _send_with_retry(lambda: bot.edit_message_text(
            _batch_text(b, state), chat_id=b["chat_id"], message_id=b["status_id"], reply_markup=kb),
            label="batch_progress")
    except TelegramError as exc:
        if "not modified" not in str(exc).lower():
            logger.warning("batch progress edit failed: %s", exc)



async def _batch_account_one(ctx, b: dict, mid: int):
    """Fetch one private batch post via the user account. Returns (ok, stop_reason)."""
    tmpdir = Path(tempfile.mkdtemp(prefix="tgaccount_"))
    try:
        async with user_session.connected_client() as client:
            post = await user_session.fetch_with_flood_retry(client, b["source_chat_id"], mid, tmpdir)
        ok = await _send_account_post(ctx, b["chat_id"], post, tmpdir)
        return ok, None
    except user_session.ProtectedContent:
        return False, "protected"
    except user_session.MessageMissing:
        return False, None
    except user_session.FileTooLarge:
        with contextlib.suppress(TelegramError):
            await ctx.bot.send_message(b["chat_id"], user_session.MSG["too_large"])
        return False, None
    except DiskFull as exc:
        with contextlib.suppress(TelegramError):
            await ctx.bot.send_message(b["chat_id"], str(exc))
        return False, None
    except user_session.AccountAccessError:
        return False, "account_no_access"
    except Exception as exc:  # noqa: BLE001
        logger.warning("batch account fetch #%s failed: %s", mid, type(exc).__name__)
        return False, None
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _start_batch_task(app: Application, uid: str) -> None:
    t = _BATCH_TASKS.get(uid)
    if t and not t.done():
        return
    _BATCH_TASKS[uid] = asyncio.get_running_loop().create_task(_run_batch(app, uid))


async def _run_batch(app: Application, uid: str) -> None:
    import types
    bot = app.bot
    ctx = types.SimpleNamespace(bot=bot)
    since = 0
    try:
        async with _http_client() as client:
            while True:
                b = BATCHES.get(uid)
                if not b or b.get("status") != "running":
                    return
                if b["next"] > b["end"]:
                    break
                mid = b["next"]
                ok = False
                stop_reason = None
                try:
                    if b.get("source_chat_id") and not b.get("via_account"):
                        kind, exc = await _copy_private_or_reason(
                            bot, b["chat_id"], b["source_chat_id"], mid)
                        if kind == "ok":
                            ok = True
                        elif kind == "protected":
                            stop_reason = "protected"
                        elif kind == "inaccessible":
                            if (b.get("owner_id") == user_session.OWNER_ID
                                    and user_session.has_session()):
                                b["via_account"] = True
                                _save_batches()
                            else:
                                stop_reason = "inaccessible"
                        elif kind == "missing":
                            ok = False
                        else:
                            logger.warning("batch private copy #%s failed: %s", mid, exc)
                    if b.get("source_chat_id") and b.get("via_account") and not ok and not stop_reason:
                        acc_ok, acc_stop = await _batch_account_one(ctx, b, mid)
                        if acc_stop:
                            stop_reason = acc_stop
                        else:
                            ok = acc_ok
                    elif not b.get("source_chat_id"):
                        link = tlink.PostLink(username=b["username"], msg_id=mid, single=True)
                        pc = await _fetch_post(client, link)
                        if not pc.error:
                            ok = await _send_post(ctx, b["chat_id"], client, link, pc, batch=True)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.warning("batch post #%s failed: %s", mid, exc)
                b = BATCHES.get(uid)
                if not b:
                    return
                if stop_reason == "protected":
                    # protected content: continue (from this post) through the owner's Save Restricted session
                    owner = int(b.get("owner_id") or b["chat_id"])
                    sr_chat = b["source_chat_id"] if b.get("source_chat_id") else b["username"]
                    BATCHES.pop(uid, None)
                    _save_batches()
                    await _batch_edit(bot, b, "↪️ Beralih ke akaun anda (Save Restricted)", None)
                    await _protected_to_saverestrict(bot, owner, b["chat_id"], chat=sr_chat, first=mid, last=b["end"],
                                                     ref=_batch_source_label(b))
                    return
                if stop_reason:
                    BATCHES.pop(uid, None)
                    _save_batches()
                    if stop_reason == "protected":
                        msg = tlink.MSG["protected"]
                    elif stop_reason == "account_no_access":
                        msg = user_session.MSG["account_no_access"]
                    else:
                        msg = tlink.MSG["private_inaccessible"]
                    await _batch_edit(bot, b, "⏹ Dihentikan", None)
                    await bot.send_message(
                        b["chat_id"],
                        f"{msg}\n🏁 Batch dihentikan. Dihantar: {b['sent']} · Dilangkau: {b['skipped']}",
                    )
                    return
                b["next"] = mid + 1
                b["sent" if ok else "skipped"] += 1
                _save_batches()
                since += 1
                if since >= PROGRESS_EVERY and b.get("status") == "running":
                    since = 0
                    await _batch_edit(bot, b, "▶️ Berjalan", _batch_kb(uid, False))
                if b.get("via_account"):
                    await asyncio.sleep(user_session.ACCOUNT_BATCH_PAUSE)
                else:
                    await asyncio.sleep(0.3 if not ok else 0.5)
        b = BATCHES.pop(uid, None)
        _save_batches()
        if b:
            await _batch_edit(bot, b, "✅ Selesai", None)
            await bot.send_message(b["chat_id"], f"🏁 Batch selesai. Dihantar: {b['sent']} · Dilangkau: {b['skipped']}")
    except asyncio.CancelledError:
        pass
    except Exception:  # noqa: BLE001
        logger.exception("batch runner crashed (state kept, will resume on restart)")
    finally:
        _BATCH_TASKS.pop(uid, None)


async def _start_batch(update: Update, context: ContextTypes.DEFAULT_TYPE, rng: "tlink.BatchRange") -> None:
    msg = update.message
    uid = str(update.effective_user.id)
    if uid in BATCHES:
        await msg.reply_text(tlink.MSG["batch_busy"])
        return
    via_account = False
    uid_int = update.effective_user.id
    if rng.is_private:
        err = await _inspect_private_source(context.bot, rng.chat_id)
        if err == tlink.MSG["protected"]:
            await _protected_to_saverestrict(context.bot, uid_int, update.effective_chat.id,
                                             chat=rng.chat_id, first=rng.start, last=rng.end,
                                             ref=f"t.me/c/{rng.internal_id}", reply=msg.reply_text)
            return
        if err == tlink.MSG["private_inaccessible"]:
            if user_session.can_fallback(update):
                via_account = True
            else:
                await msg.reply_text(user_session.inaccessible_hint(update))
                return
        elif err:
            await msg.reply_text(err)
            return
    elif await _chat_is_protected(context.bot, rng.username):
        await _protected_to_saverestrict(context.bot, uid_int, update.effective_chat.id,
                                         chat=rng.username, first=rng.start, last=rng.end,
                                         ref=f"t.me/{rng.username}", reply=msg.reply_text)
        return
    b = {"chat_id": update.effective_chat.id, "username": rng.username, "start": rng.start,
         "end": rng.end, "next": rng.start, "sent": 0, "skipped": 0, "status": "running",
         "via_account": via_account, "owner_id": update.effective_user.id}
    if rng.is_private:
        b["source_chat_id"] = rng.chat_id
        b["internal_id"] = rng.internal_id
    status = await msg.reply_text(_batch_text(b, "▶️ Berjalan"), reply_markup=_batch_kb(uid, False))
    b["status_id"] = status.message_id
    BATCHES[uid] = b
    _save_batches()
    _start_batch_task(context.application, uid)


async def _batch_action(app: Application, bot, uid: str, action: str) -> str:
    b = BATCHES.get(uid)
    if not b:
        return "Tiada batch aktif."
    if action == "pause":
        if b["status"] == "paused":
            return "Batch sudah dijeda."
        b["status"] = "paused"  # runner stops after the current post (position saved)
        _save_batches()
        await _batch_edit(bot, b, "⏸ Dijeda", _batch_kb(uid, True))
        return f"⏸ Batch dijeda pada #{b['next']}."
    if action == "resume":
        if b["status"] == "running":
            return "Batch sedang berjalan."
        b["status"] = "running"
        _save_batches()
        await _batch_edit(bot, b, "▶️ Berjalan", _batch_kb(uid, False))
        _start_batch_task(app, uid)
        return f"▶️ Batch disambung dari #{b['next']}."
    if action == "stop":
        BATCHES.pop(uid, None)
        _save_batches()
        t = _BATCH_TASKS.get(uid)
        if t and not t.done():
            t.cancel()
        await _batch_edit(bot, b, "⏹ Dihentikan", None)
        return f"⏹ Batch dihentikan. Dihantar: {b['sent']} · Dilangkau: {b['skipped']}"
    return ""


async def on_batch_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    try:
        _, action, uid = q.data.split(":", 2)
    except ValueError:
        await q.answer()
        return
    if str(q.from_user.id) != uid:
        await q.answer("Batch ini bukan milik anda.", show_alert=True)
        return
    text = await _batch_action(context.application, context.bot, uid, action)
    await q.answer(text[:190])


def _cmd_action(action: str):
    async def _h(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        uid = str(update.effective_user.id)
        if action == "stop":
            _pending(context).pop(update.effective_user.id, None)
        text = await _batch_action(context.application, context.bot, uid, action)
        if update.message and text:
            await update.message.reply_text(text)
    return _h


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await saverestrict.cancel(update, context):
        return
    if await user_session.cmd_batal_login(update, context):
        return
    await _cmd_action("stop")(update, context)


async def cmd_login(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await user_session.cmd_login(update, context)


async def cmd_logout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await user_session.cmd_logout(update, context)


async def cmd_akaun(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await user_session.cmd_akaun(update, context)


async def cmd_batch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # users with a Save Restricted session: the whole range goes through their own account
    if await saverestrict.try_handle_link(update, context):
        return
    try:
        rng = tlink.parse_batch(update.message.text or "")
    except tlink.LinkError as exc:
        await update.message.reply_text(tlink.MSG[exc.code])
        return
    if not rng:
        await update.message.reply_text(tlink.MSG["batch_usage"])
        return
    await _start_batch(update, context, rng)


async def _post_init(app: Application) -> None:
    saverestrict.start_background(app)  # an unreachable DB must not delay start-up
    _load_batches()
    for uid, b in list(BATCHES.items()):
        if b.get("status") == "running":
            logger.info("Resuming batch for user %s at #%s", uid, b.get("next"))
            _start_batch_task(app, uid)


def _move_local_file(src: str, dest: Path) -> None:
    """Move a file served by the local Bot API server into the job dir."""
    try:
        shutil.move(src, str(dest))
    except OSError:
        shutil.copyfile(src, str(dest))
        try:
            os.unlink(src)
        except OSError:
            pass


def _sweep_stale(max_age_s: int = 6 * 3600) -> None:
    """Remove leftover job dirs and stale local-server cached files."""
    import time
    now = time.time()
    tmp = Path(tempfile.gettempdir())
    for d in [*tmp.glob("tgextract_*"), *tmp.glob("tgvoice_*"), *tmp.glob("tgaccount_*"),
              *tmp.glob(saverestrict.TMP_PREFIX + "*")]:
        try:
            if now - d.stat().st_mtime > max_age_s:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass
    data = os.environ.get("TELEGRAM_BOT_API_DATA_DIR", "").strip()
    if data and Path(data).is_dir():
        for sub in ("documents", "videos", "photos", "music", "voice", "video_notes", "animations", "temp"):
            for f in Path(data).glob(f"*/{sub}/*"):
                try:
                    if f.is_file() and now - f.stat().st_mtime > 3600:
                        f.unlink()
                except OSError:
                    pass


async def _sweep_job(context) -> None:
    await asyncio.to_thread(_sweep_stale)


def _build_application(token: str) -> Application:
    base_url = os.environ.get("TELEGRAM_API_BASE_URL", "").strip()
    # Optional explicit file URL; default derived for local server
    base_file_url = os.environ.get("TELEGRAM_API_BASE_FILE_URL", "").strip()
    local_mode = using_local_api()

    # Longer timeouts for large local uploads/downloads
    connect_to = 30.0
    read_to = 300.0 if local_mode else 60.0
    write_to = 600.0 if local_mode else 120.0
    pool_to = 10.0
    request = HTTPXRequest(
        connect_timeout=connect_to,
        read_timeout=read_to,
        write_timeout=write_to,
        pool_timeout=pool_to,
    )

    builder = (
        Application.builder()
        .token(token)
        .request(request)
        .get_updates_request(
            HTTPXRequest(
                connect_timeout=30.0,
                read_timeout=60.0,
                write_timeout=60.0,
                pool_timeout=10.0,
            )
        )
    )

    if base_url:
        # Ensure trailing path form expected by PTB: .../bot
        api = base_url.rstrip("/")
        if not api.endswith("/bot"):
            # Accept http://host:8081 or http://host:8081/bot
            api = api + "/bot"
        builder = builder.base_url(api)  # PTB appends token directly: <base>/bot<TOKEN>/method
        if not base_file_url:
            # telegram-bot-api local: http://host:8081/file/bot
            root = api[: -len("/bot")] if api.endswith("/bot") else api
            base_file_url = root.rstrip("/") + "/file/bot"
        builder = builder.base_file_url(base_file_url.rstrip("/"))
        builder = builder.local_mode(True)
        logger.info(
            "Menggunakan Bot API tempatan (local_mode). "
            "MAX_DOWNLOAD_MB berkesan=%s MAX_UPLOAD_MB berkesan=%s",
            max_download_bytes() // (1024 * 1024),
            max_upload_bytes() // (1024 * 1024),
        )
    else:
        logger.info(
            "Menggunakan cloud Bot API. "
            "MAX_DOWNLOAD_MB=%s MAX_UPLOAD_MB=%s",
            max_download_bytes() // (1024 * 1024),
            max_upload_bytes() // (1024 * 1024),
        )

    builder = builder.post_init(_post_init).concurrent_updates(True)
    return builder.build()



# ---------- container (Cloudflare) mode: updates pushed by the Worker + local getUpdates ----------
_SEEN: "collections.OrderedDict[str, None]" = None  # type: ignore[assignment]


def _dedupe_key(update: Update) -> Optional[str]:
    """Same Telegram event can arrive twice (cloud webhook + local server polling)."""
    m = update.message or update.channel_post
    if m is not None and m.chat is not None:
        return f"m:{m.chat.id}:{m.message_id}"
    if update.callback_query is not None:
        return f"c:{update.callback_query.id}"
    return None


async def dedupe_updates(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    global _SEEN
    import collections
    if _SEEN is None:
        _SEEN = collections.OrderedDict()
    key = _dedupe_key(update)
    if key is None:
        return
    if key in _SEEN:
        raise ApplicationHandlerStop
    _SEEN[key] = None
    while len(_SEEN) > 5000:
        _SEEN.popitem(last=False)


def is_busy() -> dict:
    tmp = Path(tempfile.gettempdir())
    jobs = len([*tmp.glob("tgextract_*"), *tmp.glob("tgvoice_*"), *tmp.glob("tgaccount_*"),
                *tmp.glob(saverestrict.TMP_PREFIX + "*")])
    batches = sum(1 for t in _BATCH_TASKS.values() if not t.done()) + saverestrict.busy_count()
    return {"busy": bool(jobs or batches), "jobs": jobs, "batches": batches}


def export_session(final: bool = False) -> Optional[str]:
    """tar.gz (base64) of the local Bot API session (td.binlog etc.), token dir renamed to BOTDIR.
    final=True stops telegram-bot-api first so the binlog is consistent."""
    import base64, io, signal as _sig, subprocess, tarfile, time
    data = Path(os.environ.get("TELEGRAM_BOT_API_DATA_DIR", "/tmp/tgapi-data"))
    token = os.environ.get("TELEGRAM_EXTRACT_BOT_TOKEN", "").strip()
    bdir = data / token
    if not token or not bdir.is_dir():
        return None
    if final:
        Path("/tmp/tgapi.stop").touch()
        subprocess.run(["pkill", "-TERM", "-f", "telegram-bot-api --local"], check=False)
        for _ in range(30):
            if subprocess.run(["pgrep", "-f", "telegram-bot-api --local"], capture_output=True).returncode != 0:
                break
            time.sleep(0.5)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name in ("tqueue.binlog", "webhooks_db.binlog"):
            if (data / name).is_file():
                tf.add(data / name, arcname=name)
        for f in bdir.iterdir():
            if f.is_file() and f.name.endswith(".binlog"):
                tf.add(f, arcname=f"BOTDIR/{f.name}")
    return base64.b64encode(buf.getvalue()).decode()


def export_state() -> dict:
    try:
        acc = json.loads(access.ACCESS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        acc = None
    return {"access": acc, "batches": BATCHES, "user_session": user_session.export_for_sync()}


_SEEN_UPDATES: "collections.OrderedDict[int, None]" = collections.OrderedDict()


async def _serve_container(app: Application, port: int) -> None:
    from aiohttp import web

    secret = os.environ.get("AMOII_INTERNAL_SECRET", "")

    def _authed(req) -> bool:
        return not secret or req.headers.get("X-Amoii-Internal") == secret

    async def update_h(req):
        if not _authed(req):
            return web.json_response({"ok": False}, status=403)
        try:
            data = await req.json()
            upd = Update.de_json(data, app.bot)
        except Exception:  # noqa: BLE001
            return web.json_response({"ok": False, "error": "bad update"}, status=400)
        if upd is not None:
            if upd.update_id in _SEEN_UPDATES:  # Worker retry after a lost ack: never process twice
                return web.json_response({"ok": True, "duplicate": True})
            _SEEN_UPDATES[upd.update_id] = None
            while len(_SEEN_UPDATES) > 2000:
                _SEEN_UPDATES.popitem(last=False)
            await app.update_queue.put(upd)
        return web.json_response({"ok": True})

    async def busy_h(req):
        return web.json_response(is_busy())

    async def state_h(req):
        if not _authed(req):
            return web.json_response({"ok": False}, status=403)
        return web.json_response(export_state())

    async def session_h(req):
        if not _authed(req):
            return web.json_response({"ok": False}, status=403)
        final = req.query.get("final") == "1"
        sess = await asyncio.to_thread(export_session, final)
        return web.json_response({"ok": bool(sess), "session": sess})

    async def health_h(req):
        return web.json_response({"ok": True})

    web_app = web.Application(client_max_size=4 * 1024 * 1024)
    web_app.add_routes([web.post("/update", update_h), web.get("/busy", busy_h),
                        web.get("/state", state_h), web.get("/health", health_h),
                        web.post("/session", session_h)])
    runner = web.AppRunner(web_app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    logger.info("Container mode: HTTP ingest on :%s", port)


async def _run_container_mode(app: Application, port: int) -> None:
    while True:  # a fresh Bot API login can hit Telegram flood control: wait instead of crash-looping
        try:
            await app.initialize()
            break
        except RetryAfter as exc:
            wait = int(getattr(exc, "retry_after", 5) or 5) + 1
            logger.warning("Bot API belum sedia (flood control), cuba lagi dalam %ss", wait)
            await asyncio.sleep(wait)
    async with app:
        await app.start()
        await _post_init(app)  # run_polling normally calls this; we drive the app ourselves
        await app.updater.start_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=False)
        await _serve_container(app, port)
        stop = asyncio.Event()
        import signal
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop.set)
        await stop.wait()
        logger.info("Container mode: stopping")
        await app.updater.stop()
        await app.stop()


def register_handlers(app: Application, *, container: bool = False) -> None:
    if container:
        app.add_handler(TypeHandler(Update, dedupe_updates), group=-2)
    app.add_handler(TypeHandler(Update, gate_access), group=-1)
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("izin", cmd_izin))
    app.add_handler(CommandHandler("batch", cmd_batch))
    app.add_handler(CommandHandler("login", cmd_login))
    app.add_handler(CommandHandler("logout", cmd_logout))
    app.add_handler(CommandHandler("akaun", cmd_akaun))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CommandHandler("batal", cmd_cancel))
    app.add_handler(CommandHandler("pause", _cmd_action("pause")))
    app.add_handler(CommandHandler("sambung", _cmd_action("resume")))
    app.add_handler(CallbackQueryHandler(on_batch_button, pattern=r"^b:"))
    saverestrict.register(app, send_items=_send_items)
    app.add_handler(MessageHandler(filters.AUDIO, handle_audio))
    app.add_handler(MessageHandler(filters.VIDEO, handle_video))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_password_text)
    )


def main() -> None:
    token = _token()
    app = _build_application(token)
    port = int(os.environ.get("AMOII_HTTP_PORT", "0") or 0)
    register_handlers(app, container=bool(port))
    _sweep_stale()
    if app.job_queue is not None:
        app.job_queue.run_repeating(_sweep_job, interval=1800, first=1800)
    logger.info("Kawalan akses aktif. Pemilik: @iambergs, @helloojaja (ikat id pada mesej pertama).")
    if port:
        logger.info("Bot ekstrak arkib bermula (container mode)…")
        asyncio.run(_run_container_mode(app, port))
        return
    logger.info("Bot ekstrak arkib bermula (polling)…")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
