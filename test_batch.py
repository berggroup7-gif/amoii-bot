import asyncio, os, tempfile, types, unittest
from pathlib import Path
os.environ.setdefault("TELEGRAM_EXTRACT_BOT_TOKEN", "0:test")
import bot, tlink

class FakeBot:
    def __init__(self): self.calls = []
    async def edit_message_text(self, *a, **k): self.calls.append(("edit", k.get("reply_markup") is not None))
    async def send_message(self, chat_id, text, **k): self.calls.append(("send", text))

class TestBatchRunner(unittest.TestCase):
    def setUp(self):
        bot.BATCH_FILE = Path(tempfile.mkdtemp()) / "b.json"
        bot.BATCHES.clear()
        async def fake_fetch(client, link):
            return tlink.PostContent(error="not_found") if link.msg_id % 3 == 0 else tlink.PostContent(text="x")
        async def fake_send(ctx, chat_id, client, link, pc, batch=False):
            return True
        bot._fetch_post = fake_fetch; bot._send_post = fake_send
        self.app = types.SimpleNamespace(bot=FakeBot())

    def test_run_counts_and_summary(self):
        bot.BATCHES["1"] = dict(chat_id=1, username="chan", start=1, end=10, next=1, sent=0, skipped=0, status="running", status_id=5)
        asyncio.run(bot._run_batch(self.app, "1"))
        self.assertNotIn("1", bot.BATCHES)
        self.assertIn(("send", "🏁 Batch selesai. Dihantar: 7 · Dilangkau: 3"), self.app.bot.calls)

    def test_pause_persists_and_resume(self):
        async def scenario():
            bot.BATCHES["2"] = dict(chat_id=1, username="chan", start=1, end=1000, next=1, sent=0, skipped=0, status="running", status_id=5)
            bot._save_batches()
            bot._start_batch_task(self.app, "2")
            await asyncio.sleep(0.05)
            await bot._batch_action(self.app, self.app.bot, "2", "pause")
            await asyncio.sleep(0.7)
            pos = bot.BATCHES["2"]["next"]
            # simulate restart: reload from disk
            bot.BATCHES.clear(); bot._load_batches()
            self.assertEqual(bot.BATCHES["2"]["status"], "paused")
            self.assertEqual(bot.BATCHES["2"]["next"], pos)
            await bot._post_init(self.app)  # paused batches must not auto-resume
            await asyncio.sleep(0.2)
            self.assertEqual(bot.BATCHES["2"]["next"], pos)
            await bot._batch_action(self.app, self.app.bot, "2", "resume")
            await asyncio.sleep(0.2)
            self.assertGreater(bot.BATCHES["2"]["next"], pos)
            r = await bot._batch_action(self.app, self.app.bot, "2", "stop")
            self.assertIn("dihentikan", r)
            self.assertNotIn("2", bot.BATCHES)
        asyncio.run(scenario())

if __name__ == "__main__":
    unittest.main()
