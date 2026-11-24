"""Container mode: HTTP ingest -> update_queue, dedupe, busy/state endpoints (no network)."""
import asyncio, json, os, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
os.environ.pop("TELEGRAM_API_BASE_URL", None)
import bot
from telegram import Update
from telegram.ext import ApplicationHandlerStop


def upd(chat=1, mid=5, uid=100):
    return Update.de_json({"update_id": uid, "message": {"message_id": mid, "date": 0,
                           "chat": {"id": chat, "type": "private"}, "from": {"id": chat, "is_bot": False, "first_name": "x"},
                           "text": "hai"}}, None)


class T(unittest.TestCase):
    def test_dedupe(self):
        bot._SEEN = None
        asyncio.run(bot.dedupe_updates(upd(uid=1), None))
        with self.assertRaises(ApplicationHandlerStop):
            asyncio.run(bot.dedupe_updates(upd(uid=999), None))  # same message, other source
        asyncio.run(bot.dedupe_updates(upd(mid=6), None))

    def test_busy(self):
        b = bot.is_busy()
        d = Path(tempfile.mkdtemp(prefix="tgvoice_"))
        self.assertTrue(bot.is_busy()["busy"]); d.rmdir()
        self.assertEqual(bot.is_busy()["jobs"], b["jobs"])

    def test_http(self):
        from aiohttp import ClientSession
        async def run():
            q = asyncio.Queue()
            app = SimpleNamespace(bot=None, update_queue=q)
            os.environ["AMOII_INTERNAL_SECRET"] = "s3"
            await bot._serve_container(app, 18089)
            async with ClientSession() as cs:
                r = await cs.post("http://127.0.0.1:18089/update", json={"update_id": 1}, headers={"X-Amoii-Internal": "nope"})
                self.assertEqual(r.status, 403)
                r = await cs.post("http://127.0.0.1:18089/update", data=json.dumps(upd().to_dict()),
                                  headers={"X-Amoii-Internal": "s3", "content-type": "application/json"})
                self.assertEqual(r.status, 200)
                self.assertEqual(q.qsize(), 1)
                r = await cs.get("http://127.0.0.1:18089/busy"); self.assertIn("busy", await r.json())
                r = await cs.get("http://127.0.0.1:18089/state", headers={"X-Amoii-Internal": "s3"})
                self.assertIn("batches", await r.json())
        asyncio.run(run())

    def test_session_export_roundtrip(self):
        import base64, io, tarfile
        d = Path(tempfile.mkdtemp()); tok = "123:abc"
        (d / tok / "documents").mkdir(parents=True)
        (d / tok / "td.binlog").write_bytes(b"session")
        (d / tok / "documents" / "big.bin").write_bytes(b"x" * 10)
        (d / "tqueue.binlog").write_bytes(b"q")
        os.environ["TELEGRAM_BOT_API_DATA_DIR"] = str(d); os.environ["TELEGRAM_EXTRACT_BOT_TOKEN"] = tok
        b = bot.export_session(final=False)
        names = tarfile.open(fileobj=io.BytesIO(base64.b64decode(b))).getnames()
        self.assertEqual(sorted(names), ["BOTDIR/td.binlog", "tqueue.binlog"])
        self.assertNotIn(tok, "".join(names))


if __name__ == "__main__":
    unittest.main()
