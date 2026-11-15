"""Decide how each downloaded/extracted file is sent: as Telegram media (photo, video,
animation, audio) or, only when it is not a media type, as a document. Pure helpers +
ffprobe/Pillow utilities; the sending itself lives in bot.py."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

PHOTO_EXT = {".jpg", ".jpeg", ".png", ".webp", ".jfif"}
ANIMATION_EXT = {".gif"}
VIDEO_EXT = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".3gp", ".mpeg", ".mpg", ".ts", ".wmv", ".flv"}
AUDIO_EXT = {".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".oga", ".opus", ".wma"}
PHOTO_MAX_BYTES = 10 * 1024 * 1024  # Telegram sendPhoto limit (also on the local Bot API server)
GROUP_MAX = 10  # sendMediaGroup: 2..10 items
VISUAL = ("photo", "video")


def kind_of(path: Path) -> Optional[str]:
    ext = Path(path).suffix.lower()
    if ext in PHOTO_EXT:
        return "photo"
    if ext in ANIMATION_EXT:
        return "animation"
    if ext in VIDEO_EXT:
        return "video"
    if ext in AUDIO_EXT:
        return "audio"
    return None


def image_size(path: Path) -> Optional[Tuple[int, int]]:
    try:
        from PIL import Image  # type: ignore
        with Image.open(path) as im:
            return im.size
    except Exception:  # noqa: BLE001
        return None


def photo_ok(path: Path) -> bool:
    """True when Telegram will accept the file as a photo without changes."""
    try:
        if Path(path).stat().st_size > PHOTO_MAX_BYTES:
            return False
    except OSError:
        return False
    wh = image_size(path)
    if wh is None:
        return True  # unknown (no Pillow): let Telegram decide, fallback handles errors
    w, h = wh
    if w <= 0 or h <= 0:
        return False
    return (w + h) <= 10000 and max(w, h) / min(w, h) <= 20


def compress_photo(path: Path, dest: Path) -> Optional[Path]:
    """Re-encode an image as a JPEG Telegram accepts as a photo (<=10MB, w+h<=10000).
    Returns None when that is not possible (e.g. extreme aspect ratio, no Pillow)."""
    try:
        from PIL import Image  # type: ignore
    except Exception:  # noqa: BLE001
        return None
    try:
        with Image.open(path) as im:
            im.load()
            w, h = im.size
            if w <= 0 or h <= 0 or max(w, h) / min(w, h) > 20:
                return None
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            scale = min(1.0, 4096 / max(w, h), 9800 / (w + h))
            if scale < 1.0:
                im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))))
            for q in (88, 80, 70, 60, 50):
                im.save(dest, "JPEG", quality=q, optimize=True)
                if dest.stat().st_size <= PHOTO_MAX_BYTES:
                    return dest
    except Exception:  # noqa: BLE001
        return None
    return None


def probe_video(path: Path) -> dict:
    """width/height/duration for sendVideo (better player layout). {} if unknown."""
    if not shutil.which("ffprobe"):
        return {}
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=width,height:format=duration", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=30,
        ).stdout
        j = json.loads(out or "{}")
        st = (j.get("streams") or [{}])[0]
        res = {}
        if st.get("width") and st.get("height"):
            res["width"], res["height"] = int(st["width"]), int(st["height"])
        dur = (j.get("format") or {}).get("duration")
        if dur:
            res["duration"] = int(float(dur))
        return res
    except Exception:  # noqa: BLE001
        return {}


def plan(items: Iterable[Tuple[Path, str]], upload_limit: int) -> List[Tuple[str, list]]:
    """Group files for sending, keeping their order.
    Returns entries: ("split", [(path, caption)]) for files over the upload limit,
    ("group", [(path, caption, kind), ...]) for 2..10 consecutive photos/videos (album) or audios,
    ("single", [(path, caption, kind)]) otherwise (kind None = document)."""
    out: List[Tuple[str, list]] = []
    run: list = []
    run_cls: Optional[str] = None

    def flush():
        nonlocal run, run_cls
        if len(run) == 1:
            out.append(("single", run))
        elif run:
            out.append(("group", run))
        run, run_cls = [], None

    for path, caption in items:
        try:
            size = Path(path).stat().st_size
        except OSError:
            size = 0
        if size > upload_limit:
            flush()
            out.append(("split", [(path, caption)]))
            continue
        k = kind_of(path)
        cls = None
        if k == "photo" and photo_ok(path):
            cls = "visual"
        elif k == "video":
            cls = "visual"
        elif k == "audio":
            cls = "audio"
        if cls is None:
            flush()
            out.append(("single", [(path, caption, k)]))
            continue
        if run_cls != cls or len(run) >= GROUP_MAX:
            flush()
        run.append((path, caption, k))
        run_cls = cls
    flush()
    return out
