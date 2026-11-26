import asyncio
import os
import tempfile
import types
import unittest
from pathlib import Path

os.environ.setdefault("TELEGRAM_EXTRACT_BOT_TOKEN", "0:test")

from telegram.error import BadRequest, Forbidden

import bot
import tlink


class FakeMsg:
    def __init__(self, text):
        self.text = text
        self.replies = []
        self.edits = []

    async def reply_text(self, text, **k):
        self.replies.append(text)
        return self

    async def edit_text(self, text, **k):
        self.edits.append(text)
        return self


class FakeChat:
    def __init__(self, has_protected_content=False, typ="supergroup"):
        self.has_protected_content = has_protected_content
        self.type = typ


class FakeBot:
    def __init__(self):
        self.calls = []
        self.chat = FakeChat()
        self.get_chat_error = None
        self.copy_error = None
        self.copy_errors_by_id = {}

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


def _update(text, chat_id=1, user_id=1):
    msg = FakeMsg(text)
    return types.SimpleNamespace(
        message=msg,
        effective_chat=types.SimpleNamespace(id=chat_id),
        effective_user=types.SimpleNamespace(id=user_id),
    ), msg


def _context(fake_bot):
    return types.SimpleNamespace(bot=fake_bot, application=types.SimpleNamespace(bot=fake_bot))


class TestClassifyAndInspect(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(bot._classify_copy_error(BadRequest("The message can't be copied")), "protected")
        self.assertEqual(bot._classify_copy_error(BadRequest("protected content")), "protected")
        self.assertEqual(bot._classify_copy_error(BadRequest("Message to copy not found")), "missing")
        self.assertEqual(bot._classify_copy_error(BadRequest("message_id_invalid")), "missing")
        self.assertEqual(bot._classify_copy_error(Forbidden("bot is not a member of the supergroup chat")), "inaccessible")
        self.assertEqual(bot._classify_copy_error(BadRequest("Chat not found")), "inaccessible")
        self.assertEqual(bot._classify_copy_error(BadRequest("something else")), "other")

    def test_inspect_protected(self):
        b = FakeBot()
        b.chat = FakeChat(has_protected_content=True)
        err = asyncio.run(bot._inspect_private_source(b, -100123456789))
        self.assertEqual(err, tlink.MSG["protected"])
        self.assertEqual(b.calls, [("get_chat", -100123456789)])
        self.assertFalse(any(c[0] == "copy_message" for c in b.calls))

    def test_inspect_inaccessible(self):
        b = FakeBot()
        b.get_chat_error = Forbidden("bot is not a member of the supergroup chat")
        err = asyncio.run(bot._inspect_private_source(b, -100123456789))
        self.assertEqual(err, tlink.MSG["private_inaccessible"])
        self.assertFalse(any(c[0] == "copy_message" for c in b.calls))

    def test_inspect_ok(self):
        b = FakeBot()
        err = asyncio.run(bot._inspect_private_source(b, -100123456789))
        self.assertIsNone(err)


class TestHandlePrivateLink(unittest.TestCase):
    def test_copy_message_called(self):
        fake = FakeBot()
        update, msg = _update("https://t.me/c/123456789/42")
        asyncio.run(bot.handle_post_link(update, _context(fake)))
        copies = [c for c in fake.calls if c[0] == "copy_message"]
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0][1]["chat_id"], 1)
        self.assertEqual(copies[0][1]["from_chat_id"], -100123456789)
        self.assertEqual(copies[0][1]["message_id"], 42)
        self.assertTrue(any("disalin" in e for e in msg.edits))

    def test_protected_refuses_without_copy(self):
        fake = FakeBot()
        fake.chat = FakeChat(has_protected_content=True)
        update, msg = _update("https://t.me/c/123456789/42")
        asyncio.run(bot.handle_post_link(update, _context(fake)))
        self.assertTrue(any(tlink.MSG["protected"] == r for r in msg.replies))
        self.assertFalse(any(c[0] == "copy_message" for c in fake.calls))

    def test_inaccessible_refuses_without_copy(self):
        fake = FakeBot()
        fake.get_chat_error = BadRequest("Chat not found")
        update, msg = _update("https://t.me/c/123456789/42")
        asyncio.run(bot.handle_post_link(update, _context(fake)))
        self.assertTrue(any(tlink.MSG["private_inaccessible"] == r for r in msg.replies))
        self.assertFalse(any(c[0] == "copy_message" for c in fake.calls))

    def test_copy_protected_error_reported(self):
        fake = FakeBot()
        fake.copy_error = BadRequest("The message can't be copied because it is protected")
        update, msg = _update("https://t.me/c/123456789/42")
        asyncio.run(bot.handle_post_link(update, _context(fake)))
        self.assertTrue(any(tlink.MSG["protected"] == e for e in msg.edits))

    def test_help_mentions_private_and_protected(self):
        self.assertIn("t.me/c/", bot.START_TEXT)
        self.assertIn("Restrict Saving Content", bot.START_TEXT)
        help_text = bot._help_text()
        self.assertIn("t.me/c/", help_text)
        self.assertIn("Restrict Saving Content", help_text)


