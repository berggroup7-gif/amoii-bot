import shutil, subprocess, tempfile, unittest
from pathlib import Path
import voice


class T(unittest.TestCase):
    def test_is_audio(self):
        self.assertTrue(voice.is_audio("a.MP3", None))
        self.assertTrue(voice.is_audio("x.bin", "audio/mpeg"))
        self.assertTrue(voice.is_audio("lagu.m4a", "application/octet-stream"))
        self.assertFalse(voice.is_audio("a.zip", "application/zip"))
        self.assertFalse(voice.is_audio(None, None))

    def test_cmd(self):
        c = voice.build_cmd(Path("in.mp3"), Path("o/voice_%03d.ogg"), segment_seconds=60)
        for tok in ("libopus", "-ac", "1", "48000", "-vn", "segment", "60"):
            self.assertIn(tok, c)

    @unittest.skipUnless(shutil.which("ffmpeg"), "no ffmpeg")
    def test_convert_and_split(self):
        d = Path(tempfile.mkdtemp())
        src = d / "tone.mp3"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=440:d=7",
                        "-ac", "2", "-ar", "44100", str(src)], check=True)
        parts = voice.convert(src, d / "out", segment_seconds=3)
        self.assertGreaterEqual(len(parts), 2)
        info = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                               "stream=codec_name,channels,sample_rate", "-of", "csv=p=0", str(parts[0])],
                              capture_output=True, text=True).stdout.strip()
        self.assertEqual(info, "opus,48000,1")
        self.assertTrue(voice.probe_duration(parts[0]) >= 1)
        one = voice.convert(src, d / "one")
        self.assertEqual(len(one), 1)

    @unittest.skipUnless(shutil.which("ffmpeg"), "no ffmpeg")
    def test_bad_file(self):
        d = Path(tempfile.mkdtemp())
        bad = d / "x.mp3"; bad.write_bytes(b"not audio")
        with self.assertRaises(voice.VoiceError):
            voice.convert(bad, d / "out")


if __name__ == "__main__":
    unittest.main()
