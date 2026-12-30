"""Private profile selection and per-operation leases across local processes."""

from __future__ import annotations

import json
import re
import secrets
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path

from .paths import (
    PathError,
    advisory_lock,
    ensure_private_dir,
    secure_read,
    secure_write,
    state_dir,
)
from .vault import Credentials, Vault

_LEGACY_NAME = "default"
_LEGACY_ID = "legacy"
_MAX_PROFILES = 32
_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,31}")
_ID = re.compile(r"[0-9a-f]{32}")


class ProfileError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass
class _Registry:
    active: str | None
    profiles: dict[str, str]
    pending: tuple[str, str] | None = None


def _valid_name(name: object) -> bool:
    return isinstance(name, str) and _NAME.fullmatch(name) is not None


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError()
    return result


@dataclass(frozen=True)
class Profile:
    name: str | None
    root: Path
    vault: _LeasedVault
    # No registry is ambiguous: either a fresh install or a legacy session.
    registered: bool | None


class _LeasedVault:
    """Expose only the selected profile's keyring entries during a lease."""

    def __init__(self, profiles: Profiles, name, identifier, *, exclusive):
        self._profiles = profiles
        self._name = name
        self._identifier = identifier
        self._exclusive = exclusive
        self._closed = False
        self._vault: Vault | None = None

    def _get(self) -> Vault:
        if self._closed:
            raise ProfileError("profile_lease_closed")
        if self._vault is None:
            self._vault = self._profiles._native(self._identifier)
        return self._vault

    def _require_write(self) -> None:
        if self._closed:
            raise ProfileError("profile_lease_closed")
        if not self._exclusive:
            raise ProfileError("profile_write_lease_required")
        if self._name is None:
            raise ProfileError("no_active_profile")

    def close(self) -> None:
        self._closed = True
        self._vault = None

    def backend_name(self) -> str:
        return self._get().backend_name()

    def load(self) -> Credentials | None:
        if self._closed:
            raise ProfileError("profile_lease_closed")
        return self._get().load() if self._name is not None else None

    def save(self, credentials: Credentials) -> None:
        self._require_write()
        existing = self._profiles._application(self._profiles._read())
        if existing is not None and existing != (credentials.api_id, credentials.api_hash):
            raise ProfileError("application_credentials_mismatch")
        self._get().save(credentials)

    def delete(self) -> None:
        self._require_write()
        self._profiles._delete_active(self._name, self._get())

    def local_key(self) -> bytes:
        if self._name is None:
            raise ProfileError("no_active_profile")
        return self._get().local_key()


