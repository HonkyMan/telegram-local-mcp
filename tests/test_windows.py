"""Portable contract tests plus Windows-only checks with disposable state."""
import os
import subprocess
import sys
import uuid
from types import SimpleNamespace

import pytest

from telegram_local_mcp import auth, paths, profile_flow, vault

windows = pytest.mark.skipif(sys.platform != "win32", reason="requires Win32")


def test_browser_dispatch_keeps_fragment_and_reports_launch_failure(monkeypatch):
    launched = []
    url = "http://127.0.0.1:1234/#sample-token"
    monkeypatch.setattr(profile_flow, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(os, "startfile", launched.append, raising=False)
    monkeypatch.setattr(profile_flow.shutil, "which", lambda _: None)
    profile_flow._browser_open(url)
    assert launched == [url]

    def unavailable(value):
        raise OSError(value)

    monkeypatch.setattr(os, "startfile", unavailable)
    with pytest.raises(profile_flow.BrowserSetupError, match="^browser_open_failed$"):
        profile_flow._browser_open(url)


def test_native_keyring_uses_machine_persistence_and_enforces_blob_limit(monkeypatch, tmp_path):
    from keyring.backends import Windows

    writes = []
    simulated = SimpleNamespace(
        CRED_TYPE_GENERIC=1, CRED_PERSIST_LOCAL_MACHINE=2, CRED_PERSIST_ENTERPRISE=3,
        CredWrite=lambda record, flags: writes.append(record),
    )
    monkeypatch.setattr(Windows, "win32cred", simulated, raising=False)
    monkeypatch.setattr(Windows.WinVaultKeyring, "_read_credential", lambda self, target: None)
    monkeypatch.setattr(vault.keyring, "get_keyring", Windows.WinVaultKeyring)
    store = vault.Vault(root=tmp_path)
    store.save(vault.Credentials(123, "a" * 32, "s" * 369))
    assert writes[0]["Persist"] == 2
    with pytest.raises(vault.VaultError, match="credential_record_too_large"):
        store.save(vault.Credentials(123, "a" * 32, "s" * 1300))
    assert len(writes) == 1


def test_frozen_cli_propagates_errors(tmp_path):
    from pathlib import Path

    entry = Path(__file__).resolve().parents[1] / "scripts/codex_frozen_entry.py"
    result = subprocess.run(
        [sys.executable, entry, "profiles"], capture_output=True, check=False,
        env={**os.environ, "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
             "TG_LOCAL_STATE_DIR": str(tmp_path / "state")},
    )
    assert b"credential_backend_unavailable" in result.stderr
    assert result.returncode == 1


def test_lock_between_processes_allows_readers_and_blocks_writer(tmp_path):
    path = tmp_path / "shared.lock"
    with paths.advisory_lock(path, shared=True):
        result = subprocess.run(
            [sys.executable, "-c", """
from pathlib import Path
import sys
from telegram_local_mcp.paths import PathError, advisory_lock
p = Path(sys.argv[1])
with advisory_lock(p, shared=True, blocking=False):
    print("read")
try:
    with advisory_lock(p, blocking=False):
        print("unexpected write")
except PathError as exc:
    print(exc.code)
""", str(path)], capture_output=True, timeout=20, text=True, check=True,
        )
        assert result.stdout.splitlines() == ["read", "state_lock_busy"]
    with paths.advisory_lock(path, blocking=False):
        pass


@windows
def test_windows_rejects_junction_and_unsafe_names(tmp_path):
    directory = tmp_path / "other"
    directory.mkdir()
    link = tmp_path / "junction"
    subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(directory)],
                   check=True, capture_output=True)
    with pytest.raises(paths.PathError):
        paths.ensure_private_dir(link / "private")
    assert not (directory / "private").exists()
    for name in ("data:stream", "NUL", "con.txt", "foo.", "foo "):
        with pytest.raises(paths.PathError):
            paths.secure_write(tmp_path / name, b"value")


@windows
def test_windows_rejects_foreign_access_on_dir_file_and_lock(tmp_path):
    import win32security as security

    folder = paths.ensure_private_dir(tmp_path / "очень важные данные")
    record = folder / "data"
    paths.secure_write(record, b"private")
    for path in (record, folder):
        info = security.DACL_SECURITY_INFORMATION
        acl = security.GetFileSecurity(str(path), info).GetSecurityDescriptorDacl()
        world = security.CreateWellKnownSid(security.WinWorldSid, None)
        assert not any(acl.GetAce(i)[-1] == world for i in range(acl.GetAceCount()))
        acl.AddAccessAllowedAce(security.ACL_REVISION, 0x120089, world)
        security.SetNamedSecurityInfo(str(path), security.SE_FILE_OBJECT, info,
                                     None, None, acl, None)
        if path == folder:
            with pytest.raises(paths.PathError):
                paths.ensure_private_dir(path)
        else:
            for operation in (paths.secure_read, paths.secure_delete,
                              lambda p: paths.secure_write(p, b"bad")):
                with pytest.raises(paths.PathError):
                    operation(path)
            with pytest.raises(paths.PathError), paths.advisory_lock(path):
                pytest.fail("unsafe lock accepted")
            assert record.read_bytes() == b"private"


