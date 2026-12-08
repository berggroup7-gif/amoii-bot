"""MongoDB (motor) storage for Save Restricted. Optional: without DB_URI the features are disabled."""
from __future__ import annotations

import logging
from typing import Any, Optional

from . import config, crypto

logger = logging.getLogger("extract-bot")


class Database:
    def __init__(self, uri: str, name: str, client: Any = None):
        if client is None:
            import motor.motor_asyncio
            client = motor.motor_asyncio.AsyncIOMotorClient(uri)
        self._client = client
        self.db = client[name]
        self.col = self.db.users

    async def _get(self, uid: int) -> dict:
        return await self.col.find_one({"id": int(uid)}) or {}

    async def _set(self, uid: int, fields: dict) -> None:
        await self.col.update_one({"id": int(uid)}, {"$set": fields}, upsert=True)

    async def _unset(self, uid: int, field: str) -> None:
        await self.col.update_one({"id": int(uid)}, {"$unset": {field: ""}})

    # users
    async def ensure_user(self, uid: int, name: str = "") -> bool:
        """Create the user if missing. Returns True if newly added."""
        if await self.col.find_one({"id": int(uid)}):
            return False
        await self.col.insert_one({"id": int(uid), "name": name or "", "session": None})
        return True

    async def total_users_count(self) -> int:
        return await self.col.count_documents({})

    def all_users(self):
        return self.col.find({})

    async def delete_user(self, uid: int) -> None:
        await self.col.delete_many({"id": int(uid)})

    # session (always stored encrypted)
    async def set_session(self, uid: int, session: Optional[str]) -> None:
        await self._set(uid, {"session": crypto.encrypt(session) if session else None})

    async def get_session(self, uid: int) -> Optional[str]:
        raw = (await self._get(uid)).get("session")
        if not raw:
            return None
        plain = crypto.decrypt(raw)
        if plain and not crypto.is_encrypted(raw):
            await self.set_session(uid, plain)  # migrate legacy plaintext
        return plain

    # caption / thumbnail / dump chat
    async def set_caption(self, uid, caption):
        await self._set(uid, {"caption": caption})

    async def get_caption(self, uid):
        return (await self._get(uid)).get("caption")

    async def del_caption(self, uid):
        await self._unset(uid, "caption")

    async def set_thumbnail(self, uid, file_id):
        await self._set(uid, {"thumbnail": file_id})

    async def get_thumbnail(self, uid):
        return (await self._get(uid)).get("thumbnail")

    async def del_thumbnail(self, uid):
        await self._unset(uid, "thumbnail")

    async def set_dump_chat(self, uid, chat_id):
        await self._set(uid, {"dump_chat": int(chat_id) if chat_id is not None else None})

    async def get_dump_chat(self, uid):
        return (await self._get(uid)).get("dump_chat")

    # delete / replace words
    async def add_delete_words(self, uid, words):
        await self.col.update_one({"id": int(uid)}, {"$addToSet": {"delete_words": {"$each": list(words)}}}, upsert=True)

    async def remove_delete_words(self, uid, words):
        await self.col.update_one({"id": int(uid)}, {"$pull": {"delete_words": {"$in": list(words)}}})

    async def get_delete_words(self, uid):
        return list((await self._get(uid)).get("delete_words") or [])

    async def set_replace_word(self, uid, target, replacement):
        cur = dict((await self._get(uid)).get("replace_words") or {})
        cur[target] = replacement
        await self._set(uid, {"replace_words": cur})

    async def remove_replace_words(self, uid, targets):
        cur = dict((await self._get(uid)).get("replace_words") or {})
        for t in targets:
            cur.pop(t, None)
        await self._set(uid, {"replace_words": cur})

    async def get_replace_words(self, uid):
        return dict((await self._get(uid)).get("replace_words") or {})


_DB: Optional[Database] = None
_DB_FAILED = False


def get_db() -> Optional[Database]:
    """Lazily create the client. None if DB_URI is unset or invalid (features report unavailable)."""
    global _DB, _DB_FAILED
    if _DB is not None:
        return _DB
    if _DB_FAILED or not config.db_uri():
        return None
    try:
        _DB = Database(config.db_uri(), config.db_name())
    except Exception as exc:  # noqa: BLE001 - bad URI must not crash Amoii
        _DB_FAILED = True
        logger.error("Save Restricted: DB_URI tidak sah (%s); ciri dimatikan", type(exc).__name__)
        return None
    return _DB


def set_db(db: Optional[Database]) -> None:
    """Tests inject a fake database (or None)."""
    global _DB, _DB_FAILED
    _DB = db
    _DB_FAILED = False
