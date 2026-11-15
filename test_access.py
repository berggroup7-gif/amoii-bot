import asyncio
import os
import tempfile
import types
import unittest
from pathlib import Path

os.environ.setdefault("TELEGRAM_EXTRACT_BOT_TOKEN", "0:test")

import access
import bot
from telegram.ext import ApplicationHandlerStop


class AccessControlTest(unittest.TestCase):
    def setUp(self):
        self._old = access.ACCESS_FILE
        self.dir = Path(tempfile.mkdtemp())
        access.ACCESS_FILE = self.dir / "access.json"

    def tearDown(self):
        access.ACCESS_FILE = self._old

    def test_norm(self):
        self.assertEqual(access._norm("@HelloOjaja"), "helloojaja")
        self.assertEqual(access._norm("iam_bergs"), "iam_bergs")
        self.assertIsNone(access._norm("@"))
        self.assertIsNone(access._norm("bad name"))
        self.assertIsNone(access._norm(None))

    def test_iambergs_always_allowed(self):
        self.assertTrue(access.is_allowed(access.IAMBERGS_ID, "someoneelse"))
        self.assertTrue(access.is_super_owner(access.IAMBERGS_ID, None))
        self.assertFalse(access.is_allowed(99, "iambergs"))  # after no bind of that id; username iambergs without id is NOT enough (id is known)

    def test_helloojaja_binds_then_id_only(self):
        self.assertFalse(access.is_allowed(42, "intruder"))
        self.assertTrue(access.is_allowed(777, "HelloOjaja"))
        self.assertTrue(access.is_super_owner(777, "HelloOjaja"))
        data = access._load()
        self.assertEqual(data["helloojaja_id"], 777)
        # After binding, username alone must not grant access
        self.assertFalse(access.is_allowed(888, "helloojaja"))
        self.assertFalse(access.is_super_owner(888, "helloojaja"))
        # Bound id remains allowed even if username changes
        self.assertTrue(access.is_allowed(777, "newname"))
        self.assertTrue(access.is_super_owner(777, None))

    def test_add_remove_list_by_id_and_username(self):
        msg = access.add_allowed(123, "Ali_User")
        self.assertIn("123", msg)
        self.assertIn("ali_user", msg.lower())
        self.assertEqual(access.add_allowed(123, None), "Pengguna itu sudah ada dalam senarai.")
        self.assertTrue(access.is_allowed(123, "other"))  # id match after stored
        # pending username binds on first message
        self.assertIn("belum diikat", access.add_allowed(None, "@siti"))
        self.assertFalse(access.is_allowed(555, "bukan"))
        self.assertTrue(access.is_allowed(556, "Siti"))
        self.assertTrue(access.is_allowed(556, "changed"))  # id only after bind
        self.assertFalse(access.is_allowed(557, "siti"))
        listing = access.format_list()
        self.assertIn("@iambergs", listing)
        self.assertIn("@helloojaja", listing)
        self.assertIn("123", listing)
        self.assertIn("556", listing)
        self.assertIn("Dibuang", access.remove_allowed(123, None))
        self.assertFalse(access.is_allowed(123, "ali_user"))
        self.assertIn("tiada", access.remove_allowed(123, None))
        self.assertIn("Dibuang", access.remove_allowed(556, None))  # username may have been refreshed after later messages

    def test_cannot_add_or_remove_owners(self):
        self.assertIn("pemilik", access.add_allowed(access.IAMBERGS_ID, None).lower())
        self.assertIn("pemilik", access.add_allowed(None, "@helloojaja").lower())
        self.assertIn("pemilik", access.remove_allowed(access.IAMBERGS_ID, None).lower())
        self.assertIn("pemilik", access.remove_allowed(None, "helloojaja").lower())
        access.is_allowed(9001, "helloojaja")
        self.assertIn("pemilik", access.remove_allowed(9001, None).lower())
        self.assertIn("pemilik", access.add_allowed(9001, None).lower())

    def test_parse_target(self):
        uid, uname, err = access.parse_target("@Foo")
        self.assertEqual((uid, uname, err), (None, "foo", None))
        uid, uname, err = access.parse_target("1139859641")
        self.assertEqual((uid, uname, err), (1139859641, None, None))
        uid, uname, err = access.parse_target(None, reply_user_id=5, reply_username="Bar")
        self.assertEqual((uid, uname, err), (5, "bar", None))
        uid, uname, err = access.parse_target("")
        self.assertIsNotNone(err)
        uid, uname, err = access.parse_target("-3")
        self.assertIsNotNone(err)
        uid, uname, err = access.parse_target("no space ok_user")
        self.assertIsNotNone(err)

    def test_corrupt_file_fails_closed_except_hardcoded_owner(self):
        access.ACCESS_FILE.write_text("{not json", encoding="utf-8")
        self.assertTrue(access.is_allowed(access.IAMBERGS_ID, None))
        self.assertFalse(access.is_allowed(42, "intruder"))
        self.assertFalse(access.is_allowed(777, "helloojaja"))
        self.assertFalse(access.is_super_owner(777, "helloojaja"))
        self.assertIn("rosak", access.add_allowed(1, "x"))
        self.assertTrue(access.ACCESS_FILE.read_text(encoding="utf-8").startswith("{not json"))

    def test_gate_ignores_strangers_allows_owner(self):
        async def run():
            stranger = types.SimpleNamespace(effective_user=types.SimpleNamespace(id=42, username="nope", is_bot=False))
            owner = types.SimpleNamespace(effective_user=types.SimpleNamespace(id=access.IAMBERGS_ID, username="iambergs", is_bot=False))
            nobody = types.SimpleNamespace(effective_user=None)
            bot_user = types.SimpleNamespace(effective_user=types.SimpleNamespace(id=1, username="a_bot", is_bot=True))
            with self.assertRaises(ApplicationHandlerStop):
                await bot.gate_access(stranger, None)
            await bot.gate_access(owner, None)  # no raise
            with self.assertRaises(ApplicationHandlerStop):
                await bot.gate_access(nobody, None)
            with self.assertRaises(ApplicationHandlerStop):
                await bot.gate_access(bot_user, None)
        asyncio.run(run())



if __name__ == "__main__":
    unittest.main()
