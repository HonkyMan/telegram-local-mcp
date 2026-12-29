"""Store Telegram auth material exclusively in an allowlisted native vault."""

from __future__ import annotations

import importlib
import json
import re
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

import keyring
from cryptography.fernet import Fernet
from keyring.errors import PasswordDeleteError

from .paths import advisory_lock, state_dir

_SERVICE = "telegram-local-mcp"
_CREDENTIALS = "credentials-v1"
_LOCAL_KEY = "local-encryption-key-v1"
_APPLICATION = "application-v1"


class VaultError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, repr=False)
class Credentials:
    api_id: int
    api_hash: str
    session: str

    def __repr__(self) -> str:
        return "Credentials(<redacted>)"


def _native_backend_types() -> tuple[type, ...]:
    allowed = []
    for module, name in (
        ("keyring.backends.macOS", "Keyring"),
        ("keyring.backends.Windows", "WinVaultKeyring"),
        ("keyring.backends.SecretService", "Keyring"),
    ):
        try:
            allowed.append(getattr(importlib.import_module(module), name))
        except (ImportError, AttributeError):
            continue
    return tuple(allowed)


def _validate_application(api_id: int, api_hash: str) -> None:
    if (
        type(api_id) is not int
        or not 0 < api_id < 2**31
        or not isinstance(api_hash, str)
        or re.fullmatch(r"[0-9a-fA-F]{32}", api_hash) is None
    ):
        raise VaultError("credential_record_invalid")


def _validate(value: Credentials) -> None:
    if (
        type(value) is not Credentials
        or not isinstance(value.session, str)
        or not 1 <= len(value.session) <= 4096
    ):
        raise VaultError("credential_record_invalid")
    _validate_application(value.api_id, value.api_hash)


class Vault:
    def __init__(
        self, profile_id: str | None = None, *, root: Path | None = None, access=nullcontext
    ):
        if profile_id is not None and (
            not isinstance(profile_id, str) or re.fullmatch(r"[a-f0-9]{32}", profile_id) is None
        ):
            raise VaultError("credential_record_invalid")
        suffix = "" if profile_id is None else "-" + profile_id
        self._credentials = _CREDENTIALS + suffix
        self._local_key = _LOCAL_KEY + suffix
        self._root = root
        self._access = access
        try:
            with self._access():
                backend = keyring.get_keyring()
                if type(backend) not in _native_backend_types():
                    raise VaultError("credential_backend_unavailable")
            self._windows = type(backend).__module__ == "keyring.backends.Windows"
            if self._windows:
                # The default enterprise persistence permits profile roaming.
                backend.persist = "local machine"
            self._backend = backend
        except VaultError:
            raise
        except Exception:  # noqa: BLE001 -- Native backends have platform-specific errors.
            raise VaultError("credential_backend_unavailable") from None

    def backend_name(self) -> str:
        return type(self._backend).__module__ + "." + type(self._backend).__name__

    def _get(self, name: str) -> str | None:
        try:
            with self._access():
                return self._backend.get_password(_SERVICE, name)
        except Exception:  # noqa: BLE001 -- Never expose platform/backend exception text.
            raise VaultError("credential_store_failed") from None

    def _set(self, name: str, value: str) -> None:
        if self._windows and len(value.encode("utf-16-le")) > 2560:
            raise VaultError("credential_record_too_large")
        try:
            with self._access():
                self._backend.set_password(_SERVICE, name, value)
        except Exception:  # noqa: BLE001 -- Never expose platform/backend exception text.
            raise VaultError("credential_store_failed") from None

    def _lock_path(self) -> Path:
        return (self._root if self._root is not None else state_dir()) / "vault.lock"

    def load_application(self) -> tuple[int, str] | None:
        value = self._get(_APPLICATION)
        if value is None:
            return None
        try:
            record = json.loads(value)
            if type(record) is not dict or set(record) != {"api_id", "api_hash"}:
                raise ValueError()
            api_id, api_hash = record["api_id"], record["api_hash"]
            _validate_application(api_id, api_hash)
            return api_id, api_hash
        except (TypeError, ValueError, VaultError):
            raise VaultError("credential_record_invalid") from None

    def save_application(self, api_id: int, api_hash: str) -> None:
        _validate_application(api_id, api_hash)
        with advisory_lock(self._lock_path()):
            existing = self.load_application()
            if existing is None:
                self._set(_APPLICATION, json.dumps({"api_id": api_id, "api_hash": api_hash}))
            elif existing != (api_id, api_hash):
                raise VaultError("application_credentials_mismatch")

    def load(self) -> Credentials | None:
        value = self._get(self._credentials)
        if value is None:
            return None
        try:
            record = json.loads(value)
            if type(record) is not dict or set(record) != {"api_id", "api_hash", "session"}:
                raise ValueError()
            result = Credentials(**record)
            _validate(result)
            return result
        except (TypeError, ValueError, VaultError):
            raise VaultError("credential_record_invalid") from None

    def save(self, credentials: Credentials) -> None:
        _validate(credentials)
        with advisory_lock(self._lock_path()):
            self._set(
                self._credentials,
                json.dumps(
                    {
                        "api_id": credentials.api_id,
                        "api_hash": credentials.api_hash,
                        "session": credentials.session,
                    },
                    separators=(",", ":"),
                ),
            )

    def delete(self) -> None:
        with advisory_lock(self._lock_path()):
            for name in (self._credentials, self._local_key):
                try:
                    with self._access():
                        self._backend.delete_password(_SERVICE, name)
                except PasswordDeleteError:
                    # Some backends use the same error for a missing entry and
                    # deletion failure. Verify absence before accepting it.
                    if self._get(name) is not None:
                        raise VaultError("credential_store_failed") from None
                except Exception:  # noqa: BLE001 -- Sanitize native credential backend errors.
                    raise VaultError("credential_store_failed") from None

    def local_key(self) -> bytes:
        with advisory_lock(self._lock_path()):
            value = self._get(self._local_key)
            if value is None:
                result = Fernet.generate_key()
                self._set(self._local_key, result.decode("ascii"))
                return result
            try:
                result = value.encode("ascii")
                Fernet(result)
                return result
            except (TypeError, ValueError, UnicodeError):
                raise VaultError("credential_record_invalid") from None
