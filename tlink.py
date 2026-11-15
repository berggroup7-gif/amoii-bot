"""Public Telegram post links (t.me/<username>/<id>) via the public web preview.

Only public, unrestricted posts are supported: no private (t.me/c/...) links,
no invite links, no user sessions, and protected content is refused.
"""
from __future__ import annotations

import html as _html
import re
from dataclasses import dataclass, field
from typing import Optional

RESERVED = {"c", "joinchat", "addstickers", "addemoji", "share", "proxy", "socks",
            "s", "iv", "login", "setlanguage", "addtheme", "boost", "invoice", "m", "addlist"}

_LINK_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/"
    r"(?P<path>[^\s?#]+)(?:\?(?P<query>[^\s#]*))?",
    re.IGNORECASE,
)
_USER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")


class LinkError(Exception):
    """code: private | invite | invalid"""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class PostLink:
    username: str
    msg_id: int
    single: bool = False


def find_link(text: str) -> Optional[str]:
    m = _LINK_RE.search(text or "")
    return m.group(0) if m else None


def parse_link(text: str) -> PostLink:
    m = _LINK_RE.search(text or "")
    if not m:
        raise LinkError("invalid")
    path = m.group("path").strip("/")
    query = (m.group("query") or "").lower()
    parts = path.split("/")
    head = parts[0]
    if head.startswith("+") or head.lower() == "joinchat":
        raise LinkError("invite")
    if head.lower() == "c":
        raise LinkError("private")
    if head.lower() == "s" and len(parts) >= 3:
        parts = parts[1:]
        head = parts[0]
    if head.lower() in RESERVED or not _USER_RE.match(head):
        raise LinkError("invalid")
    # t.me/<user>/<id> or t.me/<user>/<topic>/<id>
    nums = parts[1:]
    if not nums or not all(p.isdigit() for p in nums) or len(nums) > 2:
        raise LinkError("invalid")
    msg_id = int(nums[-1])
    if msg_id <= 0:
        raise LinkError("invalid")
    single = "single" in [q.split("=")[0] for q in query.split("&") if q]
    return PostLink(username=head, msg_id=msg_id, single=single)


@dataclass
class PostContent:
    text: str = ""
    photos: list[str] = field(default_factory=list)
    videos: list[str] = field(default_factory=list)
    unsupported_media: int = 0  # documents/audio/too-big media not in preview
    error: Optional[str] = None  # not_found | protected


def _clean_text(fragment: str) -> str:
    s = re.sub(r"<br\s*/?>", "\n", fragment)
    s = re.sub(r"<[^>]+>", "", s)
    return _html.unescape(s).strip()


def parse_embed(page: str) -> PostContent:
    pc = PostContent()
    if "tgme_widget_message_error" in page or "Post not found" in page:
        pc.error = "not_found"
        return pc
    low = page.lower()
    if "noforwards" in low or "protected content" in low or "can't be displayed" in low:
        pc.error = "protected"
        return pc
    m = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', page, re.S)
    if m:
        pc.text = _clean_text(m.group(1))
    for m in re.finditer(r'<a class="tgme_widget_message_photo_wrap[^"]*"[^>]*?'
                         r"background-image:url\('([^']+)'\)", page, re.S):
        u = m.group(1)
        pc.photos.append("https:" + u if u.startswith("//") else u)
    for m in re.finditer(r'<video[^>]*\bsrc="([^"]+)"', page):
        u = _html.unescape(m.group(1))
        u = "https:" + u if u.startswith("//") else u
        if u not in pc.videos:
            pc.videos.append(u)
    pc.unsupported_media = len(re.findall(
        r'class="tgme_widget_message_(?:document_wrap|voice_player|roundvideo_player)|Media is too big',
        page))
    return pc


def embed_url(link: PostLink) -> str:
    q = "embed=1&mode=tme" + ("&single=1" if link.single else "")
    return f"https://t.me/{link.username}/{link.msg_id}?{q}"


MSG = {
    "private": "🔒 Link peribadi (t.me/c/…) tidak disokong. Hanya post dari channel/grup public tanpa sekatan.",
    "invite": "🔒 Link jemputan tidak disokong. Hantar link post public seperti https://t.me/namachannel/123",
    "invalid": "⚠️ Link tidak sah. Contoh: https://t.me/namachannel/123",
    "protected": "🔒 Post ini dilindungi (sekatan simpan kandungan). Hanya post public tanpa sekatan disokong.",
    "not_found": "⚠️ Post tidak dijumpai atau tidak tersedia secara public. Hanya post public tanpa sekatan disokong.",
    "unsupported": "ℹ️ Media post ini (dokumen/audio/fail besar) tidak tersedia dalam pratonton public.",
    "empty": "ℹ️ Post ini tiada teks/media yang boleh diambil dari pratonton public.",
}


# ---------------------------------------------------------------- batch
_RANGE_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/"
    r"(?P<user>[^\s/?#]+)/(?P<a>\d+)\s*-\s*(?P<b>\d+)",
    re.IGNORECASE,
)


@dataclass
class BatchRange:
    username: str
    start: int
    end: int

    @property
    def total(self) -> int:
        return self.end - self.start + 1


def parse_batch(text: str) -> Optional[BatchRange]:
    """Return a BatchRange for 't.me/name/1-1000', two links, or '/batch l1 l2'.

    Returns None if the text is not a batch request (single link / no link).
    Raises LinkError for private/invite/invalid or mismatched channels.
    """
    text = (text or "").strip()
    is_cmd = text.lower().startswith("/batch")
    if re.search(r"(?:t\.me|telegram\.me|telegram\.dog)/c/", text, re.I):
        raise LinkError("private")
    m = _RANGE_RE.search(text)
    if m:
        head = m.group("user")
        if head.startswith("+") or head.lower() == "joinchat":
            raise LinkError("invite")
        if head.lower() == "c":
            raise LinkError("private")
        p = parse_link(f"https://t.me/{head}/{m.group('a')}")
        a, b = int(m.group("a")), int(m.group("b"))
        if b <= 0:
            raise LinkError("invalid")
        return BatchRange(p.username, min(a, b), max(a, b))
    links = [x.group(0) for x in _LINK_RE.finditer(text)]
    if len(links) >= 2:
        p1, p2 = parse_link(links[0]), parse_link(links[1])
        if p1.username.lower() != p2.username.lower():
            raise LinkError("mismatch")
        return BatchRange(p1.username, min(p1.msg_id, p2.msg_id), max(p1.msg_id, p2.msg_id))
    if is_cmd:
        if links:
            raise LinkError("batch_usage")
        raise LinkError("batch_usage")
    return None


MSG.update({
    "mismatch": "⚠️ Kedua-dua link mesti dari channel yang sama.",
    "batch_usage": ("ℹ️ Cara guna batch:\n"
                    "• /batch https://t.me/namachannel/10 https://t.me/namachannel/50\n"
                    "• atau hantar: https://t.me/namachannel/10-50\n"
                    "• atau hantar 2 link (pertama & terakhir) dalam satu mesej"),
    "batch_busy": "⏳ Anda sudah ada batch yang sedang berjalan. Tekan Stop atau /cancel dahulu.",
})
