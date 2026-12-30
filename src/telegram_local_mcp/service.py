"""Model-facing policy boundary: narrow inputs, bounded data, no raw exceptions."""

from __future__ import annotations

import asyncio
import base64
import re
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

from telethon.errors import FloodWaitError

from .adapter import TelegramAdapter, TelegramError, account_binding, clean_text
from .attachments import AttachmentError, Delivery, deliver
from .cache import CacheError
from .learning import Learning
from .outbox import Outbox, OutboxError
from .paths import state_dir
from .preview import PreviewError
from .vault import VaultError


class Service:
    def __init__(self, vault, gateway, root: Path | None = None):
        self.vault, self.gateway = vault, gateway
        self.root = root
        self.lock = asyncio.Lock()

    def _root(self):
        return self.root if self.root is not None else state_dir()

    @staticmethod
    def _int(value, low, high, code):
        if type(value) is not int or not low <= value <= high:
            raise TelegramError(code)

    @staticmethod
    def _chat(value):
        if not isinstance(value, str) or not re.fullmatch(r"-?[1-9]\d{0,19}", value):
            raise TelegramError("invalid_chat_id")
        if value == "777000":
            raise TelegramError("authentication_chat_blocked")

    def _scrub(self, value, credentials):
        if isinstance(value, str):
            for secret in (credentials.api_hash, credentials.session):
                if secret:
                    value = value.replace(secret, "[redacted]")
            return clean_text(value, 5000)
        if isinstance(value, list):
            return [self._scrub(v, credentials) for v in value]
        if isinstance(value, dict):
            return {k: self._scrub(v, credentials) for k, v in value.items()}
        return value

    async def _run(self, operation, function):
        async with self.lock:
            try:
                credentials = self.vault.load()
                if credentials is None:
                    raise TelegramError("not_initialized")
                async with asyncio.timeout(85 if operation == "get_attachment" else 45):
                    # The connection and output scrubber must use the same leased snapshot.
                    gateway = (
                        self.gateway if self.gateway is not None else TelegramAdapter(credentials)
                    )
                    data = await function(credentials, gateway)
                output = data if isinstance(data, Delivery) else None
                result = {
                    "ok": True,
                    "data": self._scrub(output.data if output else data, credentials),
                    "untrusted_content": True,
                }
                if output and output.image:
                    # Only prepared JPEGs bypass text scrubbing. Never inline file blobs.
                    result["jpeg"] = base64.b64encode(output.image).decode("ascii")
            except FloodWaitError as exc:
                result = {
                    "ok": False,
                    "error": "telegram_rate_limited",
                    "retry_after_seconds": min(max(exc.seconds, 1), 86400),
                }
            except VaultError:
                result = {"ok": False, "error": "credential_store_unavailable"}
            except (TelegramError, OutboxError, AttachmentError, CacheError, PreviewError) as exc:
                result = {"ok": False, "error": exc.code}
            except TimeoutError:
                result = {"ok": False, "error": "operation_timeout"}
            except Exception:  # noqa: BLE001 -- Fixed error boundary, no raw request exceptions.
                result = {"ok": False, "error": "operation_failed"}
            self._record(operation, "ok" if result["ok"] else "error")
            return result

    def _record(self, operation, outcome):
        try:
            Learning(self._root()).record(operation, outcome)
        except Exception:  # noqa: BLE001, S110 -- Telemetry must not leak or alter tool results.
            pass  # Telemetry must not change an operation's result or expose paths/errors.

    async def status(
        self,
        *,
        registered: bool | None = None,
        verify: Callable[[], Awaitable[dict]] | None = None,
    ) -> dict:
        """Report local registration without loading a keyring, even on legacy installs."""
        from . import __version__

        status = {
            "version": __version__,
            "initialized": registered,
            "credential_store": "not_checked",
            "credential_check": "not_checked",
            "transport": "stdio",
            "login_via_mcp": False,
            "browser_setup_available": True,
            "send_policy": "local_terminal_approval",
            "network_checked": False,
            "setup": "Use telegram_open_setup only at the user's request.",
            "scheduler": "managed_by_codex_setup_skill",
        }
        if registered is None and verify is None:
            status["setup"] = "New or legacy installation. Verify credentials before setup."
        if verify is not None:
            verification = await verify()
            if verification.get("ok"):
                present = verification["present"]
                status.update(
                    initialized=present,
                    credential_store=verification["backend"],
                    credential_check="available" if present else "missing",
                )
            else:
                reason = {
                    "credential_store_timeout": "timeout",
                    "credential_store_busy": "busy",
                }.get(verification["error"], "unavailable")
                status.update(
                    initialized=None, credential_store="unavailable", credential_check=reason
                )
                status["setup"] = "Check OS access before retrying. Do not assume logout."
        if getattr(sys, "frozen", False):
            status["local_cli"] = sys.executable
        return status

    async def feedback(self, category):
        try:
            Learning(self._root()).feedback(category)
            return {"ok": True}
        except ValueError:
            return {"ok": False, "error": "invalid_feedback_category"}
        except Exception:  # noqa: BLE001 -- Return only a fixed safe error.
            return {"ok": False, "error": "local_state_unavailable"}

    async def preferences(self):
        try:
            return {"ok": True, "data": Learning(self._root()).summary()}
        except Exception:  # noqa: BLE001 -- Return only a fixed safe error.
            return {"ok": False, "error": "local_state_unavailable"}

    async def list_chats(self, limit=20, offset=0):
        async def run(_, gateway):
            self._int(limit, 1, 100, "invalid_limit")
            self._int(offset, 0, 999, "invalid_offset")
            return await gateway.list_chats(limit, offset)

        return await self._run("list_chats", run)

    async def find_chats(self, query, limit=20):
        async def run(_, gateway):
            self._int(limit, 1, 100, "invalid_limit")
            self._query(query)
            return await gateway.find_chats(query, limit)

        return await self._run("list_chats", run)

    @staticmethod
    def _query(query):
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 256:
            raise TelegramError("invalid_query")

    async def history(self, chat_id, limit=30, before_id=0):
        async def run(_, gateway):
            self._chat(chat_id)
            self._int(limit, 1, 100, "invalid_limit")
            self._int(before_id, 0, 2**31 - 1, "invalid_message_id")
            return await gateway.history(chat_id, limit, before_id)

        return await self._run("history", run)

    async def search(self, query, chat_id=None, limit=30, before_id=0):
        async def run(_, gateway):
            self._query(query)
            if chat_id is not None:
                self._chat(chat_id)
            self._int(limit, 1, 100, "invalid_limit")
            self._int(before_id, 0, 2**31 - 1, "invalid_message_id")
            if chat_id is None and before_id:
                raise TelegramError("global_search_pagination_unsupported_use_chat")
            return await gateway.search(query, chat_id, limit, before_id)

        return await self._run("search", run)

    async def unread(self, chat_limit=20, per_chat=10, offset=0):
        async def run(_, gateway):
            self._int(chat_limit, 1, 50, "invalid_limit")
            self._int(per_chat, 1, 30, "invalid_limit")
            self._int(offset, 0, 999, "invalid_offset")
            if chat_limit * per_chat > 200:
                raise TelegramError("unread_budget_exceeded_max_200")
            return await gateway.unread(chat_limit, per_chat, offset)

        return await self._run("unread", run)

    async def replies(self, chat_id, message_id, limit=30):
        async def run(_, gateway):
            self._chat(chat_id)
            self._int(message_id, 1, 2**31 - 1, "invalid_message_id")
            self._int(limit, 1, 100, "invalid_limit")
            return await gateway.replies(chat_id, message_id, limit)

        return await self._run("replies", run)

    async def unread_chat(self, chat_id, limit=30, before_id=0):
        async def run(_, gateway):
            self._chat(chat_id)
            self._int(limit, 1, 100, "invalid_limit")
            self._int(before_id, 0, 2**31 - 1, "invalid_message_id")
            return await gateway.unread_chat(chat_id, limit, before_id)

        return await self._run("unread", run)

    async def get_attachment(
        self,
        manager,
        chat_id,
        message_id,
        attachment_id,
        authorized,
        mode,
        page,
        offset,
        member,
        second,
        owner,
    ):
        try:
            self._chat(chat_id)
            self._int(message_id, 1, 2**31 - 1, "invalid_message_id")
            self._int(page, 1, 10000, "invalid_page")
            self._int(offset, 0, 256000, "invalid_offset")
            self._int(member, 0, 2000, "invalid_archive_member")
            self._int(second, 0, 86400, "invalid_second")
            if authorized is not True:
                raise TelegramError("attachment_permission_required")
            if not isinstance(attachment_id, str) or not re.fullmatch(
                r"[a-f0-9]{64}", attachment_id
            ):
                raise TelegramError("invalid_attachment_id")
            if (
                mode not in ("preview", "original", "transcript", "frame", "local_transcript")
                or mode != "preview"
                and (page != 1 or member)
                or mode in ("original", "frame")
                and offset
                or mode not in ("frame", "local_transcript")
                and second
            ):
                raise TelegramError("invalid_arguments")
        except TelegramError as exc:
            return {"ok": False, "error": exc.code}

        async def run(_, gateway):
            return await deliver(
                gateway,
                manager,
                self.vault.local_key,
                chat_id=chat_id,
                message_id=message_id,
                attachment_id=attachment_id,
                mode=mode,
                page=page,
                offset=offset,
                member=member,
                second=second,
                owner=owner,
            )

        return await self._run("get_attachment", run)

    async def prepare_reply(self, chat_id, text, reply_to_id=None):
        async def run(credentials, gateway):
            self._chat(chat_id)
            if not isinstance(text, str) or not 1 <= len(text.strip()) <= 4096:
                raise TelegramError("invalid_message_length")
            if reply_to_id is not None:
                self._int(reply_to_id, 1, 2**31 - 1, "invalid_message_id")
            if any(
                secret and secret in text for secret in (credentials.api_hash, credentials.session)
            ):
                raise TelegramError("secret_in_message_rejected")
            chat = await gateway.chat_info(chat_id)
            box = Outbox(self._root() / "outbox", self.vault.local_key())
            return box.prepare(
                account_binding(credentials), chat_id, chat["title"], text, reply_to_id
            )

        return await self._run("prepare_reply", run)
