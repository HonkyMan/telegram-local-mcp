"""Narrow Telegram operations. No generic RPC, persistent entity DB or update stream."""

from __future__ import annotations

import hashlib
import re
from contextlib import asynccontextmanager

from telethon import TelegramClient, utils
from telethon.sessions import StringSession

from . import __version__
from .attachments import describe
from .auth import _quiet_telethon
from .vault import Credentials


class TelegramError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def clean_text(value: str, limit: int = 4000) -> str:
    value = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", value)
    value = "".join(c for c in value if c in "\n\t" or (ord(c) >= 32 and ord(c) != 127))
    # Login notifications can be forwarded/copied from other service accounts too.
    if re.search(
        r"(?i)(login\s*code|verification\s*code|код\s*(?:входа|подтверждения)|"
        r"(?:код\s*для\s*входа))",
        value,
    ):
        return "[Authentication notification withheld]"
    return value[:limit]


def safe_content(value: str, secrets: tuple[str, ...], limit: int) -> str:
    # Redact before clipping/normalizing; otherwise a clipped credential prefix leaks.
    for secret in secrets:
        if secret:
            value = value.replace(secret, "[redacted]")
    return clean_text(value, limit)


def serialize_message(
    message, chat_id: int, secrets: tuple[str, ...] = (), *, session: str = "", entity=None
) -> dict:
    forward = getattr(message, "fwd_from", None)
    forward_id = getattr(getattr(forward, "from_id", None), "user_id", None)
    blocked = (
        chat_id == 777000 or getattr(message, "sender_id", None) == 777000 or forward_id == 777000
    )
    original = getattr(message, "message", "") or ""
    text = (
        "[Telegram authentication service content withheld]"
        if blocked
        else safe_content(original, secrets, 4000)
    )
    reply = getattr(message, "reply_to", None)
    date = getattr(message, "date", None)
    attachment = describe(message, chat_id, session, entity)
    if attachment and attachment.get("name"):
        attachment["name"] = safe_content(attachment["name"], secrets, 240)
    return {
        "chat_id": str(chat_id),
        "message_id": message.id,
        "sender_id": str(message.sender_id) if message.sender_id else None,
        "date": date.isoformat() if date else None,
        "text": text,
        "reply_to_id": getattr(reply, "reply_to_msg_id", None),
        "has_media": bool(getattr(message, "media", None)),
        "attachment": attachment,
        "outgoing": bool(getattr(message, "out", False)),
        "truncated": not blocked and len(original) > 4000,
    }


def account_binding(credentials) -> str:
    return hashlib.sha256(credentials.session.encode()).hexdigest()


