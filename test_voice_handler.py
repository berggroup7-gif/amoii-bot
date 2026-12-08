"""Synthetic end-to-end: fake Update/bot, real ffmpeg; asserts sendVoice gets OGG Opus."""
import asyncio, os, shutil, subprocess, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
os.environ.pop("TELEGRAM_API_BASE_URL", None)
import bot, voice


class FakeTgFile:
    def __init__(self, src): self.src = src; self.file_path = "https://x/y.mp3"
    async def download_to_drive(self, custom_path): shutil.copy(self.src, custom_path)


class FakeStatus:
    def __init__(self): self.texts = []
    async def edit_text(self, t, **k): self.texts.append(t)


def _content(f):
    """Uploads now stream an open file handle (read_file_handle=False)."""
    c = f.input_file_content
    return c if isinstance(c, (bytes, bytearray)) else c.read()


class FakeBot:
    def __init__(self, src): self.src = src; self.voices = []
    async def get_file(self, fid): return FakeTgFile(self.src)
    async def send_chat_action(self, *a, **k): pass
    async def send_voice(self, chat_id, voice, caption, **kw):
        data = _content(voice)
        self.voices.append((chat_id, caption, kw.get("duration"), data[:4]))
    async def send_video_note(self, chat_id, video_note, length, **kw):
        self.voices.append((chat_id, length, kw.get("duration"), _content(video_note)[4:8]))


@unittest.skipUnless(shutil.which("ffmpeg"), "no ffmpeg")
class T(unittest.TestCase):
    def test_flow(self):
        d = Path(tempfile.mkdtemp())
        src = d / "lagu.m4a"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=300:d=5", str(src)], check=True)
        fb = FakeBot(src); st = FakeStatus()
        async def reply_text(t): st.texts.append(t); return st
        msg = SimpleNamespace(reply_text=reply_text)
        upd = SimpleNamespace(message=msg, effective_chat=SimpleNamespace(id=1))
        ctx = SimpleNamespace(bot=fb)
        asyncio.run(bot._handle_audio_to_voice(upd, ctx, "fid", "lagu.m4a", src.stat().st_size))
        self.assertEqual(len(fb.voices), 1, st.texts)
        chat, cap, dur, magic = fb.voices[0]
        self.assertEqual((chat, magic), (1, b"OggS"))
        self.assertIn("lagu.m4a", cap); self.assertGreaterEqual(dur, 4)
        self.assertIn("✅", st.texts[-1])

    def test_video_note(self):
        d = Path(tempfile.mkdtemp()); src = d / "klip.mov"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=s=320x568:d=3:r=25",
                        "-f", "lavfi", "-i", "sine=d=3", "-shortest", "-c:v", "libx264", "-c:a", "aac", str(src)], check=True)
        fb = FakeBot(src); st = FakeStatus()
        async def reply_text(t): st.texts.append(t); return st
        upd = SimpleNamespace(message=SimpleNamespace(reply_text=reply_text), effective_chat=SimpleNamespace(id=1))
        asyncio.run(bot._handle_video_to_note(upd, SimpleNamespace(bot=fb), "fid", "klip.mov", src.stat().st_size, None))
        self.assertEqual(len(fb.voices), 1, st.texts)
        self.assertEqual(fb.voices[0][1], 384); self.assertEqual(fb.voices[0][3], b"ftyp")
        asyncio.run(bot._handle_video_to_note(upd, SimpleNamespace(bot=fb), "fid", "klip.mov", 1, "asal"))
        self.assertEqual(len(fb.voices), 1); self.assertIn("asal", st.texts[-1])


if __name__ == "__main__":
    unittest.main()
