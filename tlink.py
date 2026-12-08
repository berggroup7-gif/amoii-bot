"""Telegram post links: public t.me/<username>/<id> and private t.me/c/<id>/<msg>.

Public posts are fetched via the public web preview. Private t.me/c/... links
are resolved to chat_id = int("-100" + internal_id) and copied via Bot API
only when the bot is a member/admin and has_protected_content is false.

Invite links are refused. Protected content is never bypassed.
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
    """code: invite | invalid | mismatch | batch_usage | ..."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class PostLink:
    username: str
    msg_id: int
    single: bool = False
    chat_id: Optional[int] = None  # set for t.me/c/<internal_id>/... links
    internal_id: Optional[str] = None

    @property
    def is_private(self) -> bool:
        return self.chat_id is not None


def find_link(text: str) -> Optional[str]:
    m = _LINK_RE.search(text or "")
    return m.group(0) if m else None


def private_chat_id(internal_id: str) -> int:
    """Map t.me/c/<internal_id> to the Bot API chat id (-100<internal_id>)."""
    if not internal_id or not internal_id.isdigit() or int(internal_id) <= 0:
        raise LinkError("invalid")
    return int("-100" + internal_id)


def _single_flag(query: str) -> bool:
    return "single" in [q.split("=")[0] for q in (query or "").split("&") if q]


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
        # t.me/c/<internal_id>/<msg_id>
        # t.me/c/<internal_id>/<topic_id>/<msg_id>
        if len(parts) < 3:
            raise LinkError("invalid")
        internal_id = parts[1]
        nums = parts[2:]
        if not nums or not all(p.isdigit() for p in nums) or len(nums) > 2:
            raise LinkError("invalid")
        msg_id = int(nums[-1])
        if msg_id <= 0:
            raise LinkError("invalid")
        chat_id = private_chat_id(internal_id)
        return PostLink(
            username="",
            msg_id=msg_id,
            single=_single_flag(query),
            chat_id=chat_id,
            internal_id=str(int(internal_id)),
        )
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
    return PostLink(username=head, msg_id=msg_id, single=_single_flag(query))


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
    "private_inaccessible": (
        "🔒 @AmoiibOT perlu dimasukkan sebagai ahli atau admin dalam "
        "group/channel peribadi itu dahulu. Pautan t.me/c/… hanya disokong "
        "jika Amoii ada di dalam chat tersebut dan kandungan tidak dilindungi."
    ),
    "invite": "🔒 Link jemputan tidak disokong. Hantar link post public seperti https://t.me/namachannel/123 atau pautan peribadi t.me/c/… (Amoii mesti jadi ahli/admin).",
    "invalid": "⚠️ Link tidak sah. Contoh: https://t.me/namachannel/123 atau https://t.me/c/1234567890/123",
    "protected": (
        "🔒 Kandungan dilindungi (Restrict Saving Content). Bot tidak boleh menyalinnya sendiri. "
        "Taip /userlogin (DM) untuk log masuk akaun Telegram anda, kemudian hantar semula pautan "
        "supaya diambil melalui akaun anda."
    ),
    "not_found": "⚠️ Post tidak dijumpai atau tidak tersedia. Untuk pautan public, pastikan post boleh dilihat tanpa log masuk. Untuk t.me/c/…, pastikan mesej masih wujud dan Amoii ada dalam chat itu.",
    "unsupported": "ℹ️ Media post ini (dokumen/audio/fail besar) tidak tersedia dalam pratonton public.",
    "empty": "ℹ️ Post ini tiada teks/media yang boleh diambil dari pratonton public.",
    "missing": "⚠️ Post tidak dijumpai atau sudah dipadam.",
}


# ---------------------------------------------------------------- batch
_RANGE_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/"
    r"(?P<user>[^\s/?#]+)/(?P<a>\d+)\s*-\s*(?P<b>\d+)",
    re.IGNORECASE,
)
_PRIVATE_RANGE_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/c/"
    r"(?P<internal>\d+)/(?P<a>\d+)\s*-\s*(?P<b>\d+)",
    re.IGNORECASE,
)


