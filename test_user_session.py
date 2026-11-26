"""Unit tests for owner-only Telethon login and t.me/c/ account fallback.

All Telegram I/O is mocked. Synthetic chat id is 1. No real login is attempted.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import tempfile
import types
import unittest
from pathlib import Path

os.environ["TELEGRAM_EXTRACT_BOT_TOKEN"] = "0:test"
os.environ["AMOII_INTERNAL_SECRET"] = "test-internal-secret-for-unit-tests"
os.environ["TELEGRAM_API_ID"] = "12345"
os.environ["TELEGRAM_API_HASH"] = "dummyhash"

from telegram.error import BadRequest, Forbidden, TelegramError
from telethon.errors import (
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    SessionPasswordNeededError,
)

import bot
import tlink
import user_session as us

OWNER = us.OWNER_ID  # 1139859641
FAKE_SESSION = "TEST_STRING_SESSION_FAKE_NOT_REAL"
FAKE_PHONE = "+60123456789"
FAKE_CODE = "12345"
FAKE_2FA = "s3cret-cloud-password"


def _tmp_session_file() -> Path:
    d = Path(tempfile.mkdtemp())
    p = d / "user_session.enc"
    os.environ["AMOII_USER_SESSION_FILE"] = str(p)
    return p


class FakeMsg:
    def __init__(self, text=""):
        self.text = text
        self.replies = []
        self.edits = []
        self.deleted = False
        self.message_id = 7

    async def reply_text(self, text, **k):
        self.replies.append(text)
        return self

    async def edit_text(self, text, **k):
        self.edits.append(text)
        return self

    async def delete(self):
        self.deleted = True


class FakeChat:
    def __init__(self, has_protected_content=False, typ="private"):
        self.has_protected_content = has_protected_content
        self.type = typ


class FakeBot:
    def __init__(self):
        self.calls = []
        self.chat = FakeChat(typ="supergroup")
        self.get_chat_error = None
        self.copy_error = None
        self.copy_errors_by_id = {}
        self.sent_docs = []

    async def get_chat(self, chat_id):
        self.calls.append(("get_chat", chat_id))
        if self.get_chat_error:
            raise self.get_chat_error
        return self.chat

    async def copy_message(self, **k):
        self.calls.append(("copy_message", k))
        mid = k.get("message_id")
        if mid in self.copy_errors_by_id:
            raise self.copy_errors_by_id[mid]
        if self.copy_error:
            raise self.copy_error
        return types.SimpleNamespace(message_id=99)

    async def send_message(self, chat_id, text, **k):
        self.calls.append(("send", text))
        return types.SimpleNamespace(message_id=1)

    async def edit_message_text(self, *a, **k):
        text = a[0] if a else k.get("text")
        self.calls.append(("edit", text))
        return types.SimpleNamespace(message_id=k.get("message_id", 1))

    async def send_chat_action(self, *a, **k):
        return None

    async def send_photo(self, **k):
        self.calls.append(("send_photo", k.get("caption")))
        return types.SimpleNamespace(message_id=2)

    async def send_document(self, **k):
        self.calls.append(("send_document", k.get("caption")))
        return types.SimpleNamespace(message_id=3)


def _update(text, *, chat_id=1, user_id=OWNER, typ="private"):
    msg = FakeMsg(text)
    return types.SimpleNamespace(
        message=msg,
        effective_chat=types.SimpleNamespace(id=chat_id, type=typ),
        effective_user=types.SimpleNamespace(id=user_id, username="iambergs"),
    ), msg


def _context(fake_bot):
    return types.SimpleNamespace(bot=fake_bot, application=types.SimpleNamespace(bot=fake_bot))


class FakeTelethon:
    def __init__(self, session_str=""):
        self.session_str = session_str or ""
        self.connected = False
        self.logged_out = False
        self.codes_sent = []
        self.sign_ins = []
        self.need_2fa = False
        self.require_valid_code = True
        self.expired = False
        self.entity_noforwards = False
        self.msg_noforwards = False
        self.entity_error = None
        self.missing = False
        self.media_bytes = b"hello-image"
        self.media_name = "photo.jpg"
        self.media_size = len(self.media_bytes)
        self.has_media = True
        self.text = "caption text"
        self.flood_seconds = 0
        self.get_entity_ids = []
        self.get_messages_ids = []
        self.downloads = []
        self.session = types.SimpleNamespace(save=lambda: self.session_str or FAKE_SESSION)

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def send_code_request(self, phone):
        self.codes_sent.append(phone)
        return types.SimpleNamespace(phone_code_hash="hash-xyz")

    async def sign_in(self, *a, **k):
        self.sign_ins.append(dict(k, args=a))
        if self.expired:
            raise PhoneCodeExpiredError(request=None)
        if self.require_valid_code and k.get("code") and k.get("code") != FAKE_CODE:
            raise PhoneCodeInvalidError(request=None)
        if self.need_2fa and not k.get("password"):
            raise SessionPasswordNeededError(request=None)
        if k.get("password") and k.get("password") != FAKE_2FA:
            raise PasswordHashInvalidError(request=None)
        self.session_str = FAKE_SESSION
        return types.SimpleNamespace(id=OWNER)

    async def get_me(self):
        return types.SimpleNamespace(
            first_name="Hairee", last_name="Johari", username="iambergs", phone="60123456789"
        )

    async def log_out(self):
        self.logged_out = True
        return True

    async def is_user_authorized(self):
        return bool(self.session_str)

    async def get_entity(self, chat_id):
        self.get_entity_ids.append(chat_id)
        if self.entity_error:
            raise self.entity_error
        return types.SimpleNamespace(id=chat_id, noforwards=self.entity_noforwards)

    async def get_messages(self, entity, ids=None):
        self.get_messages_ids.append(ids)
        if self.flood_seconds:
            sec = self.flood_seconds
            self.flood_seconds = 0
            raise FloodWaitError(request=None, capture=sec)
        if self.missing:
            return None
        msg = types.SimpleNamespace(
            id=ids,
            message=self.text,
            text=self.text,
            noforwards=self.msg_noforwards,
            media=object() if self.has_media else None,
            file=types.SimpleNamespace(name=self.media_name, size=self.media_size),
        )
        return msg

    async def download_media(self, msg, file=None):
        self.downloads.append(file)
        dest = Path(file)
        if dest.suffix == "" or dest.is_dir() or not dest.suffix:
            dest = dest if dest.suffix else dest
            if dest.exists() and dest.is_dir():
                dest = dest / self.media_name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self.media_bytes)
        return str(dest)


def _factory(fake: FakeTelethon):
    async def _make(session_str: str):
        if session_str:
            fake.session_str = session_str
        await fake.connect()
        return fake
    return _make


class _SecretLog(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        try:
            self.records.append(record.getMessage())
        except Exception:
            self.records.append(str(record.msg))

    def assert_clean(self, test: unittest.TestCase):
        blob = "\n".join(self.records)
        for secret in (FAKE_SESSION, FAKE_PHONE, FAKE_CODE, FAKE_2FA, "dummyhash", "0:test"):
            test.assertNotIn(secret, blob)


class TestCryptoAndMask(unittest.TestCase):
    def setUp(self):
        _tmp_session_file()
        us.clear_login_state()
        us.set_client_factory(None)

    def test_encrypt_roundtrip(self):
        token = us.encrypt_session(FAKE_SESSION)
        self.assertNotIn(FAKE_SESSION, token)
        self.assertEqual(us.decrypt_session(token), FAKE_SESSION)

    def test_save_load_wipe(self):
        us.save_session(FAKE_SESSION, name="Hairee Johari (@iambergs)", masked_phone="+60***6789")
        self.assertTrue(us.has_session())
        path = us.session_path()
        raw = path.read_text()
        self.assertNotIn(FAKE_SESSION, raw)
        self.assertNotIn(FAKE_PHONE, raw)
        env = us.load_envelope()
        self.assertEqual(env["masked_phone"], "+60***6789")
        self.assertEqual(us.load_session_str(), FAKE_SESSION)
        us.wipe_session()
        self.assertFalse(us.has_session())
        self.assertIsNone(us.load_session_str())

    def test_mask_phone(self):
        self.assertEqual(us.mask_phone("+60123456789"), "+60***6789")
        self.assertEqual(us.mask_phone("60123456789"), "+60***6789")

    def test_normalize_phone_and_code(self):
        self.assertEqual(us.normalize_phone("+60 12-345 6789"), "+60123456789")
        self.assertIsNone(us.normalize_phone("0123456789"))
        self.assertEqual(us.normalize_code("1 2 3 4 5"), "12345")
        self.assertEqual(us.normalize_code("12-345"), "12345")

    def test_export_for_sync_and_bot_state(self):
        us.save_session(FAKE_SESSION, name="Hairee", masked_phone="+60***6789")
        env = us.export_for_sync()
        self.assertEqual(env["masked_phone"], "+60***6789")
        self.assertNotIn(FAKE_SESSION, json.dumps(env))
        bot.BATCHES.clear()
        state = bot.export_state()
        self.assertIn("user_session", state)
        self.assertEqual(state["user_session"]["ct"], env["ct"])
        us.wipe_session()
        self.assertIsNone(bot.export_state()["user_session"])


class TestLoginFlow(unittest.TestCase):
    def setUp(self):
        _tmp_session_file()
        us.clear_login_state()
        self.fake = FakeTelethon()
        us.set_client_factory(_factory(self.fake))
        self.logs = _SecretLog()
        logging.getLogger("extract-bot").addHandler(self.logs)

    def tearDown(self):
        logging.getLogger("extract-bot").removeHandler(self.logs)
        us.set_client_factory(None)
        us.clear_login_state()
        us.wipe_session()

    def test_login_rejects_non_owner_and_group(self):
        upd, msg = _update("/login", user_id=99, typ="private")
        asyncio.run(us.cmd_login(upd, _context(FakeBot())))
        self.assertEqual(msg.replies[-1], us.MSG["owner_only"])
        upd, msg = _update("/login", user_id=OWNER, typ="supergroup", chat_id=-1001)
        asyncio.run(us.cmd_login(upd, _context(FakeBot())))
        self.assertEqual(msg.replies[-1], us.MSG["owner_only"])

    def test_login_spaced_otp_and_2fa(self):
        upd, msg = _update("/login")
        asyncio.run(us.cmd_login(upd, _context(FakeBot())))
        self.assertIn("nombor telefon", msg.replies[-1].lower())

        self.fake.need_2fa = True
        upd, msg = _update(FAKE_PHONE)
        asyncio.run(us.handle_login_text(upd, _context(FakeBot())))
        self.assertTrue(msg.deleted)
        self.assertEqual(self.fake.codes_sent, [FAKE_PHONE])
        self.assertIn("1 2 3 4 5", msg.replies[-1])

        # spaced OTP must be stripped to digits before sign_in
        upd, msg = _update("1 2 3 4 5")
        asyncio.run(us.handle_login_text(upd, _context(FakeBot())))
        self.assertTrue(msg.deleted)
        self.assertTrue(self.fake.sign_ins)
        self.assertEqual(self.fake.sign_ins[0]["code"], FAKE_CODE)
        self.assertIn("2FA", msg.replies[-1])

        upd, msg = _update(FAKE_2FA)
        asyncio.run(us.handle_login_text(upd, _context(FakeBot())))
        self.assertTrue(msg.deleted)
        self.assertEqual(self.fake.sign_ins[-1].get("password"), FAKE_2FA)
        self.assertTrue(us.has_session())
        env = us.load_envelope()
        self.assertEqual(env["masked_phone"], "+60***6789")
        self.assertIn("Log masuk berjaya", msg.replies[-1])
        self.assertIn("+60***6789", msg.replies[-1])
        blob = "\n".join(msg.replies)
        self.assertNotIn(FAKE_SESSION, blob)
        self.assertNotIn(FAKE_2FA, blob)
        # full phone must not be echoed after the (deleted) user message
        self.assertNotIn(FAKE_PHONE, blob)
        self.logs.assert_clean(self)

    def test_batal_aborts_login(self):
        upd, msg = _update("/login")
        asyncio.run(us.cmd_login(upd, _context(FakeBot())))
        upd, msg = _update("/batal")
        ok = asyncio.run(us.cmd_batal_login(upd, _context(FakeBot())))
        self.assertTrue(ok)
        self.assertIn("dibatalkan", msg.replies[-1])
        self.assertFalse(us.has_session())
        self.assertFalse(us.login_pending(OWNER))

    def test_akaun_and_logout(self):
        us.save_session(FAKE_SESSION, name="Hairee Johari (@iambergs)", masked_phone="+60***6789")
        upd, msg = _update("/akaun")
        asyncio.run(us.cmd_akaun(upd, _context(FakeBot())))
        self.assertIn("Hairee Johari", msg.replies[-1])
        self.assertIn("+60***6789", msg.replies[-1])
        self.assertNotIn(FAKE_SESSION, msg.replies[-1])
        self.assertNotIn(FAKE_PHONE, msg.replies[-1])

        upd, msg = _update("/logout")
        asyncio.run(us.cmd_logout(upd, _context(FakeBot())))
        self.assertTrue(self.fake.logged_out)
        self.assertFalse(us.has_session())
        self.assertIn("dilog keluar", msg.replies[-1].lower())
        self.assertIsNone(bot.export_state()["user_session"])

        upd, msg = _update("/akaun")
        asyncio.run(us.cmd_akaun(upd, _context(FakeBot())))
        self.assertIn("Tiada akaun", msg.replies[-1])

    def test_akaun_rejects_stranger(self):
        us.save_session(FAKE_SESSION, name="Hairee", masked_phone="+60***6789")
        upd, msg = _update("/akaun", user_id=99)
        asyncio.run(us.cmd_akaun(upd, _context(FakeBot())))
        self.assertEqual(msg.replies[-1], us.MSG["owner_only"])


class TestNoforwardsAndFetch(unittest.TestCase):
    def setUp(self):
        _tmp_session_file()
        us.save_session(FAKE_SESSION, name="Hairee", masked_phone="+60***6789")
        self.fake = FakeTelethon(session_str=FAKE_SESSION)
        us.set_client_factory(_factory(self.fake))
        self.tmpdir = Path(tempfile.mkdtemp())

    def tearDown(self):
        us.set_client_factory(None)
        us.wipe_session()

    def test_entity_noforwards_refuses(self):
        self.fake.entity_noforwards = True
        client = asyncio.run(self.fake.connect() or _await_client(self.fake))
        with self.assertRaises(us.ProtectedContent):
            asyncio.run(us.fetch_post(self.fake, -100123456789, 10, self.tmpdir))
        self.assertEqual(self.fake.downloads, [])

    def test_msg_noforwards_refuses(self):
        self.fake.msg_noforwards = True
        with self.assertRaises(us.ProtectedContent):
            asyncio.run(us.fetch_post(self.fake, -100123456789, 10, self.tmpdir))
        self.assertEqual(self.fake.downloads, [])

    def test_fetch_downloads_to_temp(self):
        post = asyncio.run(us.fetch_post(self.fake, -100123456789, 10, self.tmpdir))
        self.assertEqual(post.text, "caption text")
        self.assertEqual(len(post.files), 1)
        self.assertEqual(post.files[0].read_bytes(), b"hello-image")

    def test_flood_wait_retry(self):
        self.fake.flood_seconds = 1
        slept = []

        async def _sleep(s):
            slept.append(s)

        post = asyncio.run(
            us.fetch_with_flood_retry(self.fake, -100123456789, 10, self.tmpdir, sleep=_sleep)
        )
        self.assertEqual(slept, [2])  # seconds + 1
        self.assertTrue(post.files)


async def _await_client(fake):
    await fake.connect()
    return fake


class TestFallbackHandlers(unittest.TestCase):
    def setUp(self):
        _tmp_session_file()
        us.clear_login_state()
        self.fake = FakeTelethon(session_str=FAKE_SESSION)
        us.set_client_factory(_factory(self.fake))
        bot.BATCH_FILE = Path(tempfile.mkdtemp()) / "b.json"
        bot.BATCHES.clear()
        bot._BATCH_TASKS.clear()
        self._orig_sleep = bot.asyncio.sleep

        async def _fast_sleep(_s=0):
            return None

        bot.asyncio.sleep = _fast_sleep

    def tearDown(self):
        bot.asyncio.sleep = self._orig_sleep
        us.set_client_factory(None)
        us.clear_login_state()
        us.wipe_session()
        bot.BATCHES.clear()

    def test_non_owner_inaccessible_stays_same(self):
        fake = FakeBot()
        fake.get_chat_error = BadRequest("Chat not found")
        update, msg = _update("https://t.me/c/123456789/42", user_id=1, typ="private")
        asyncio.run(bot.handle_post_link(update, _context(fake)))
        self.assertTrue(any(tlink.MSG["private_inaccessible"] == r for r in msg.replies))
        self.assertFalse(any(c[0] == "copy_message" for c in fake.calls))
        self.assertEqual(self.fake.downloads, [])

    def test_owner_without_session_is_told_to_login(self):
        fake = FakeBot()
        fake.get_chat_error = Forbidden("bot is not a member")
        update, msg = _update("https://t.me/c/123456789/42", chat_id=1, user_id=OWNER)
        asyncio.run(bot.handle_post_link(update, _context(fake)))
        self.assertTrue(any("/login" in r for r in msg.replies))
        self.assertEqual(self.fake.downloads, [])

    def test_owner_fallback_single_download(self):
        us.save_session(FAKE_SESSION, name="Hairee", masked_phone="+60***6789")
        fake = FakeBot()
        fake.get_chat_error = BadRequest("Chat not found")
        update, msg = _update("https://t.me/c/123456789/42", chat_id=1, user_id=OWNER)
        asyncio.run(bot.handle_post_link(update, _context(fake)))
        self.assertTrue(self.fake.downloads)
        self.assertEqual(self.fake.get_entity_ids, [-100123456789])
        self.assertEqual(self.fake.get_messages_ids, [42])
        self.assertTrue(any("akaun" in e.lower() for e in msg.edits))
        self.assertFalse(any(c[0] == "copy_message" for c in fake.calls))

    def test_owner_fallback_refuses_noforwards(self):
        us.save_session(FAKE_SESSION, name="Hairee", masked_phone="+60***6789")
        self.fake.entity_noforwards = True
        fake = FakeBot()
        fake.get_chat_error = BadRequest("Chat not found")
        update, msg = _update("https://t.me/c/123456789/42", chat_id=1, user_id=OWNER)
        asyncio.run(bot.handle_post_link(update, _context(fake)))
        self.assertEqual(self.fake.downloads, [])
        self.assertTrue(any(tlink.MSG["protected"] == e for e in msg.edits))

    def test_protected_chat_still_blocks_before_fallback(self):
        us.save_session(FAKE_SESSION, name="Hairee", masked_phone="+60***6789")
        fake = FakeBot()
        fake.chat = FakeChat(has_protected_content=True, typ="supergroup")
        update, msg = _update("https://t.me/c/123456789/42", chat_id=1, user_id=OWNER)
        asyncio.run(bot.handle_post_link(update, _context(fake)))
        self.assertTrue(any(tlink.MSG["protected"] == r for r in msg.replies))
        self.assertEqual(self.fake.downloads, [])

    def test_batch_fallback_and_pause_flag(self):
        us.save_session(FAKE_SESSION, name="Hairee", masked_phone="+60***6789")
        fake = FakeBot()
        fake.get_chat_error = Forbidden("bot is not a member")
        update, msg = _update("https://t.me/c/123456789/1-2", chat_id=1, user_id=OWNER)
        rng = tlink.parse_batch(msg.text)
        orig_start = bot._start_batch_task
        bot._start_batch_task = lambda *a, **k: None
        try:
            asyncio.run(bot._start_batch(update, _context(fake), rng))
        finally:
            bot._start_batch_task = orig_start
        self.assertIn(str(OWNER), bot.BATCHES)
        self.assertTrue(bot.BATCHES[str(OWNER)]["via_account"])
        b = bot.BATCHES.pop(str(OWNER))
        bot.BATCHES["x"] = {**b, "status": "running", "next": 1, "end": 2, "sent": 0, "skipped": 0}
        app = types.SimpleNamespace(bot=fake)
        asyncio.run(bot._run_batch(app, "x"))
        self.assertEqual(self.fake.get_messages_ids, [1, 2])
        self.assertNotIn("x", bot.BATCHES)

    def test_help_mentions_login(self):
        self.assertIn("/login", bot.START_TEXT)
        self.assertIn("/login", bot._help_text())
        self.assertIn("Restrict Saving Content", bot.START_TEXT)
        self.assertIn("t.me/c/", bot._help_text())


class TestCancelWiresLogin(unittest.TestCase):
    def setUp(self):
        _tmp_session_file()
        us.clear_login_state()

    def tearDown(self):
        us.clear_login_state()

    def test_cmd_cancel_aborts_login(self):
        upd, msg = _update("/login")
        asyncio.run(us.cmd_login(upd, _context(FakeBot())))
        self.assertTrue(us.login_pending(OWNER))
        upd, msg = _update("/batal")
        asyncio.run(bot.cmd_cancel(upd, _context(FakeBot())))
        self.assertFalse(us.login_pending(OWNER))
        self.assertIn("dibatalkan", msg.replies[-1])


if __name__ == "__main__":
    unittest.main()