class TestPrivateBatch(unittest.TestCase):
    def setUp(self):
        bot.BATCH_FILE = Path(tempfile.mkdtemp()) / "b.json"
        bot.BATCHES.clear()
        bot._BATCH_TASKS.clear()

    def test_start_batch_protected(self):
        fake = FakeBot()
        fake.chat = FakeChat(has_protected_content=True)
        update, msg = _update("https://t.me/c/123456789/1-5", chat_id=1, user_id=1)
        rng = tlink.parse_batch(msg.text)
        asyncio.run(bot._start_batch(update, _context(fake), rng))
        self.assertEqual(msg.replies[-1], tlink.MSG["protected"])
        self.assertEqual(bot.BATCHES, {})
        self.assertFalse(any(c[0] == "copy_message" for c in fake.calls))

    def test_start_batch_inaccessible(self):
        fake = FakeBot()
        fake.get_chat_error = Forbidden("bot is not a member")
        update, msg = _update("/batch https://t.me/c/123456789/1 https://t.me/c/123456789/5",
                              chat_id=1, user_id=1)
        rng = tlink.parse_batch(msg.text)
        asyncio.run(bot._start_batch(update, _context(fake), rng))
        self.assertEqual(msg.replies[-1], tlink.MSG["private_inaccessible"])
        self.assertEqual(bot.BATCHES, {})

    def test_run_copies_and_skips_missing(self):
        fake = FakeBot()
        fake.copy_errors_by_id = {
            3: BadRequest("Message to copy not found"),
        }
        bot.BATCHES["1"] = dict(
            chat_id=1, username="", start=1, end=5, next=1, sent=0, skipped=0,
            status="running", status_id=5, source_chat_id=-100123456789, internal_id="123456789",
        )
        app = types.SimpleNamespace(bot=fake)
        asyncio.run(bot._run_batch(app, "1"))
        self.assertNotIn("1", bot.BATCHES)
        copies = [c for c in fake.calls if c[0] == "copy_message"]
        self.assertEqual(len(copies), 5)
        self.assertEqual([c[1]["from_chat_id"] for c in copies], [-100123456789] * 5)
        self.assertEqual([c[1]["message_id"] for c in copies], [1, 2, 3, 4, 5])
        self.assertEqual([c[1]["chat_id"] for c in copies], [1] * 5)
        sends = [c[1] for c in fake.calls if c[0] == "send"]
        self.assertTrue(any("Dihantar: 4" in s and "Dilangkau: 1" in s for s in sends))

    def test_run_stops_on_protected(self):
        fake = FakeBot()
        fake.copy_errors_by_id = {
            2: BadRequest("The message can't be copied because it is protected"),
        }
        bot.BATCHES["1"] = dict(
            chat_id=1, username="", start=1, end=5, next=1, sent=0, skipped=0,
            status="running", status_id=5, source_chat_id=-100123456789, internal_id="123456789",
        )
        app = types.SimpleNamespace(bot=fake)
        asyncio.run(bot._run_batch(app, "1"))
        self.assertNotIn("1", bot.BATCHES)
        copies = [c for c in fake.calls if c[0] == "copy_message"]
        # first message ok, second protected -> stop, do not continue to 3-5
        self.assertEqual([c[1]["message_id"] for c in copies], [1, 2])
        sends = [c[1] for c in fake.calls if c[0] == "send"]
        self.assertTrue(any("dilindungi" in s.lower() or "Restrict Saving Content" in s for s in sends))


class TestPublicUnchanged(unittest.TestCase):
    def test_public_parse_still_works(self):
        p = tlink.parse_link("https://t.me/durov/400")
        self.assertEqual((p.username, p.msg_id, p.chat_id, p.is_private), ("durov", 400, None, False))
        b = tlink.parse_batch("https://t.me/durov/1-10")
        self.assertEqual((b.username, b.start, b.end, b.chat_id), ("durov", 1, 10, None))


if __name__ == "__main__":
    unittest.main()