class Profiles:
    """Registry aliases are public locally. Secrets stay in the native keyring."""

    def __init__(self, root: Path | None = None, *, credential_access=nullcontext):
        self.root = ensure_private_dir(root) if root is not None else state_dir()
        self._credential_access = credential_access

    def _native(self, identifier: str | None = None) -> Vault:
        return Vault(
            None if identifier == _LEGACY_ID else identifier,
            root=self.root,
            access=self._credential_access,
        )

    @contextmanager
    def _lock(self, *, exclusive: bool = False) -> Iterator[None]:
        try:
            with advisory_lock(self.root / "profiles.lock", shared=not exclusive, blocking=False):
                yield
        except PathError as exc:
            if exc.code == "state_lock_busy":
                raise ProfileError("profile_busy") from None
            raise

    def _read(self) -> _Registry | None:
        try:
            raw = secure_read(self.root / "profiles.json", max_bytes=8192)
        except FileNotFoundError:
            return None
        try:
            value = json.loads(raw, object_pairs_hook=_unique_fields)
            if (
                type(value) is not dict
                or set(value) != {"version", "active", "profiles", "pending"}
                or type(value["version"]) is not int
                or value["version"] != 1
                or type(value["profiles"]) is not dict
                or len(value["profiles"]) > _MAX_PROFILES
            ):
                raise ValueError()
            members = value["profiles"]
            active = value["active"]
            pending = value["pending"]
            if active is not None and (not _valid_name(active) or active not in members):
                raise ValueError()
            entries = list(members.items())
            if pending is not None:
                if (
                    type(pending) is not list
                    or len(pending) != 2
                    or not _valid_name(pending[0])
                    or pending[0] in members
                    or len(entries) >= _MAX_PROFILES
                ):
                    raise ValueError()
                entries.append(tuple(pending))
            identifiers = set()
            for name, identifier in entries:
                if (
                    not _valid_name(name)
                    or not isinstance(identifier, str)
                    or not (
                        _ID.fullmatch(identifier)
                        or (name == _LEGACY_NAME and identifier == _LEGACY_ID and name in members)
                    )
                    or identifier in identifiers
                ):
                    raise ValueError()
                identifiers.add(identifier)
            return _Registry(active, members, tuple(pending) if pending is not None else None)
        except (ValueError, TypeError, RecursionError):
            raise ProfileError("profile_registry_invalid") from None

    def _write(self, state: _Registry) -> None:
        secure_write(
            self.root / "profiles.json",
            json.dumps(
                {
                    "version": 1,
                    "active": state.active,
                    "profiles": state.profiles,
                    "pending": state.pending,
                }
            ).encode("utf-8"),
        )

    def _discover_legacy(self) -> _Registry:
        if self._native().load() is not None:
            return _Registry(_LEGACY_NAME, {_LEGACY_NAME: _LEGACY_ID})
        return _Registry(None, {})

    def _application(self, state: _Registry | None) -> tuple[int, str] | None:
        vault = self._native()
        credentials = vault.load_application()
        if credentials is not None:
            return credentials
        if state is None or state.profiles.get(_LEGACY_NAME) == _LEGACY_ID:
            legacy = vault.load()
            if legacy is not None:
                return legacy.api_id, legacy.api_hash
        return None

    def application(self) -> tuple[int, str] | None:
        """Return the app pair for local enrollment only."""
        with self._lock():
            return self._application(self._read())

    def names(self) -> list[str]:
        with self._lock():
            state = self._read() or self._discover_legacy()
            return sorted(state.profiles)

    @contextmanager
    def lease(self, *, exclusive: bool = False) -> Iterator[Profile]:
        """Keep selection fixed until a single operation has fully completed."""
        with self._lock(exclusive=exclusive):
            state = self._read()
            if state is None:
                # The original plugin accesses this name and root directly. Avoid
                # touching the keyring before the caller handles availability.
                name, identifier, root = _LEGACY_NAME, _LEGACY_ID, self.root
            elif state.active is None:
                name, identifier = None, None
                root = ensure_private_dir(self.root / "unselected")
            else:
                name = state.active
                identifier = state.profiles[name]
                root = (
                    self.root
                    if identifier == _LEGACY_ID
                    else ensure_private_dir(self.root / "profiles" / identifier)
                )
            vault = _LeasedVault(self, name, identifier, exclusive=exclusive)
            try:
                yield Profile(name, root, vault, None if state is None else name is not None)
            finally:
                vault.close()

    def select(self, name: str) -> None:
        if not _valid_name(name):
            raise ProfileError("invalid_profile_name")
        with self._lock(exclusive=True):
            state = self._read() or self._discover_legacy()
            if name not in state.profiles or self._native(state.profiles[name]).load() is None:
                raise ProfileError("profile_not_found")
            if state.active != name:
                state.active = name
                self._write(state)

    def _cleanup_pending(self, state: _Registry) -> None:
        if state.pending is not None:
            self._native(state.pending[1]).delete()
            state.pending = None
            self._write(state)

    @staticmethod
    def _check_add(state: _Registry, name: str) -> None:
        if name in state.profiles:
            raise ProfileError("profile_already_exists")
        if len(state.profiles) >= _MAX_PROFILES:
            raise ProfileError("profile_limit_reached")

    def check_add(self, name: str) -> None:
        """Reject unavailable names before starting Telegram authentication."""
        if not _valid_name(name):
            raise ProfileError("invalid_profile_name")
        with self._lock():
            self._check_add(self._read() or self._discover_legacy(), name)

    def add(self, name: str, credentials: Credentials) -> bool:
        """Publish a profile and return whether it became active."""
        if not _valid_name(name):
            raise ProfileError("invalid_profile_name")
        with self._lock(exclusive=True):
            state = self._read() or self._discover_legacy()
            self._check_add(state, name)
            application = self._application(state)
            if application is not None and application != (
                credentials.api_id,
                credentials.api_hash,
            ):
                raise ProfileError("application_credentials_mismatch")
            self._cleanup_pending(state)

            identifier = secrets.token_hex(16)
            state.pending = (name, identifier)
            self._write(state)
            try:
                self._native(identifier).save(credentials)
                # Copy the legacy application pair to its permanent native
                # entry before it can be removed with the original session.
                self._native().save_application(credentials.api_id, credentials.api_hash)
                active = state.active if state.profiles else name
                self._write(_Registry(active, {**state.profiles, name: identifier}))
            except Exception:
                # Preserve a committed entry if replace succeeded and only the
                # final durability check failed. Interrupted pending entries
                # are otherwise invisible and recoverable on the next add.
                persisted = self._read()
                if persisted is not None and persisted.pending == (name, identifier):
                    self._cleanup_pending(persisted)
                raise
            return active == name

    def _delete_active(self, name: str, vault: Vault) -> None:
        from .cache import CacheManager

        state = self._read() or _Registry(_LEGACY_NAME, {_LEGACY_NAME: _LEGACY_ID})
        application = self._application(state)
        if application is not None:
            self._native().save_application(*application)
        identifier = state.profiles[name]
        profile = self.root if identifier == _LEGACY_ID else self.root / "profiles" / identifier
        CacheManager(self.root, profile).forget()
        vault.delete()
        del state.profiles[name]
        state.active = None
        self._write(state)
