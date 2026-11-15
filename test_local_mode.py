import os, tempfile, time, unittest
from pathlib import Path
os.environ["TELEGRAM_API_BASE_URL"] = "http://127.0.0.1:8081"
os.environ.pop("MAX_DOWNLOAD_MB", None)
os.environ["MAX_UPLOAD_MB"] = "2000"; os.environ["SPLIT_PART_MB"] = "1900"
import extract, bot

class T(unittest.TestCase):
    def test_limits(self):
        self.assertEqual(extract.max_download_bytes(), 0)  # unlimited
        self.assertEqual(extract.max_upload_bytes(), 2000 * 1024 * 1024)
        self.assertEqual(extract.split_part_bytes(), 1900 * 1024 * 1024)
        self.assertIn("tiada had", bot._limits_help_lines())
    def test_move_local_file(self):
        d = Path(tempfile.mkdtemp())
        src = d / "srv" / "documents" / "file_1.zip"; src.parent.mkdir(parents=True)
        src.write_bytes(b"abc")
        dest = d / "job" / "a.zip"; dest.parent.mkdir()
        bot._move_local_file(str(src), dest)
        self.assertEqual(dest.read_bytes(), b"abc"); self.assertFalse(src.exists())
    def test_sweep(self):
        d = Path(tempfile.mkdtemp())
        f = d / "123:abc" / "documents" / "old.bin"; f.parent.mkdir(parents=True); f.write_bytes(b"x")
        n = d / "123:abc" / "documents" / "new.bin"; n.write_bytes(b"y")
        old = time.time() - 7200; os.utime(f, (old, old))
        os.environ["TELEGRAM_BOT_API_DATA_DIR"] = str(d)
        bot._sweep_stale()
        self.assertFalse(f.exists()); self.assertTrue(n.exists())

if __name__ == "__main__":
    unittest.main()
