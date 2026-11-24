import shutil, subprocess, tempfile, unittest
from pathlib import Path
import videonote as vn


class T(unittest.TestCase):
    def test_detect(self):
        self.assertTrue(vn.is_video("a.MOV", None)); self.assertTrue(vn.is_video("x", "video/mp4"))
        self.assertFalse(vn.is_video("a.zip", "application/zip"))

    def test_mode(self):
        self.assertEqual(vn.caption_mode(None), "trim")
        self.assertEqual(vn.caption_mode("bulat semua"), "split")
        self.assertEqual(vn.caption_mode("Asal"), "skip")

    def test_plan(self):
        self.assertEqual(vn.plan_segments(30, "trim"), [(0, 30)])
        self.assertEqual(vn.plan_segments(150, "trim"), [(0, 60)])
        self.assertEqual(vn.plan_segments(150, "split"), [(0, 60), (60, 60), (120, 30)])
        self.assertEqual(len(vn.plan_segments(99999, "split")), vn.MAX_PARTS)
        self.assertEqual(vn.plan_segments(None, "split"), [(0, 60)])

    @unittest.skipUnless(shutil.which("ffmpeg"), "no ffmpeg")
    def test_convert(self):
        d = Path(tempfile.mkdtemp()); src = d / "v.mp4"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=s=640x360:d=4:r=25",
                        "-f", "lavfi", "-i", "sine=d=4", "-shortest", "-c:v", "libx264", "-c:a", "aac", str(src)], check=True)
        parts, dur = vn.convert(src, d / "o")
        self.assertEqual(len(parts), 1); self.assertGreaterEqual(dur, 4)
        info = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height",
                               "-of", "csv=p=0", str(parts[0])], capture_output=True, text=True).stdout.split()
        self.assertIn("h264,384,384", info); self.assertIn("aac", info)
        old = vn.MAX_SECONDS; vn.MAX_SECONDS = 1.5
        try:
            parts, _ = vn.convert(src, d / "s", mode="split")
        finally:
            vn.MAX_SECONDS = old
        self.assertEqual(len(parts), 3)


if __name__ == "__main__":
    unittest.main()