@dataclass
class BatchRange:
    username: str
    start: int
    end: int
    chat_id: Optional[int] = None
    internal_id: Optional[str] = None

    @property
    def total(self) -> int:
        return self.end - self.start + 1

    @property
    def is_private(self) -> bool:
        return self.chat_id is not None


def parse_batch(text: str) -> Optional[BatchRange]:
    """Return a BatchRange for a range, two links, or '/batch l1 l2'.

    Supports public t.me/<user>/<start>-<end> and private
    t.me/c/<internal_id>/<start>-<end> (also 2-link and /batch forms).

    Returns None if the text is not a batch request (single link / no link).
    Raises LinkError for invite/invalid or mismatched channels.
    """
    text = (text or "").strip()
    is_cmd = text.lower().startswith("/batch")
    m = _PRIVATE_RANGE_RE.search(text)
    if m:
        a, b = int(m.group("a")), int(m.group("b"))
        if a <= 0 or b <= 0:
            raise LinkError("invalid")
        internal_id = m.group("internal")
        chat_id = private_chat_id(internal_id)
        return BatchRange(
            username="",
            start=min(a, b),
            end=max(a, b),
            chat_id=chat_id,
            internal_id=str(int(internal_id)),
        )
    m = _RANGE_RE.search(text)
    if m:
        head = m.group("user")
        if head.startswith("+") or head.lower() == "joinchat":
            raise LinkError("invite")
        if head.lower() == "c":
            # Unreachable for well-formed t.me/c/<id>/<a>-<b> (handled above),
            # but keep a hard stop for any leftover /c/ range shape.
            raise LinkError("invalid")
        p = parse_link(f"https://t.me/{head}/{m.group('a')}")
        a, b = int(m.group("a")), int(m.group("b"))
        if a <= 0 or b <= 0:
            raise LinkError("invalid")
        return BatchRange(p.username, min(a, b), max(a, b))
    links = [x.group(0) for x in _LINK_RE.finditer(text)]
    if len(links) >= 2:
        p1, p2 = parse_link(links[0]), parse_link(links[1])
        if p1.is_private or p2.is_private:
            if not (p1.is_private and p2.is_private) or p1.chat_id != p2.chat_id:
                raise LinkError("mismatch")
            return BatchRange(
                username="",
                start=min(p1.msg_id, p2.msg_id),
                end=max(p1.msg_id, p2.msg_id),
                chat_id=p1.chat_id,
                internal_id=p1.internal_id,
            )
        if p1.username.lower() != p2.username.lower():
            raise LinkError("mismatch")
        return BatchRange(p1.username, min(p1.msg_id, p2.msg_id), max(p1.msg_id, p2.msg_id))
    if is_cmd:
        raise LinkError("batch_usage")
    return None


MSG.update({
    "mismatch": "⚠️ Kedua-dua link mesti dari channel/group yang sama.",
    "batch_usage": ("ℹ️ Cara guna batch:\n"
                    "• /batch https://t.me/namachannel/10 https://t.me/namachannel/50\n"
                    "• /batch https://t.me/c/1234567890/10 https://t.me/c/1234567890/50\n"
                    "• atau hantar: https://t.me/namachannel/10-50\n"
                    "• atau hantar: https://t.me/c/1234567890/10-50\n"
                    "• atau hantar 2 link (pertama & terakhir) dalam satu mesej\n"
                    "Pautan t.me/c/… memerlukan @AmoiibOT sebagai ahli/admin, dan kandungan tidak dilindungi."),
    "batch_busy": "⏳ Anda sudah ada batch yang sedang berjalan. Tekan Stop atau /cancel dahulu.",
    "batch_protected_stop": "🔒 Batch dihentikan: kandungan dilindungi (Restrict Saving Content). Taip /userlogin untuk ambil melalui akaun anda.",
})
