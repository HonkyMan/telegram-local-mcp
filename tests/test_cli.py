import asyncio
import io
import json
import subprocess
import sys
from contextlib import contextmanager
from types import SimpleNamespace

import pytest


def test_redirected_status_preserves_unicode_executable_in_legacy_codepage(monkeypatch, tmp_path):
    from telegram_local_mcp import cli, vault

    binary = r"C:\Папка с пробелами\telegram-local.exe"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", binary)
    monkeypatch.setattr(vault.keyring, "get_keyring", lambda: None)
    monkeypatch.setenv("TG_LOCAL_STATE_DIR", str(tmp_path / "state"))
    stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", write_through=True)
    monkeypatch.setattr(sys, "stdout", stream)
    assert cli.main(["status"]) == 0
    assert json.loads(stream.buffer.getvalue())["local_cli"] == binary


@pytest.mark.parametrize(
    "args",
    [
        ["login"],
        ["login", "--qr"],
        ["profile-add", "work"],
        ["profile-switch", "work"],
        ["logout"],
        ["forget-local"],
        ["approve", "a" * 32],
    ],
)
def test_secret_or_send_commands_reject_agent_pipes(args, tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "telegram_local_mcp.cli", *args],
        input="SECRET_INPUT\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "local_terminal_required" in result.stdout + result.stderr
    assert "SECRET_INPUT" not in result.stdout + result.stderr


def test_cli_does_not_accept_credentials_as_options():
    result = subprocess.run(
        [sys.executable, "-m", "telegram_local_mcp.cli", "login", "--api-hash", "NOT_A_REAL_KEY"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    # Even invalid arguments must not be echoed: users can make mistakes.
    assert "NOT_A_REAL_KEY" not in result.stdout + result.stderr


def test_cli_qr_flag_routes_to_qr_login(monkeypatch):
    from telegram_local_mcp import cli

    enrollments = []

    async def enroll(profiles, name, method):
        enrollments.append((name, method))

    monkeypatch.setattr(cli, "require_local_tty", lambda: None)
    monkeypatch.setattr(cli, "Profiles", object)
    monkeypatch.setattr(cli, "terminal_enroll", enroll)
    assert cli.main(["login", "--qr"]) == 0
    assert enrollments == [("default", "qr")]


@pytest.mark.parametrize("failure", [ConnectionError, asyncio.CancelledError])
async def test_uncertain_send_consumes_draft_and_never_retries(monkeypatch, tmp_path, failure):
    from cryptography.fernet import Fernet

    from telegram_local_mcp import cli
    from telegram_local_mcp.adapter import account_binding
    from telegram_local_mcp.outbox import Outbox, OutboxError
    from telegram_local_mcp.vault import Credentials

    tmp_path.chmod(0o700)
    key = Fernet.generate_key()
    credentials = Credentials(123, "a" * 32, "fake-session")

    class Vault:
        def load(self):
            return credentials

        def local_key(self):
            return key

    calls = []

    class Gateway:
        def __init__(self, vault):
            pass

        async def send_approved(self, draft):
            calls.append(draft)
            raise failure("after write")

    box = Outbox(tmp_path / "outbox", key)
    draft = box.prepare(account_binding(credentials), "123", "Alice", "reply", None)
    monkeypatch.setattr(cli, "require_local_tty", lambda: None)

    class Profiles:
        @contextmanager
        def lease(self):
            yield SimpleNamespace(root=tmp_path, vault=Vault())

    monkeypatch.setattr(cli, "Profiles", Profiles)
    monkeypatch.setattr(cli, "TelegramAdapter", Gateway)
    monkeypatch.setattr("builtins.input", lambda _: "SEND " + draft["draft_id"][-8:])
    with pytest.raises(OutboxError, match="send_outcome_unknown"):
        await cli.approve(draft["draft_id"])
    with pytest.raises(OutboxError, match="draft_unavailable"):
        await cli.approve(draft["draft_id"])
    assert len(calls) == 1


async def test_switch_during_confirmation_preserves_the_original_draft(monkeypatch, tmp_path):
    from cryptography.fernet import Fernet

    from telegram_local_mcp import cli
    from telegram_local_mcp.adapter import account_binding
    from telegram_local_mcp.outbox import Outbox, OutboxError
    from telegram_local_mcp.vault import Credentials

    key = Fernet.generate_key()
    work = Credentials(123, "a" * 32, "work-session")
    personal = Credentials(123, "a" * 32, "personal-session")
    current = work

    class Profiles:
        @contextmanager
        def lease(self):
            vault = SimpleNamespace(load=lambda: current, local_key=lambda: key)
            yield SimpleNamespace(root=tmp_path, vault=vault)

    box = Outbox(tmp_path / "outbox", key)
    draft_id = box.prepare(account_binding(work), "123", "Alice", "reply", None)["draft_id"]

    def confirm(prompt):
        nonlocal current
        current = personal
        return "SEND " + draft_id[-8:]

    monkeypatch.setattr(cli, "require_local_tty", lambda: None)
    monkeypatch.setattr(cli, "Profiles", Profiles)
    monkeypatch.setattr("builtins.input", confirm)
    with pytest.raises(OutboxError, match="account_mismatch"):
        await cli.approve(draft_id)
    assert box.peek(draft_id)["text"] == "reply"


def test_revoked_session_can_be_forgotten_only_after_exact_local_confirmation(monkeypatch):
    from telegram_local_mcp import cli

    deleted = []

    class Vault:
        def delete(self):
            deleted.append(True)

    monkeypatch.setattr(cli, "require_local_tty", lambda: None)

    class Profiles:
        @contextmanager
        def lease(self, *, exclusive):
            assert exclusive
            yield SimpleNamespace(vault=Vault())

    monkeypatch.setattr(cli, "Profiles", Profiles)
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    assert cli.main(["forget-local"]) == 0
    assert deleted == []
    monkeypatch.setattr("builtins.input", lambda _: "FORGET LOCAL")
    assert cli.main(["forget-local"]) == 0
    assert deleted == [True]
