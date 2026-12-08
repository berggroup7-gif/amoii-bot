"""Unit tests for the Save Restricted port (saverestrict/). All Telegram/Mongo I/O is mocked."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import types
import unittest
from pathlib import Path

os.environ["TELEGRAM_EXTRACT_BOT_TOKEN"] = "0:test"
os.environ["AMOII_INTERNAL_SECRET"] = "test-internal-secret-for-unit-tests"
os.environ["TELEGRAM_API_ID"] = "12345"
os.environ["TELEGRAM_API_HASH"] = "dummyhash"
os.environ.pop("DB_URI", None)
_ACCESS = Path(tempfile.mkdtemp()) / "access.json"
os.environ["AMOII_ACCESS_FILE"] = str(_ACCESS)

from pyrogram import errors as perr  # noqa: E402
from telegram import Update  # noqa: E402

import access  # noqa: E402
import bot  # noqa: E402
import saverestrict  # noqa: E402
from saverestrict import crypto, db as srdb, links, login, strings  # noqa: E402

OWNER = access.IAMBERGS_ID
STRANGER = 777000111


def run(coro):
    return asyncio.run(coro)


# ---------------- fakes ----------------
class FakeCursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def __aiter__(self):
        self._it = iter(self._docs)
        return self

    async def __anext__(self):
        try:
            return next(self._it)
        except StopIteration:
            raise StopAsyncIteration


class FakeCollection:
    def __init__(self):
        self.docs: list[dict] = []

    def _find(self, q):
        return next((d for d in self.docs if all(d.get(k) == v for k, v in q.items())), None)

    async def find_one(self, q):
        d = self._find(q)
        return dict(d) if d else None

    async def insert_one(self, doc):
        self.docs.append(dict(doc))

    async def update_one(self, q, upd, upsert=False):
        d = self._find(q)
        if d is None:
            if not upsert:
                return
            d = dict(q)
            self.docs.append(d)
        for k, v in upd.get("$set", {}).items():
            d[k] = v
        for k in upd.get("$unset", {}):
            d.pop(k, None)
        for k, v in upd.get("$addToSet", {}).items():
            cur = d.setdefault(k, [])
            for x in v["$each"]:
                if x not in cur:
                    cur.append(x)
        for k, v in upd.get("$pull", {}).items():
            d[k] = [x for x in d.get(k, []) if x not in v["$in"]]

    async def count_documents(self, q):
        return len(self.docs)

    def find(self, q):
        return FakeCursor(self.docs)

    async def delete_many(self, q):
        self.docs = [d for d in self.docs if not all(d.get(k) == v for k, v in q.items())]


class FakeMongo(dict):
    def __missing__(self, name):
        dbobj = types.SimpleNamespace(users=FakeCollection())
        self[name] = dbobj
        return dbobj


def fake_db():
    d = srdb.Database("mongodb://unused", "SaveRestricted2", client=FakeMongo())
    srdb.set_db(d)
    return d


class FakeMsg:
    def __init__(self, text="", reply_to=None):
        self.text = text
        self.replies = []
        self.edits = []
        self.deleted = False
        self.message_id = 7
        self.chat_id = 1
        self.reply_to_message = reply_to

    async def reply_text(self, text, **k):
        self.replies.append(text)
        return self

    async def edit_text(self, text, **k):
        self.edits.append(text)
        return self

    async def delete(self):
        self.deleted = True


class FakeBot:
    def __init__(self):
        self.calls = []

    async def send_message(self, chat_id, text, **k):
        self.calls.append(("send", chat_id, text))
        return types.SimpleNamespace(chat_id=chat_id, message_id=11)

    async def copy_message(self, **k):
        self.calls.append(("copy", k))

    async def send_document(self, **k):
        self.calls.append(("send_document", k["document"].filename, k.get("caption")))
        return types.SimpleNamespace(chat_id=k["chat_id"], message_id=12)


def make_update(text, user_id=OWNER, typ="private"):
    msg = FakeMsg(text)
    upd = types.SimpleNamespace(
        message=msg, effective_message=msg,
        effective_chat=types.SimpleNamespace(id=1, type=typ),
        effective_user=types.SimpleNamespace(id=user_id, username="iambergs" if user_id == OWNER else "x",
                                             first_name="T", full_name="T"),
        get_bot=lambda: FakeBot(),
    )
    return upd, msg


def ctx(fbot=None, args=None):
    fbot = fbot or FakeBot()
    return types.SimpleNamespace(bot=fbot, args=args or [], application=types.SimpleNamespace(bot=fbot, bot_data={}))


class FakePyroClient:
    """Stands in for pyrogram.Client (login and fetch)."""
    instances: list = []

    def __init__(self, name, session_string=None):
        self.name, self.session_string = name, session_string
        self.connected = False
        self.need_2fa = True
        self.messages = {}
        FakePyroClient.instances.append(self)

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def send_code(self, phone):
        return types.SimpleNamespace(phone_code_hash="HASH")

    async def sign_in(self, phone, h, code):
        if code != "12345":
            raise perr.PhoneCodeInvalid()
        if self.need_2fa:
            raise perr.SessionPasswordNeeded()

    async def check_password(self, pw):
        if pw != "pw":
            raise perr.PasswordHashInvalid()

    async def export_session_string(self):
        return "PYRO_SESSION_PLAINTEXT_FAKE"

    async def get_messages(self, chat, mid):
        return self.messages.get(mid)


# ---------------- tests ----------------
class TestEncryption(unittest.TestCase):
    def test_roundtrip_and_prefix(self):
        ct = crypto.encrypt("SECRET_SESSION")
        self.assertTrue(ct.startswith(crypto.PREFIX))
        self.assertNotIn("SECRET_SESSION", ct)
        self.assertEqual(crypto.decrypt(ct), "SECRET_SESSION")

    def test_wrong_key_returns_none(self):
        ct = crypto.encrypt("SECRET_SESSION")
        old = os.environ["AMOII_INTERNAL_SECRET"]
        os.environ["AMOII_INTERNAL_SECRET"] = "another-key"
        try:
            self.assertIsNone(crypto.decrypt(ct))
        finally:
            os.environ["AMOII_INTERNAL_SECRET"] = old

    def test_key_differs_from_owner_session_key(self):
        import user_session
        ct = crypto.encrypt("X")[len(crypto.PREFIX):]
        with self.assertRaises(Exception):
            user_session.decrypt_session(ct)

    def test_db_stores_only_ciphertext(self):
        d = fake_db()
        run(d.set_session(5, "SECRET_SESSION"))
        raw = d.col.docs[0]["session"]
        self.assertTrue(crypto.is_encrypted(raw))
        self.assertNotIn("SECRET_SESSION", json.dumps(d.col.docs))
        self.assertEqual(run(d.get_session(5)), "SECRET_SESSION")

    def test_legacy_plaintext_migrated(self):
        d = fake_db()
        d.col.docs.append({"id": 6, "session": "LEGACY_PLAIN"})
        self.assertEqual(run(d.get_session(6)), "LEGACY_PLAIN")
        self.assertTrue(crypto.is_encrypted(d.col.docs[0]["session"]))


class TestNoDatabase(unittest.TestCase):
    def setUp(self):
        srdb.set_db(None)
        os.environ.pop("DB_URI", None)

    def test_commands_report_unavailable(self):
        upd, msg = make_update("/userlogin")
        run(login.cmd_userlogin(upd, ctx()))
        self.assertEqual(msg.replies, [strings.UNAVAILABLE])
        upd, msg = make_update("/settings")
        run(saverestrict.commands.cmd_settings(upd, ctx()))
        self.assertEqual(msg.replies, [strings.UNAVAILABLE])

    def test_link_falls_through_to_amoii(self):
        upd, msg = make_update("https://t.me/somechannel/5")
        self.assertFalse(run(saverestrict.try_handle_link(upd, ctx())))
        self.assertEqual(msg.replies, [])

    def test_invalid_uri_does_not_crash(self):
        os.environ["DB_URI"] = "mongodb://"  # empty host -> pymongo ConfigurationError
        try:
            self.assertIsNone(srdb.get_db())
        finally:
            os.environ.pop("DB_URI", None)
            srdb.set_db(None)

    def test_app_builds_without_db(self):
        app = bot._build_application("123:abc")
        bot.register_handlers(app)
        self.assertIn(-1, app.handlers)


class TestRegistration(unittest.TestCase):
    def setUp(self):
        self.app = bot._build_application("123:abc")
        bot.register_handlers(self.app)

    def _commands(self, group=0):
        out = {}
        for h in self.app.handlers.get(group, []):
            for c in getattr(h, "commands", ()):
                out[c] = h.callback
        return out

    def test_gate_runs_before_everything(self):
        gate = self.app.handlers[-1]
        self.assertEqual(len(gate), 1)
        self.assertIs(gate[0].callback, bot.gate_access)
        self.assertEqual(sorted(g for g in self.app.handlers if g < 0), [-1])

    def test_owner_commands_unchanged_and_new_names(self):
        cmds = self._commands()
        self.assertIs(cmds["login"], bot.cmd_login)
        self.assertIs(cmds["logout"], bot.cmd_logout)
        self.assertIs(cmds["akaun"], bot.cmd_akaun)
        self.assertIs(cmds["start"], bot.cmd_start)
        self.assertIs(cmds["help"], bot.cmd_help)
        self.assertIs(cmds["cancel"], bot.cmd_cancel)
        self.assertIs(cmds["userlogin"], login.cmd_userlogin)
        self.assertIs(cmds["userlogout"], login.cmd_userlogout)

    def test_dropped_commands_absent(self):
        cmds = self._commands()
        for name in ("dblink", "premium", "myplan", "plan", "add_premium", "remove_premium", "cmd"):
            self.assertNotIn(name, cmds)

    def test_no_duplicate_command_names(self):
        seen = []
        for h in self.app.handlers[0]:
            seen.extend(getattr(h, "commands", ()))
        self.assertEqual(len(seen), len(set(seen)))

    def test_callback_patterns_are_disjoint(self):
        from telegram.ext import CallbackQueryHandler
        pats = {h.pattern.pattern: h.callback for h in self.app.handlers[0] if isinstance(h, CallbackQueryHandler)}
        self.assertIs(pats["^sr:"], saverestrict.commands.on_callback)
        self.assertIs(pats["^b:"], bot.on_batch_button)
        self.assertNotIn(None, pats)


class TestAllowListGating(unittest.TestCase):
    """Drive real updates through Application.process_update: strangers never reach new handlers."""

    def setUp(self):
        _ACCESS.write_text(json.dumps({"helloojaja_id": None, "allowed": []}), encoding="utf-8")
        self.calls = []
        self._orig = dict(saverestrict.COMMANDS)
        self._orig_cb = saverestrict.commands.on_callback

        def spy(name):
            async def _f(update, context):
                self.calls.append((name, update.effective_user.id))
            return _f
        for name in saverestrict.COMMANDS:
            saverestrict.COMMANDS[name] = spy(name)
        saverestrict.commands.on_callback = spy("sr_callback")
        self.app = bot._build_application("123:abc")
        bot.register_handlers(self.app)
        self.app._initialized = True  # skip network get_me(); routing only
        from telegram import User
        self.app.bot._bot_user = User(id=123, is_bot=True, first_name="Amoii", username="AmoiibOT")

    def tearDown(self):
        saverestrict.COMMANDS.clear()
        saverestrict.COMMANDS.update(self._orig)
        saverestrict.commands.on_callback = self._orig_cb

    def _cmd_update(self, uid, text, uname):
        data = {"update_id": 1, "message": {
            "message_id": 1, "date": 0, "text": text,
            "chat": {"id": uid, "type": "private"},
            "from": {"id": uid, "is_bot": False, "first_name": "T", "username": uname},
            "entities": [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]}}
        return Update.de_json(data, self.app.bot)

    def _cb_update(self, uid, data_str, uname):
        data = {"update_id": 2, "callback_query": {
            "id": "1", "chat_instance": "x", "data": data_str,
            "from": {"id": uid, "is_bot": False, "first_name": "T", "username": uname},
            "message": {"message_id": 3, "date": 0, "chat": {"id": uid, "type": "private"}}}}
        return Update.de_json(data, self.app.bot)

    def test_stranger_ignored_for_all_new_commands(self):
        for name in self._orig:
            run(self.app.process_update(self._cmd_update(STRANGER, f"/{name}", "stranger")))
        run(self.app.process_update(self._cb_update(STRANGER, "sr:dump", "stranger")))
        self.assertEqual(self.calls, [])

    def test_owner_reaches_new_commands(self):
        for name in ("userlogin", "userlogout", "settings", "set_caption", "setchat"):
            run(self.app.process_update(self._cmd_update(OWNER, f"/{name}", "iambergs")))
        run(self.app.process_update(self._cb_update(OWNER, "sr:dump", "iambergs")))
        self.assertEqual([c[0] for c in self.calls],
                         ["userlogin", "userlogout", "settings", "set_caption", "setchat", "sr_callback"])

    def test_izin_added_user_allowed(self):
        access.add_allowed(STRANGER, None)
        self.assertTrue(access.is_allowed(STRANGER, "stranger"))
        run(self.app.process_update(self._cmd_update(STRANGER, "/userlogin", "stranger")))
        self.assertEqual(self.calls, [("userlogin", STRANGER)])


class TestLoginFlow(unittest.TestCase):
    def setUp(self):
        self.d = fake_db()
        FakePyroClient.instances.clear()
        login.set_client_factory(FakePyroClient)
        login.LOGIN_STATE.clear()

    def tearDown(self):
        login.set_client_factory(None)
        login.LOGIN_STATE.clear()

    def test_full_login_with_2fa_stores_encrypted(self):
        upd, msg = make_update("/userlogin")
        run(login.cmd_userlogin(upd, ctx()))
        self.assertTrue(login.is_pending(OWNER))
        for text in ("+60123456789", "1 2 3 4 5", "pw"):
            upd, msg = make_update(text)
            self.assertTrue(run(saverestrict.handle_text(upd, ctx())))
        self.assertIn(strings.LOGIN_OK, msg.replies)
        self.assertTrue(msg.deleted)  # password message removed
        self.assertFalse(login.is_pending(OWNER))
        raw = self.d.col.docs[0]["session"]
        self.assertTrue(crypto.is_encrypted(raw))
        self.assertEqual(run(self.d.get_session(OWNER)), "PYRO_SESSION_PLAINTEXT_FAKE")

    def test_cancel_routes_to_saverestrict_first(self):
        run(login.cmd_userlogin(make_update("/userlogin")[0], ctx()))
        called = []
        orig = bot.user_session.cmd_batal_login

        async def amoii_cancel(u, c):
            called.append(1)
            return True
        bot.user_session.cmd_batal_login = amoii_cancel
        try:
            upd, msg = make_update("/cancel")
            run(bot.cmd_cancel(upd, ctx()))
        finally:
            bot.user_session.cmd_batal_login = orig
        self.assertEqual(called, [])
        self.assertIn(strings.LOGIN_CANCELLED, msg.replies)
        self.assertFalse(login.is_pending(OWNER))

    def test_cancel_without_sr_state_falls_back_to_amoii(self):
        called = []
        orig = bot.user_session.cmd_batal_login

        async def amoii_cancel(u, c):
            called.append(1)
            return True
        bot.user_session.cmd_batal_login = amoii_cancel
        try:
            run(bot.cmd_cancel(make_update("/cancel")[0], ctx()))
        finally:
            bot.user_session.cmd_batal_login = orig
        self.assertEqual(called, [1])

    def test_cancel_stops_running_task(self):
        ev = asyncio.Event()
        links.RUNNING[OWNER] = ev
        try:
            upd, msg = make_update("/cancel")
            self.assertTrue(run(saverestrict.cancel(upd, ctx())))
            self.assertTrue(ev.is_set())
        finally:
            links.RUNNING.pop(OWNER, None)


class TestLinkRouting(unittest.TestCase):
    def setUp(self):
        self.d = fake_db()
        FakePyroClient.instances.clear()
        login.set_client_factory(FakePyroClient)
        self.post_calls = []
        self._orig_post = bot.handle_post_link

        async def fake_post(update, context):
            self.post_calls.append(update.message.text)
        bot.handle_post_link = fake_post

    def tearDown(self):
        login.set_client_factory(None)
        bot.handle_post_link = self._orig_post

    def test_parse(self):
        self.assertEqual(links.parse("https://t.me/c/123456/78").chat, -100123456)
        r = links.parse("https://t.me/somechan/10-12")
        self.assertEqual((r.chat, r.first, r.last), ("somechan", 10, 12))
        self.assertEqual(links.parse("https://t.me/b/somebot/4").chat, "somebot")
        self.assertIsNone(links.parse("hello"))

    def test_without_session_uses_amoii_path(self):
        upd, msg = make_update("https://t.me/somechan/10")
        run(bot.handle_password_text(upd, ctx()))
        self.assertEqual(self.post_calls, ["https://t.me/somechan/10"])
        self.assertEqual(FakePyroClient.instances, [])

    def test_with_session_uses_user_account(self):
        run(self.d.set_session(OWNER, "SESSION"))
        made = []

        def factory(name, session_string=None):
            c = FakePyroClient(name, session_string)
            c.messages[10] = types.SimpleNamespace(empty=False, text="hello restricted", caption=None)
            made.append(c)
            return c
        login.set_client_factory(factory)
        fbot = FakeBot()
        upd, msg = make_update("https://t.me/somechan/10")
        run(bot.handle_password_text(upd, ctx(fbot)))
        self.assertEqual(self.post_calls, [])
        self.assertEqual(made[0].session_string, "SESSION")
        self.assertIn(("send", 1, "hello restricted"), fbot.calls)
        self.assertFalse(made[0].connected)  # disconnected afterwards
        self.assertFalse(links.is_running(OWNER))

    def test_media_download_send_and_dump(self):
        run(self.d.set_session(OWNER, "SESSION"))
        run(self.d.set_dump_chat(OWNER, -100999))
        run(self.d.add_delete_words(OWNER, ["@spam"]))
        doc = types.SimpleNamespace(file_size=5, thumbs=None)
        m = types.SimpleNamespace(empty=False, document=doc, text=None, caption="orig @spam cap")

        class C(FakePyroClient):
            async def download_media(self, msg, file_name=None, progress=None):
                p = Path(file_name) / "file @spam.txt"
                p.write_bytes(b"hello")
                if progress:
                    await progress(5, 5)
                return str(p)

        made = []

        def factory(name, session_string=None):
            c = C(name, session_string)
            c.messages[3] = m
            made.append(c)
            return c
        login.set_client_factory(factory)
        fbot = FakeBot()
        upd, msg = make_update("https://t.me/c/123456/3")
        self.assertTrue(run(saverestrict.try_handle_link(upd, ctx(fbot))))
        sends = [c for c in fbot.calls if c[0] == "send_document"]
        self.assertEqual(sends, [("send_document", "file .txt", "orig  cap")])
        copies = [c for c in fbot.calls if c[0] == "copy"]
        self.assertEqual(copies[0][1]["chat_id"], -100999)
        self.assertEqual(list(Path(tempfile.gettempdir()).glob(links.TMP_PREFIX + "*")), [])

    def test_caption_words(self):
        cap = links.build_caption(custom="{filename} | {size}", filename="a.mp4", size=2048, original="x",
                                  delete_words=["@ads"], replace_words={"a.mp4": "b.mp4"})
        self.assertEqual(cap, "b.mp4 | 2.00 KB")
        self.assertEqual(links.apply_words("hi @ads there", ["@ads"], {}), "hi  there")


class RichBot(FakeBot):
    """send_message returns an editable/deletable status message."""
    async def send_message(self, chat_id, text, **k):
        self.calls.append(("send", chat_id, text))
        m = FakeMsg(text)
        m.chat_id = chat_id
        return m


class TestLimitsAndProtectedFallback(unittest.TestCase):
    def setUp(self):
        self.d = fake_db()
        links.RUNNING.clear()
        links._SLOTS = None
        links.ACTIVE = 0
        self._env = os.environ.get("SR_MAX_JOBS")
        os.environ["SR_MAX_JOBS"] = "2"
        login.set_client_factory(FakePyroClient)
        self._orig_fetch = links.fetch_one

    def tearDown(self):
        links.fetch_one = self._orig_fetch
        login.set_client_factory(None)
        links._SLOTS = None
        links.RUNNING.clear()
        if self._env is None:
            os.environ.pop("SR_MAX_JOBS", None)
        else:
            os.environ["SR_MAX_JOBS"] = self._env

    def test_global_limit_and_per_user_limit(self):
        stats = {"now": 0, "peak": 0}

        async def slow_fetch(*a, **k):
            stats["now"] += 1
            stats["peak"] = max(stats["peak"], stats["now"])
            await asyncio.sleep(0.05)
            stats["now"] -= 1
            return True
        links.fetch_one = slow_fetch

        async def main():
            link = links.SRLink(chat="somechan", first=1, last=1, ref="t.me/somechan")
            users = [101, 102, 103, 104]
            res = await asyncio.gather(*[
                links.process_range(RichBot(), u, u, link, "S") for u in users])
            # a second job for a user that already has one is refused, not queued
            t1 = asyncio.create_task(links.process_range(RichBot(), 201, 201, link, "S"))
            await asyncio.sleep(0)
            dup = await links.process_range(RichBot(), 201, 201, link, "S")
            await t1
            return res, dup
        res, dup = run(main())
        self.assertEqual(res, ["done"] * 4)
        self.assertEqual(dup, "busy")
        self.assertLessEqual(stats["peak"], 2)
        self.assertEqual(links.ACTIVE, 0)
        self.assertEqual(links.RUNNING, {})

    def test_cancel_while_queued(self):
        async def slow_fetch(*a, **k):
            await asyncio.sleep(0.3)
            return True
        links.fetch_one = slow_fetch

        async def main():
            link = links.SRLink(chat="c", first=1, last=1, ref="t.me/c")
            bots = [RichBot() for _ in range(3)]
            a = asyncio.create_task(links.process_range(bots[0], 1, 1, link, "S"))
            b = asyncio.create_task(links.process_range(bots[1], 2, 2, link, "S"))
            await asyncio.sleep(0.05)
            c = asyncio.create_task(links.process_range(bots[2], 3, 3, link, "S"))
            await asyncio.sleep(0.05)
            self.assertTrue(links.cancel(3))
            await asyncio.gather(a, b, c)
        run(main())
        self.assertEqual(links.ACTIVE, 0)

    def test_parse_text_range_and_two_links(self):
        r = links.parse_text("https://t.me/c/123456/10-12")
        self.assertEqual((r.chat, r.first, r.last), (-100123456, 10, 12))
        r = links.parse_text("https://t.me/somechan/5 https://t.me/somechan/9")
        self.assertEqual((r.chat, r.first, r.last), ("somechan", 5, 9))
        r = links.parse_text("/batch https://t.me/c/123456/3 https://t.me/c/123456/8")
        self.assertEqual((r.chat, r.first, r.last), (-100123456, 3, 8))

    def test_fallback_protected_states(self):
        link = links.SRLink(chat="somechan", first=1, last=1, ref="t.me/somechan")
        srdb.set_db(None)
        self.assertEqual(run(links.fallback_protected(RichBot(), OWNER, 1, link)), "unavailable")
        self.d = fake_db()
        self.assertEqual(run(links.fallback_protected(RichBot(), OWNER, 1, link)), "nosession")
        run(self.d.set_session(OWNER, "SESSION"))
        called = []

        async def fake_fetch(*a, **k):
            called.append(a[4:6])
            return True
        links.fetch_one = fake_fetch
        self.assertEqual(run(links.fallback_protected(RichBot(), OWNER, 1, link)), "done")
        self.assertEqual(len(called), 1)

    def test_amoii_protected_without_session_says_userlogin(self):
        replies = []

        async def reply(t):
            replies.append(t)
        run(bot._protected_to_saverestrict(RichBot(), OWNER, 1, chat="somechan", first=1, last=3,
                                           ref="t.me/somechan", reply=reply))
        self.assertEqual(len(replies), 1)
        self.assertIn("/userlogin", replies[0])
        self.assertNotIn("tidak disokong", replies[0])

    def test_amoii_protected_with_session_uses_saverestrict(self):
        run(self.d.set_session(OWNER, "SESSION"))
        seen = []

        async def fake_fetch(context, acc, user_id, chat_id, link, mid, cancel_ev, status):
            seen.append((link.chat, mid))
            return True
        links.fetch_one = fake_fetch
        fbot = RichBot()
        run(bot._protected_to_saverestrict(fbot, OWNER, 1, chat=-100123456, first=4, last=6,
                                           ref="t.me/c/123456"))
        self.assertEqual(seen, [(-100123456, 4), (-100123456, 5), (-100123456, 6)])
        self.assertFalse(any("tidak disokong" in str(c) for c in fbot.calls))

    def test_disk_full_is_reported_and_cleaned(self):
        from extract import DiskFull
        run(self.d.set_session(OWNER, "SESSION"))

        async def full(*a, **k):
            raise DiskFull("Ruang cakera tidak mencukupi untuk muat turun.")
        links.fetch_one = full
        fbot = RichBot()
        link = links.SRLink(chat="c", first=1, last=2, ref="t.me/c")
        self.assertEqual(run(links.process_range(fbot, OWNER, 1, link, "S")), "done")
        self.assertTrue(any("Ruang cakera" in str(c) for c in fbot.calls))
        self.assertEqual(links.RUNNING, {})


if __name__ == "__main__":
    unittest.main(verbosity=1)