@windows
def test_windows_rejects_hardlinks(tmp_path):
    target = tmp_path / "record"
    paths.secure_write(target, b"value")
    os.link(target, tmp_path / "alias")
    with pytest.raises(paths.PathError):
        paths.secure_read(target)
    with pytest.raises(paths.PathError):
        paths.secure_delete(target)


@windows
def test_windows_console_detection_rejects_piped_handles():
    result = subprocess.run([sys.executable, "-c",
                             ("from telegram_local_mcp.auth import _has_controlling_tty;"
                             "print(_has_controlling_tty())")],
                            input="", capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "False"
    if sys.stdin.isatty() and sys.stdout.isatty():
        assert auth._has_controlling_tty()


@windows
def test_windows_real_store_roundtrip_in_isolated_namespace(tmp_path, monkeypatch):
    import pywintypes
    import win32cred
    from keyring.backends.Windows import WinVaultKeyring

    service = "telegram-local-mcp-test-" + uuid.uuid4().hex
    probe = service + "-probe"
    try:
        win32cred.CredWrite({"Type": 1, "TargetName": probe, "UserName": "probe",
                             "CredentialBlob": "probe", "Persist": 2}, 0)
    except pywintypes.error as exc:
        if exc.winerror == 1312 and not os.getenv("TG_REQUIRE_WINVAULT"):
            pytest.skip("this noninteractive logon has no Windows credential set")
        raise
    else:
        win32cred.CredDelete(probe, 1)
    monkeypatch.setattr(vault, "_SERVICE", service)
    monkeypatch.setattr(vault.keyring, "get_keyring", WinVaultKeyring)
    a, b = [vault.Vault(uuid.uuid4().hex, root=tmp_path) for _ in range(2)]
    try:
        for i, store in enumerate([a, b]):
            store.save(vault.Credentials(123, "a" * 32, str(i) * 369))
            assert win32cred.CredRead(service, 1)["Persist"] == 2
        assert a.local_key() != b.local_key()
        a.delete()
        assert a.load() is None
        assert b.load().session == "1" * 369
    finally:
        a.delete()
        b.delete()


@windows
def test_windows_rejects_non_local_or_ambiguous_state(tmp_path, monkeypatch):
    from pathlib import Path

    for folder in (Path("relative"), Path(r"\\localhost\share\state"), Path(r"\\?\C:\state"),
                   tmp_path / ".." / "state", tmp_path / "name:stream", tmp_path / "aux.log"):
        monkeypatch.setenv("TG_LOCAL_STATE_DIR", str(folder))
        with pytest.raises(paths.PathError):
            paths.state_dir()


@windows
def test_windows_detects_unsafe_ancestor_before_creating_state(tmp_path):
    import win32security as security

    parent = paths.ensure_private_dir(tmp_path / "ancestor")
    info = security.DACL_SECURITY_INFORMATION
    acl = security.GetFileSecurity(str(parent), info).GetSecurityDescriptorDacl()
    world = security.CreateWellKnownSid(security.WinWorldSid, None)
    acl.AddAccessAllowedAce(security.ACL_REVISION, 0x10000, world)  # DELETE
    security.SetNamedSecurityInfo(str(parent), security.SE_FILE_OBJECT, info, None, None, acl, None)
    with pytest.raises(paths.PathError):
        paths.ensure_private_dir(parent / "state")
    assert not (parent / "state").exists()


@windows
def test_windows_failing_replace_keeps_old_value_and_removes_temporary_file(tmp_path, monkeypatch):
    import win32file

    path = tmp_path / "record"
    paths.secure_write(path, b"old")

    def fail(*args):
        raise PermissionError("test-only failure")

    monkeypatch.setattr(win32file, "MoveFileEx", fail)
    with pytest.raises(paths.PathError, match="^state_write_failed$"):
        paths.secure_write(path, b"new")
    assert paths.secure_read(path) == b"old"
    assert list(tmp_path.iterdir()) == [path]


@windows
def test_windows_lock_is_released_on_process_exit(tmp_path):
    script = """
import os, sys
from pathlib import Path
from telegram_local_mcp.paths import advisory_lock
with advisory_lock(Path(sys.argv[1])):
    os._exit(22)
"""
    path = tmp_path / "lease.lock"
    child = subprocess.run([sys.executable, "-c", script, str(path)], timeout=15, check=False)
    assert child.returncode == 22
    with paths.advisory_lock(path, blocking=False):
        pass


def test_console_qr_falls_back_to_glyphs_without_vt(monkeypatch):
    import io

    stream = io.StringIO()
    stream.isatty = lambda: True
    monkeypatch.setattr(auth, "require_local_tty", lambda: None)
    monkeypatch.setattr(auth, "_qr_ansi_available", lambda: False, raising=False)
    monkeypatch.setattr(auth.sys, "stdout", stream)
    auth._display_qr("tg://login?token=TEST_ONLY")
    text = stream.getvalue()
    assert "\x1b" not in text and "TEST_ONLY" not in text
    assert any(glyph in text for glyph in "█▀▄")
