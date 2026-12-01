"""Encrypted drafts. Claim BEFORE sending: failures are deliberately not retried."""

from __future__ import annotations

import json
import re
import secrets
import time
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .paths import advisory_lock, secure_delete, secure_read, secure_write


class OutboxError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class Outbox:
    def __init__(self, root: Path, key: bytes):
        self.root = root
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.cipher = Fernet(key)

    def _path(self, draft_id):
        if not re.fullmatch(r"[a-f0-9]{32}", draft_id):
            raise OutboxError("invalid_draft_id")
        return self.root / (draft_id + ".draft")

    def prepare(self, binding, chat_id, title, text, reply_to_id, *, now=None):
        now = time.time() if now is None else now
        if not text.strip() or len(text) > 4096:
            raise OutboxError("invalid_message_length")
        draft_id = secrets.token_hex(16)
        data = {
            "binding": binding,
            "chat_id": chat_id,
            "title": title,
            "text": text,
            "reply_to_id": reply_to_id,
            "expires_at": now + 1800,
        }
        with advisory_lock(self.root / ".lock"):
            # Bounded storage; old unapproved drafts are removed without retaining content.
            drafts = sorted(self.root.glob("*.draft"), key=lambda p: p.name)
            if len(drafts) >= 100:
                raise OutboxError("outbox_full_clear_expired_drafts")
            secure_write(self._path(draft_id), self.cipher.encrypt(json.dumps(data).encode()))
        return {
            "draft_id": draft_id,
            "expires_at": now + 1800,
            "approval_required": "local_terminal",
            "sent": False,
        }

    def peek(self, draft_id, *, now=None):
        now = time.time() if now is None else now
        try:
            data = json.loads(self.cipher.decrypt(secure_read(self._path(draft_id))))
        except FileNotFoundError:
            raise OutboxError("draft_unavailable") from None
        except (InvalidToken, ValueError, KeyError, TypeError):
            raise OutboxError("draft_corrupt") from None
        if data["expires_at"] < now:
            raise OutboxError("draft_expired")
        return data

    def claim(self, draft_id, binding, *, now=None):
        with advisory_lock(self.root / ".lock"):
            data = self.peek(draft_id, now=now)
            if data["binding"] != binding:
                raise OutboxError("account_mismatch")
            secure_delete(self._path(draft_id))
            return data

    def discard(self, draft_id):
        with advisory_lock(self.root / ".lock"):
            secure_delete(self._path(draft_id))

    def clear(self):
        with advisory_lock(self.root / ".lock"):
            for path in self.root.glob("*.draft"):
                secure_delete(path)
