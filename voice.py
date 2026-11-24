"""Audio -> Telegram voice note (OGG Opus mono 48 kHz). Pure helpers + ffmpeg wrappers;
sending lives in bot.py."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import List, Optional

AUDIO_EXT = {".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".oga", ".opus", ".wma",
             ".amr", ".aif", ".aiff", ".mka", ".weba", ".caf", ".m4b", ".3ga", ".ac3"}
BITRATE = os.environ.get("VOICE_BITRATE", "48k")
# Max length of ONE voice note; longer audio is split into parts (1 jam @48k ~ 21.6 MB).
SEGMENT_SECONDS = int(os.environ.get("VOICE_SEGMENT_SECONDS", "3600"))
# sendVoice limit on the cloud Bot API is 50 MB; keep each part well below it.
VOICE_MAX_BYTES = 49 * 1024 * 1024
MAX_PARTS = int(os.environ.get("VOICE_MAX_PARTS", "24"))


def is_audio(filename: Optional[str], mime: Optional[str]) -> bool:
    mime = (mime or "").lower()
    if mime.startswith("audio/"):
        return True
    return Path(filename or "").suffix.lower() in AUDIO_EXT


def ffmpeg_available() -> bool:
    return bool(shutil.which("ffmpeg"))


def build_cmd(src: Path, out_pattern: Path, *, segment_seconds: int = SEGMENT_SECONDS,
              bitrate: str = BITRATE) -> List[str]:
    """ffmpeg command: drop video/cover, mono 48 kHz libopus, split into N-second parts."""
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-i", str(src), "-vn", "-sn", "-dn", "-map", "0:a:0",
        "-ac", "1", "-ar", "48000", "-c:a", "libopus", "-b:a", bitrate,
        "-application", "voip", "-vbr", "on",
        "-f", "segment", "-segment_time", str(segment_seconds), "-reset_timestamps", "1",
        "-segment_format", "ogg", str(out_pattern),
    ]


def probe_duration(path: Path) -> Optional[int]:
    if not shutil.which("ffprobe"):
        return None
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=60,
        ).stdout
        dur = (json.loads(out or "{}").get("format") or {}).get("duration")
        return max(1, int(round(float(dur)))) if dur else None
    except Exception:  # noqa: BLE001
        return None


class VoiceError(Exception):
    pass


def convert(src: Path, out_dir: Path, *, segment_seconds: int = SEGMENT_SECONDS,
            timeout: int = 3600) -> List[Path]:
    """Convert src into one or more .ogg voice parts in out_dir (sorted). Raises VoiceError."""
    if not ffmpeg_available():
        raise VoiceError("ffmpeg tiada pada pelayan")
    out_dir.mkdir(parents=True, exist_ok=True)
    pattern = out_dir / "voice_%03d.ogg"
    r = subprocess.run(build_cmd(src, pattern, segment_seconds=segment_seconds),
                       capture_output=True, text=True, timeout=timeout)
    parts = sorted(p for p in out_dir.glob("voice_*.ogg") if p.stat().st_size > 0)
    if r.returncode != 0 or not parts:
        err = (r.stderr or "").strip().splitlines()
        raise VoiceError(err[-1][:200] if err else "fail audio tidak dapat dibaca")
    if len(parts) > MAX_PARTS:
        raise VoiceError(f"audio terlalu panjang ({len(parts)} bahagian, had {MAX_PARTS})")
    for p in parts:
        if p.stat().st_size > VOICE_MAX_BYTES:
            raise VoiceError("bahagian voice note melebihi 49 MB")
    return parts