class TelegramAdapter:
    def __init__(self, credentials: Credentials):
        self._credentials = credentials
        self._secrets: tuple[str, ...] = ()
        self._logger = _quiet_telethon()

    @asynccontextmanager
    async def connection(self, expected_binding=None):
        credentials = self._credentials
        if credentials is None:
            raise TelegramError("not_initialized")
        if expected_binding is not None and account_binding(credentials) != expected_binding:
            raise TelegramError("account_mismatch")
        self._secrets = (credentials.api_hash, credentials.session, str(credentials.api_id))
        client = TelegramClient(
            StringSession(credentials.session),
            credentials.api_id,
            credentials.api_hash,
            receive_updates=False,
            catch_up=False,
            request_retries=0,
            connection_retries=0,
            auto_reconnect=False,
            flood_sleep_threshold=0,
            timeout=15,
            device_model="Telegram Local MCP",
            app_version=__version__,
            base_logger=self._logger,
        )
        try:
            await client.connect()
            if not await client.is_user_authorized():
                raise TelegramError("session_revoked")
            yield client
        finally:
            try:
                await client.disconnect()
            finally:
                self._secrets = ()

    async def _dialogs(self, client, limit=1000):
        return [dialog async for dialog in client.iter_dialogs(limit=limit)]

    async def _peer(self, client, chat_id: str):
        if chat_id == "777000":
            raise TelegramError("authentication_chat_blocked")
        for dialog in await self._dialogs(client):
            if str(dialog.id) == chat_id:
                return dialog
        raise TelegramError("chat_not_in_first_1000_dialogs")

    def _chat(self, dialog):
        return {
            "chat_id": str(dialog.id),
            "title": safe_content(dialog.name or "", self._secrets, 256),
            "unread_count": dialog.unread_count,
            "kind": "user" if dialog.is_user else "group" if dialog.is_group else "channel",
        }

    async def list_chats(self, limit: int, offset: int) -> dict:
        limit = min(limit, 1000 - offset)
        async with self.connection() as client:
            dialogs = await self._dialogs(client, offset + limit + 1)
            return {
                "chats": [
                    self._chat(d) for d in dialogs[offset : offset + limit] if d.id != 777000
                ],
                "has_more": len(dialogs) > offset + limit,
                "next_offset": offset + limit
                if len(dialogs) > offset + limit and offset + limit < 1000
                else None,
                "scan_limit_reached": len(dialogs) > offset + limit and offset + limit >= 1000,
            }

    async def find_chats(self, query: str, limit: int) -> dict:
        async with self.connection() as client:
            dialogs = await self._dialogs(client)
            matches = [
                self._chat(d)
                for d in dialogs
                if d.id != 777000 and query.casefold() in (d.name or "").casefold()
            ]
            return {
                "chats": matches[:limit],
                "has_more_matches": len(matches) > limit,
                "scanned_chats": len(dialogs),
                "scan_limit": 1000,
                "coverage": "first_1000_dialogs",
            }

    async def history(self, chat_id: str, limit: int, before_id: int) -> dict:
        async with self.connection() as client:
            dialog = await self._peer(client, chat_id)
            messages = [
                m
                async for m in client.iter_messages(
                    dialog.input_entity, limit=limit + 1, offset_id=before_id
                )
            ]
            return self._page(messages, int(chat_id), limit, dialog)

    def _serialize(self, message, chat_id, dialog=None):
        # Channel comments can belong to a linked discussion group.
        actual = getattr(message, "chat_id", None) or chat_id
        return serialize_message(
            message,
            actual,
            self._secrets,
            session=getattr(self._credentials, "session", ""),
            entity=getattr(dialog, "entity", None),
        )

    def _page(self, messages, chat_id, limit, dialog=None):
        selected = messages[:limit]
        return {
            "messages": [self._serialize(m, chat_id, dialog) for m in selected],
            "has_more": len(messages) > limit,
            "next_before_id": selected[-1].id if len(messages) > limit else None,
            "order": "newest_first",
        }

    async def search(self, query: str, chat_id: str | None, limit: int, before_id: int) -> dict:
        async with self.connection() as client:
            dialog = (await self._peer(client, chat_id)) if chat_id else None
            peer = dialog.input_entity if dialog else None
            messages = [
                m
                async for m in client.iter_messages(
                    peer, search=query, limit=limit + 1, offset_id=before_id
                )
            ]
            selected = messages[:limit]
            return {
                "messages": [
                    self._serialize(
                        m, int(chat_id) if chat_id else utils.get_peer_id(m.peer_id), dialog
                    )
                    for m in selected
                ],
                "has_more": len(messages) > limit,
                "next_before_id": selected[-1].id if chat_id and len(messages) > limit else None,
                "pagination": "before_id" if chat_id else "global_search_first_page_only",
            }

    async def unread(self, chat_limit: int, per_chat: int, offset: int = 0) -> dict:
        chat_limit = min(chat_limit, 1000 - offset)
        async with self.connection() as client:
            dialogs = await self._dialogs(client, offset + chat_limit + 1)
            chats = []
            for d in dialogs[offset : offset + chat_limit]:
                if d.id == 777000 or not d.unread_count:
                    continue
                boundary = getattr(d.dialog, "read_inbox_max_id", 0)
                messages = [
                    m
                    async for m in client.iter_messages(
                        d.input_entity, limit=per_chat + 1, min_id=boundary
                    )
                ]
                chats.append(
                    {
                        **self._chat(d),
                        "read_inbox_max_id": boundary,
                        **self._unread_page(messages, d.id, per_chat, d),
                    }
                )
            return {
                "chats": chats,
                "scanned_chats": min(max(len(dialogs) - offset, 0), chat_limit),
                "has_more_chats": len(dialogs) > offset + chat_limit,
                "next_offset": offset + chat_limit
                if len(dialogs) > offset + chat_limit and offset + chat_limit < 1000
                else None,
                "scan_limit_reached": len(dialogs) > offset + chat_limit
                and offset + chat_limit >= 1000,
                "offset": offset,
                "marked_read": False,
                "snapshot": True,
                "coverage": "dialog_page_including_read_dialogs",
            }

    def _unread_page(self, messages, chat_id, limit, dialog=None):
        scanned = messages[:limit]
        has_more = len(messages) > limit
        return {
            "messages": [self._serialize(m, chat_id, dialog) for m in scanned if not m.out],
            "scanned_messages": len(scanned),
            "has_more": has_more,
            "next_before_id": scanned[-1].id if has_more else None,
        }

    async def unread_chat(self, chat_id: str, limit: int, before_id: int = 0) -> dict:
        async with self.connection() as client:
            dialog = await self._peer(client, chat_id)
            boundary = getattr(dialog.dialog, "read_inbox_max_id", 0)
            messages = (
                [
                    m
                    async for m in client.iter_messages(
                        dialog.input_entity, limit=limit + 1, min_id=boundary, offset_id=before_id
                    )
                ]
                if dialog.unread_count
                else []
            )
            return {
                **self._chat(dialog),
                **self._unread_page(messages, int(chat_id), limit, dialog),
                "read_inbox_max_id": boundary,
                "marked_read": False,
                "snapshot": True,
            }

    async def replies(self, chat_id: str, message_id: int, limit: int) -> dict:
        async with self.connection() as client:
            dialog = await self._peer(client, chat_id)
            messages = [
                m
                async for m in client.iter_messages(
                    dialog.input_entity, reply_to=message_id, limit=limit + 1
                )
            ]
            return self._page(messages, int(chat_id), limit, dialog)

    async def chat_info(self, chat_id: str) -> dict:
        async with self.connection() as client:
            return self._chat(await self._peer(client, chat_id))

    async def send_approved(self, draft: dict) -> int:
        async with self.connection(expected_binding=draft["binding"]) as client:
            dialog = await self._peer(client, draft["chat_id"])
            message = await client.send_message(
                dialog.input_entity,
                draft["text"],
                reply_to=draft["reply_to_id"],
                parse_mode=None,
                link_preview=False,
            )
            return message.id
