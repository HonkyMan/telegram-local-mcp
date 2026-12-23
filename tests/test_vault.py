import os
import stat

import pytest
from cryptography.fernet import Fernet

from telegram_local_mcp import paths
from telegram_local_mcp import vault as vault_module
from telegram_local_mcp.vault import Credentials, Vault, VaultError


class MemoryBackend:
    def __init__(self):
        self.values = {}

    def get_password(self, service, username):
        return self.values.get((service, username))

    def set_password(self, service, username, value):
        self.values[service, username] = value

    def delete_password(self, service, username):
        from keyring.errors import PasswordDeleteError

        try:
            del self.values[service, username]
        except KeyError:
            raise PasswordDeleteError("missing") from None


@pytest.fixture
def backend(monkeypatch, tmp_path):
    instance = MemoryBackend()
    monkeypatch.setenv("TG_LOCAL_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(vault_module, "_native_backend_types", lambda: (MemoryBackend,))
    monkeypatch.setattr(vault_module.keyring, "get_keyring", lambda: instance)
    return instance


def test_vault_roundtrip_and_delete_use_only_credential_backend(backend, tmp_path):
    vault = Vault()
    assert vault.load() is None
    credentials = Credentials(12345, "a" * 32, "session-secret")
    vault.save(credentials)
    assert vault.load() == credentials
    assert "session-secret" not in repr(credentials)
    assert "a" * 32 not in repr(credentials)
    assert all("session-secret" not in p.read_text() for p in tmp_path.rglob("*") if p.is_file())
    vault.delete()
    assert vault.load() is None


def test_vault_rejects_unapproved_subclass_even_if_allowlisted_parent(backend, monkeypatch):
    class Impostor(MemoryBackend):
        pass

    monkeypatch.setattr(vault_module.keyring, "get_keyring", Impostor)
    with pytest.raises(VaultError) as caught:
        Vault()
    assert caught.value.code == "credential_backend_unavailable"


def test_vault_rejects_default_non_native_backend(monkeypatch):
    from keyring.backends.fail import Keyring

    monkeypatch.setattr(vault_module.keyring, "get_keyring", Keyring)
    with pytest.raises(VaultError, match="credential_backend_unavailable"):
        Vault()


def test_vault_local_key_persists_and_is_removed_on_logout(backend):
    first = Vault().local_key()
    assert isinstance(first, bytes)
    assert Fernet(first).decrypt(Fernet(first).encrypt(b"draft")) == b"draft"
    assert Vault().local_key() == first
    Vault().delete()
    assert Vault().local_key() != first


def test_vault_corrupt_record_and_backend_errors_are_sanitized(backend, monkeypatch):
    vault = Vault()
    vault.save(Credentials(12345, "a" * 32, "private-session"))
    key = next(key for key, value in backend.values.items() if "private-session" in value)
    backend.values[key] = "{private-session"
    with pytest.raises(VaultError) as caught:
        vault.load()
    assert caught.value.code == "credential_record_invalid"
    assert "private-session" not in str(caught.value)
    assert caught.value.__cause__ is None

    def broken(*args):
        raise RuntimeError("private-session")

    monkeypatch.setattr(backend, "get_password", broken)
    with pytest.raises(VaultError) as caught:
        vault.load()
    assert caught.value.code == "credential_store_failed"
    assert "private-session" not in str(caught.value)


@pytest.mark.parametrize(
    "record",
    [
        {"api_id": True, "api_hash": "a" * 32, "session": "session"},
        {"api_id": 0, "api_hash": "a" * 32, "session": "session"},
        {"api_id": 1, "api_hash": "bad", "session": "session"},
        {"api_id": 1, "api_hash": "a" * 32, "session": ""},
    ],
)
def test_vault_rejects_malformed_credentials(backend, record):
    with pytest.raises(VaultError):
        Vault().save(Credentials(**record))
    assert not backend.values


def test_state_files_are_private_and_atomic(monkeypatch, tmp_path):
    monkeypatch.setenv("TG_LOCAL_STATE_DIR", str(tmp_path / "state"))
    root = paths.state_dir()
    if os.name != "nt":
        assert stat.S_IMODE(root.stat().st_mode) == 0o700
    target = root / "record"
    paths.secure_write(target, b"first")
    paths.secure_write(target, b"second")
    assert paths.secure_read(target) == b"second"
    if os.name != "nt":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
    paths.secure_delete(target)
    assert not target.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode checks, see test_windows for ACLs")
def test_state_rejects_symlink_component_and_loose_permissions(monkeypatch, tmp_path):
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    monkeypatch.setenv("TG_LOCAL_STATE_DIR", str(link / "state"))
    with pytest.raises(paths.PathError):
        paths.state_dir()
    real.chmod(0o755)
    monkeypatch.setenv("TG_LOCAL_STATE_DIR", str(real))
    with pytest.raises(paths.PathError):
        paths.state_dir()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode checks, see test_windows for ACLs")
def test_state_rejects_file_symlinks_loose_files_and_hardlinks(monkeypatch, tmp_path):
    monkeypatch.setenv("TG_LOCAL_STATE_DIR", str(tmp_path / "state"))
    root = paths.state_dir()
    original = root / "original"
    paths.secure_write(original, b"private")
    link = root / "link"
    link.symlink_to(original)
    for operation in (
        lambda: paths.secure_read(link),
        lambda: paths.secure_write(link, b"bad"),
        lambda: paths.secure_delete(link),
    ):
        with pytest.raises(paths.PathError):
            operation()
    original.chmod(0o644)
    with pytest.raises(paths.PathError):
        paths.secure_read(original)
    original.chmod(0o600)
    os.link(original, root / "hardlink")
    with pytest.raises(paths.PathError):
        paths.secure_read(original)


def test_state_read_has_size_limit(monkeypatch, tmp_path):
    monkeypatch.setenv("TG_LOCAL_STATE_DIR", str(tmp_path / "state"))
    target = paths.state_dir() / "large"
    paths.secure_write(target, b"abcdef")
    with pytest.raises(paths.PathError):
        paths.secure_read(target, max_bytes=5)


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode checks, see test_windows for ACLs")
def test_ensure_private_directory_creates_nested_private_components(tmp_path):
    target = tmp_path / "nested" / "preferences"
    assert paths.ensure_private_dir(target) == target
    if os.name != "nt":
        assert stat.S_IMODE(target.stat().st_mode) == 0o700
    if os.name != "nt":
        assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700
    target.chmod(0o755)
    with pytest.raises(paths.PathError):
        paths.ensure_private_dir(target)
