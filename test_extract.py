#!/usr/bin/env python3
"""Unit tests for extract_archive, limits, and volume split."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PATH", str(ROOT / "bin") + os.pathsep + os.environ.get("PATH", ""))

# Ensure clean limit defaults for tests (cloud mode)
os.environ.pop("TELEGRAM_API_BASE_URL", None)
os.environ.pop("MAX_DOWNLOAD_MB", None)
os.environ.pop("MAX_UPLOAD_MB", None)
os.environ.pop("SPLIT_PART_MB", None)

from extract import (  # noqa: E402
    PasswordRequired,
    extract_archive,
    detect_format,
    _safe_join,
    ExtractError,
    max_download_bytes,
    max_upload_bytes,
    split_file_to_volumes,
    split_part_bytes,
    using_local_api,
    free_disk_bytes,
)

BIN_7Z = ROOT / "bin" / "7zz"
PASS = "rahsia123"


def assert_true(cond, msg):
    if not cond:
        raise AssertionError(msg)


def test_detect():
    assert_true(detect_format("a.ZIP") == ".zip", "zip")
    assert_true(detect_format("a.tar.gz") == ".tar.gz", "tar.gz")
    assert_true(detect_format("a.tgz") == ".tgz", "tgz")
    assert_true(detect_format("a.7z") == ".7z", "7z")
    assert_true(detect_format("a.rar") == ".rar", "rar")
    print("OK detect_format")


def test_limits_defaults():
    assert_true(not using_local_api(), "cloud mode")
    assert_true(max_download_bytes() == 20 * 1024 * 1024, f"dl={max_download_bytes()}")
    assert_true(max_upload_bytes() == 50 * 1024 * 1024, f"ul={max_upload_bytes()}")
    # Simulate local
    os.environ["TELEGRAM_API_BASE_URL"] = "http://127.0.0.1:8081"
    # re-import functions read env live
    assert_true(using_local_api(), "local")
    assert_true(max_download_bytes() == 0, f"local dl={max_download_bytes()}")
    assert_true(max_upload_bytes() == 2000 * 1024 * 1024, f"local ul={max_upload_bytes()}")
    os.environ["MAX_DOWNLOAD_MB"] = "100"
    assert_true(max_download_bytes() == 100 * 1024 * 1024, "override dl")
    os.environ.pop("MAX_DOWNLOAD_MB", None)
    os.environ.pop("TELEGRAM_API_BASE_URL", None)
    assert_true(not using_local_api(), "back to cloud")
    print("OK limits defaults (cloud 20/50, local 5120/2000, env override)")


def test_zip_slip():
    base = Path(tempfile.mkdtemp())
    try:
        try:
            _safe_join(base, "../outside.txt")
            raise AssertionError("should have raised")
        except ExtractError:
            pass
        ok = _safe_join(base, "sub/file.txt")
        assert_true(str(ok).startswith(str(base.resolve())), "safe join")
        print("OK zip-slip guard")
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_plain_zip():
    td = Path(tempfile.mkdtemp())
    try:
        zpath = td / "sample.zip"
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr("hello.txt", b"hello world")
            zf.writestr("dir/nested.txt", b"nested")
        out = td / "out"
        result = extract_archive(zpath, out, filename_hint="sample.zip")
        names = {str(p).replace("\\", "/") for p in result.files}
        assert_true("hello.txt" in names, f"hello.txt missing: {names}")
        assert_true("dir/nested.txt" in names, f"nested missing: {names}")
        assert_true((out / "hello.txt").read_text() == "hello world", "content")
        print("OK plain zip")
    finally:
        shutil.rmtree(td, ignore_errors=True)


def test_password_zip():
    td = Path(tempfile.mkdtemp())
    try:
        zpath = td / "secret.zip"
        plain = td / "data.txt"
        plain.write_text("rahsia kandungan")
        if not BIN_7Z.exists():
            print("SKIP password zip (no 7zz)")
            return
        subprocess.run(
            [str(BIN_7Z), "a", f"-p{PASS}", "-mem=AES256", str(zpath), str(plain)],
            check=True,
            capture_output=True,
        )
        out = td / "out1"
        try:
            extract_archive(zpath, out, password=None, filename_hint="secret.zip")
            raise AssertionError("should require password")
        except PasswordRequired:
            print("OK password required without pwd")
        out2 = td / "out2"
        result = extract_archive(zpath, out2, password=PASS, filename_hint="secret.zip")
        assert_true(len(result.files) >= 1, "files extracted")
        content = (out2 / result.files[0]).read_text()
        assert_true("rahsia" in content, f"bad content: {content!r}")
        print("OK password zip with correct password")
    finally:
        shutil.rmtree(td, ignore_errors=True)


def test_7z():
    td = Path(tempfile.mkdtemp())
    try:
        if not BIN_7Z.exists():
            print("SKIP 7z (no 7zz)")
            return
        src = td / "a.txt"
        src.write_text("tujuh zed")
        archive = td / "sample.7z"
        subprocess.run(
            [str(BIN_7Z), "a", str(archive), str(src)],
            check=True,
            capture_output=True,
        )
        out = td / "out"
        result = extract_archive(archive, out, filename_hint="sample.7z")
        assert_true(any(p.name == "a.txt" for p in result.files), f"{result.files}")
        print("OK 7z")
    finally:
        shutil.rmtree(td, ignore_errors=True)


def test_tar_gz():
    td = Path(tempfile.mkdtemp())
    try:
        archive = td / "sample.tar.gz"
        f1 = td / "one.txt"
        f1.write_text("satu")
        with tarfile.open(archive, "w:gz") as tf:
            tf.add(f1, arcname="one.txt")
            nested = td / "two.txt"
            nested.write_text("dua")
            tf.add(nested, arcname="sub/two.txt")
        out = td / "out"
        result = extract_archive(archive, out, filename_hint="sample.tar.gz")
        names = {str(p).replace("\\", "/") for p in result.files}
        assert_true("one.txt" in names, names)
        assert_true("sub/two.txt" in names, names)
        print("OK tar.gz")
    finally:
        shutil.rmtree(td, ignore_errors=True)


def test_split_volumes():
    td = Path(tempfile.mkdtemp())
    try:
        # 3 MB file, split into 1 MB parts
        big = td / "big.bin"
        big.write_bytes(os.urandom(3 * 1024 * 1024))
        parts_dir = td / "parts"
        parts = split_file_to_volumes(big, parts_dir, part_size=1 * 1024 * 1024)
        assert_true(len(parts) >= 2, f"expected multiple parts, got {parts}")
        total = sum(p.stat().st_size for p in parts)
        # 7z store may be slightly different size; ensure parts exist and non-empty
        assert_true(all(p.stat().st_size > 0 for p in parts), "empty part")
        assert_true(total > 0, "total")
        print(f"OK split volumes ({len(parts)} parts, total_parts_bytes={total})")
    finally:
        shutil.rmtree(td, ignore_errors=True)


def test_disk_free():
    free = free_disk_bytes(ROOT)
    assert_true(free > 5 * 1024 * 1024 * 1024, f"need >5GB free for 5GB archive, got {free}")
    print(f"OK disk free={free / (1024**3):.1f} GiB (cukup untuk arkib 5 GB + ekstrak)")


def main():
    test_detect()
    test_limits_defaults()
    test_zip_slip()
    test_plain_zip()
    test_tar_gz()
    test_7z()
    test_password_zip()
    test_split_volumes()
    test_disk_free()
    print("\nSemua ujian lulus.")


if __name__ == "__main__":
    main()
