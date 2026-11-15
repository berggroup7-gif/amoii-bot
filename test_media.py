import asyncio, os, tempfile, types, unittest
from pathlib import Path
os.environ.setdefault("TELEGRAM_EXTRACT_BOT_TOKEN", "0:test")
from telegram.error import BadRequest
import bot, media, tlink


def mk(d: Path, name: str, size: int = 1000) -> Path:
    p = d / name
    if p.suffix.lower() in (".jpg", ".png"):
        from PIL import Image
        Image.new("RGB", (64, 48), (200, 10, 10)).save(p)
    else:
        p.write_bytes(b"\0" * size)
    return p


class FakeBot:
    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)
    async def _rec(self, name, **k):
        if name in self.fail:
            raise BadRequest(f"{name} refused")
        self.calls.append((name, k))
        return types.SimpleNamespace(message_id=1)
    async def send_chat_action(self, *a, **k): pass
    async def send_message(self, chat_id, text, **k): self.calls.append(("send_message", {"text": text}))
    async def send_photo(self, **k): return await self._rec("send_photo", **k)
    async def send_video(self, **k): return await self._rec("send_video", **k)
    async def send_audio(self, **k): return await self._rec("send_audio", **k)
    async def send_animation(self, **k): return await self._rec("send_animation", **k)
    async def send_document(self, **k): return await self._rec("send_document", **k)
    async def send_media_group(self, **k): return await self._rec("send_media_group", **k)


def names(fb): return [c[0] for c in fb.calls if c[0] != "send_message"]


class TestMedia(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def test_kind(self):
        self.assertEqual(media.kind_of(Path("a.JPG")), "photo")
        self.assertEqual(media.kind_of(Path("a.mp4")), "video")
        self.assertEqual(media.kind_of(Path("a.gif")), "animation")
        self.assertEqual(media.kind_of(Path("a.mp3")), "audio")
        self.assertIsNone(media.kind_of(Path("a.pdf")))
        self.assertIsNone(media.kind_of(Path("a.zip")))

    def test_plan(self):
        d = self.d
        items = [(mk(d, f"p{i}.jpg"), f"p{i}") for i in range(12)] + [(mk(d, "x.pdf"), "x"), (mk(d, "v.mp4"), "v"), (mk(d, "big.bin", 5000), "big"), (mk(d, "s.mp3"), "s"), (mk(d, "t.mp3"), "t")]
        pl = media.plan(items, upload_limit=4000)
        self.assertEqual([m for m, _ in pl], ["group", "group", "single", "single", "split", "group"])
        self.assertEqual(len(pl[0][1]), 10)
        self.assertEqual(len(pl[1][1]), 2)
        self.assertIsNone(pl[2][1][0][2])         # pdf -> document
        self.assertEqual(pl[3][1][0][2], "video")  # lone video -> single media

    def test_plan_big_photo_not_in_album(self):
        big = self.d / "huge.jpg"
        big.write_bytes(b"\0" * (media.PHOTO_MAX_BYTES + 1))
        pl = media.plan([(mk(self.d, "a.jpg"), "a"), (big, "h"), (mk(self.d, "b.jpg"), "b")], upload_limit=10**10)
        self.assertEqual([m for m, _ in pl], ["single", "single", "single"])

    def test_compress(self):
        from PIL import Image
        p = self.d / "wide.png"
        Image.new("RGB", (9000, 3000), (1, 2, 3)).save(p)
        self.assertFalse(media.photo_ok(p))  # w+h > 10000
        out = media.compress_photo(p, self.d / "o.jpg")
        self.assertIsNotNone(out)
        self.assertTrue(media.photo_ok(out))

    def test_send_items_media_not_document(self):
        d = self.d
        items = [(mk(d, "a.jpg"), "a"), (mk(d, "b.mp4"), "b"), (mk(d, "c.pdf"), "c"), (mk(d, "d.mp3"), "d"), (mk(d, "e.gif"), "e"), (mk(d, "f.png"), "f")]
        fb = FakeBot()
        res = asyncio.run(bot._send_items(types.SimpleNamespace(bot=fb), 1, items, pause=0))
        self.assertEqual(names(fb), ["send_media_group", "send_document", "send_audio", "send_animation", "send_photo"])
        grp = fb.calls[0][1]["media"]
        self.assertEqual([type(m).__name__ for m in grp], ["InputMediaPhoto", "InputMediaVideo"])
        self.assertTrue(grp[1].supports_streaming)
        self.assertEqual(res, {"sent": 6, "failed": 0, "split_parts": 0})

    def test_group_fallback_one_by_one(self):
        d = self.d
        fb = FakeBot(fail={"send_media_group"})
        res = asyncio.run(bot._send_items(types.SimpleNamespace(bot=fb), 1, [(mk(d, "a.jpg"), "a"), (mk(d, "b.mp4"), "b")], pause=0))
        self.assertEqual(names(fb), ["send_photo", "send_video"])
        self.assertTrue(fb.calls[1][1]["supports_streaming"])
        self.assertEqual(res["sent"], 2)

    def test_video_refused_falls_back_to_document(self):
        fb = FakeBot(fail={"send_video"})
        ok = asyncio.run(bot._send_media_file(types.SimpleNamespace(bot=fb), 1, mk(self.d, "v.mkv"), caption="v"))
        self.assertTrue(ok)
        self.assertEqual(names(fb), ["send_document"])

    def test_post_album(self):
        async def fake_dl(client, url, dest):
            if dest.suffix == ".jpg":
                from PIL import Image
                Image.new("RGB", (32, 32)).save(dest)
            else:
                dest.write_bytes(b"\0" * 100)
        orig = bot._download_url
        bot._download_url = fake_dl
        try:
            fb = FakeBot()
            pc = tlink.PostContent(text="hello", photos=["u1", "u2"], videos=["v1"])
            link = types.SimpleNamespace(username="chan", msg_id=5)
            ok = asyncio.run(bot._send_post(types.SimpleNamespace(bot=fb), 1, None, link, pc))
            self.assertTrue(ok)
            self.assertEqual(names(fb), ["send_media_group"])
            self.assertEqual(len(fb.calls[-1][1]["media"]), 3)
        finally:
            bot._download_url = orig


if __name__ == "__main__":
    unittest.main()
