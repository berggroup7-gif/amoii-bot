"""Video -> Telegram round video note (square, H.264 + AAC mp4, <=60 s per note)."""
from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import List, Optional

from voice import probe_duration

VIDEO_EXT = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".3gp", ".mpeg", ".mpg",
             ".ts", ".wmv", ".flv"}
SIZE = int(os.environ.get("VIDEO_NOTE_SIZE", "384"))  # Telegram max 640
MAX_SECONDS = 60
MAX_PARTS = int(os.environ.get("VIDEO_NOTE_MAX_PARTS", "20"))
NOTE_MAX_BYTES = 49 * 1024 * 1024
SPLIT_WORDS = {"semua", "pecah", "split", "all", "penuh"}
SKIP_WORDS = {"asal", "biasa", "skip", "fail"}


def is_video(filename: Optional[str], mime: Optional[str]) -> bool:
    if (mime or "").lower().startswith("video/"):
        return True
    return Path(filename or "").suffix.lower() in VIDEO_EXT


def caption_mode(caption: Optional[str]) -> str:
    """'split' = whole video in 60 s notes, 'skip' = leave video alone, else 'trim' (first 60 s)."""
    words = set(re.findall(r"\w+", (caption or "").lower()))
    if words & SKIP_WORDS:
        return "skip"
    if words & SPLIT_WORDS:
        return "split"
    return "trim"


def plan_segments(duration: Optional[float], mode: str) -> List[tuple]:
    """[(start, length)] in seconds. Unknown duration -> one 60 s note from the start."""
    if not duration or duration <= 0:
        return [(0, MAX_SECONDS)]
    if mode != "split" or duration <= MAX_SECONDS:
        return [(0, min(duration, MAX_SECONDS))]
    n = min(math.ceil(duration / MAX_SECONDS), MAX_PARTS)
    return [(i * MAX_SECONDS, min(MAX_SECONDS, duration - i * MAX_SECONDS)) for i in range(n)]


def build_cmd(src: Path, dst: Path, start: float, length: float, size: int = SIZE) -> List[str]:
    vf = f"crop='min(iw,ih)':'min(iw,ih)',scale={size}:{size}:flags=lanczos,setsar=1,fps='min(30,source_fps)'"
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{min(length, MAX_SECONDS):.3f}",
        "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
        "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
        "-profile:v", "main", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "64k", "-ac", "1", "-ar", "44100",
        "-movflags", "+faststart", str(dst),
    ]


class VideoNoteError(Exception):
    pass


def convert(src: Path, out_dir: Path, mode: str = "trim", timeout: int = 1800) -> tuple:
    """Returns (parts, total_duration). Raises VideoNoteError."""
    if not shutil.which("ffmpeg"):
        raise VideoNoteError("ffmpeg tiada pada pelayan")
    out_dir.mkdir(parents=True, exist_ok=True)
    dur = probe_duration(src)
    parts = []
    for i, (start, length) in enumerate(plan_segments(dur, mode), 1):
        dst = out_dir / f"note_{i:03d}.mp4"
        r = subprocess.run(build_cmd(src, dst, start, length), capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0 or not dst.exists() or dst.stat().st_size == 0:
            if parts:
                break
            err = (r.stderr or "").strip().splitlines()
            raise VideoNoteError(err[-1][:200] if err else "video tidak dapat dibaca")
        if dst.stat().st_size > NOTE_MAX_BYTES:
            raise VideoNoteError("video bulat melebihi 49 MB")
        parts.append(dst)
    return parts, dur
