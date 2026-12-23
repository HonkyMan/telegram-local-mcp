import asyncio
import io
from types import SimpleNamespace

import pytest
from telethon.errors import PasswordHashInvalidError, SessionPasswordNeededError

from telegram_local_mcp import auth
from telegram_local_mcp.vault import Credentials


class Vault:
    def __init__(self):
        self.saved = None
        self.loads = 0

    def load(self):
        self.loads += 1
        return self.saved

    def save(self, credentials):
        self.saved = credentials


class QR:
    def __init__(self, client, errors=()):
        self.client = client
        self.errors = list(errors)
        self.generation = 0
        self.waiting = False
        self.finished = False

    @property
    def url(self):
        return "tg://login?token=SYNTHETIC_TOKEN_" + str(self.generation)

    async def recreate(self):
        self.generation += 1

    async def wait(self, timeout=None):
        assert 0 < timeout <= 30
        self.waiting = True
        try:
            await self.client.displayed.wait()
            self.client.displayed.clear()
            if self.errors:
                raise self.errors.pop(0)
            self.client.authorized = True
        finally:
            self.finished = True
            self.waiting = False


class Client:
    def __init__(self, errors=(), password_errors=(), bot=False):
        self.authorized = False
        self.disconnected = False
        self.password_errors = list(password_errors)
        self.passwords = []
        self.bot = bot
        self.displayed = asyncio.Event()
        self.qr = QR(self, errors)
        self.session = SimpleNamespace(save=lambda: "synthetic-qr-session")

    async def connect(self):
        pass

    async def disconnect(self):
        self.disconnected = True

    async def is_user_authorized(self):
        return self.authorized

    async def qr_login(self):
        return self.qr

    async def sign_in(self, **kwargs):
        assert set(kwargs) == {"password"}
        self.passwords.append(kwargs["password"])
        if self.password_errors:
            raise self.password_errors.pop(0)
        self.authorized = True

    async def get_me(self):
        return (
            SimpleNamespace(bot=self.bot)
            if self.authorized or getattr(self, "server_authorized", False)
            else None
        )


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setattr(auth, "require_local_tty", lambda: None)
    prompts, renders, constructors = [], [], []
    answers = iter(["12345", "a" * 32, "bad-password", "good-password"])

    def hidden(prompt, **kwargs):
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr(auth.getpass, "getpass", hidden)

    def install(client):
        def factory(session, api_id, api_hash, **kwargs):
            constructors.append(kwargs)
            return client

        def render(url):
            assert client.qr.waiting, "wait handler must be running before showing QR"
            renders.append(url)
            client.displayed.set()

        monkeypatch.setattr(auth, "TelegramClient", factory)
        monkeypatch.setattr(auth, "_display_qr", render, raising=False)
        return Vault()

    return install, prompts, renders, constructors


async def test_qr_login_needs_no_phone_or_service_code_and_saves_only_session(setup):
    install, prompts, renders, constructors = setup
    client = Client()
    vault = install(client)
    await auth.login(vault, method="qr")
    assert vault.saved == Credentials(12345, "a" * 32, "synthetic-qr-session")
    assert len(prompts) == 2
    assert len(renders) == 1
    assert constructors[0]["receive_updates"] is True
    assert client.disconnected and client.qr.finished


async def test_expired_qr_is_recreated_before_next_wait(setup):
    install, _, renders, _ = setup
    client = Client(errors=[TimeoutError()])
    vault = install(client)
    await auth.login(vault, method="qr")
    assert len(renders) == 2
    assert renders[0] != renders[1]
    assert vault.saved is not None


async def test_qr_timeouts_are_bounded_and_session_not_persisted(setup):
    install, _, renders, _ = setup
    client = Client(errors=[TimeoutError()] * 3)
    vault = install(client)
    with pytest.raises(auth.AuthError, match="qr_login_timeout"):
        await auth.login(vault, method="qr")
    assert len(renders) == 3
    assert vault.saved is None
    assert client.disconnected and client.qr.finished


async def test_qr_two_factor_password_is_hidden_and_retries_bounded(setup):
    install, prompts, _, _ = setup
    client = Client(
        errors=[SessionPasswordNeededError(None)], password_errors=[PasswordHashInvalidError(None)]
    )
    vault = install(client)
    await auth.login(vault, method="qr")
    assert vault.saved is not None
    assert len(prompts) == 4
    assert client.passwords == ["bad-password", "good-password"]
    assert client.disconnected


async def test_qr_login_rejects_bot_even_after_scan(setup):
    install, _, _, _ = setup
    client = Client(bot=True)
    vault = install(client)
    with pytest.raises(auth.AuthError, match="user_account_required"):
        await auth.login(vault, method="qr")
    assert vault.saved is None and client.disconnected


async def test_qr_error_does_not_leak_token_or_session(setup, capsys):
    install, _, _, _ = setup
    client = Client(errors=[RuntimeError("tg://login?token=PRIVATE_AUTH_TOKEN")])
    vault = install(client)
    with pytest.raises(auth.AuthError, match="authentication_failed") as error:
        await auth.login(vault, method="qr")
    output = capsys.readouterr()
    assert "PRIVATE_AUTH_TOKEN" not in output.out + output.err + str(error.value)
    assert vault.saved is None and client.disconnected


async def test_qr_render_failure_cancels_waiter_and_disconnects(setup, monkeypatch):
    install, _, _, _ = setup
    client = Client()
    vault = install(client)

    def fail_render(url):
        raise RuntimeError(url)

    monkeypatch.setattr(auth, "_display_qr", fail_render)
    with pytest.raises(auth.AuthError, match="authentication_failed"):
        await auth.login(vault, method="qr")
    assert client.qr.finished and not client.qr.waiting
    assert client.disconnected and vault.saved is None


async def test_qr_noninteractive_rejected_before_any_vault_access(monkeypatch):
    vault = Vault()

    def reject():
        raise auth.AuthError("local_terminal_required")

    monkeypatch.setattr(auth, "require_local_tty", reject)
    with pytest.raises(auth.AuthError, match="local_terminal_required"):
        await auth.login(vault, method="qr")
    assert vault.loads == 0


def test_qr_render_is_local_glyphs_without_url_or_disk(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    output = io.StringIO()
    output.isatty = lambda: True
    monkeypatch.setattr(auth, "require_local_tty", lambda: None)
    monkeypatch.setattr(auth, "_qr_ansi_available", lambda: True)
    monkeypatch.setattr(auth.sys, "stdout", output)
    auth._display_qr("tg://login?token=SYNTHETIC_TOKEN")
    rendered = output.getvalue()
    assert any(c in rendered for c in "█▀▄")
    assert "\x1b[48;5;232m" in rendered  # Fixed contrast across dark/light terminal themes.
    assert "tg://" not in rendered and "SYNTHETIC_TOKEN" not in rendered
    assert list(tmp_path.iterdir()) == []


async def test_qr_cancellation_cleans_waiter_and_never_saves_session(setup):
    install, _, _, _ = setup
    client = Client()
    vault = install(client)
    never = asyncio.Event()

    async def wait(timeout=None):
        client.qr.waiting = True
        try:
            await never.wait()
        finally:
            client.qr.waiting = False
            client.qr.finished = True

    client.qr.wait = wait
    task = asyncio.create_task(auth.login(vault, method="qr"))
    await client.displayed.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert client.qr.finished and not client.qr.waiting
    assert client.disconnected and vault.saved is None


class ProtocolClient:
    """Real Telethon QRLogin, fake MTProto transport/event dispatch only."""

    api_id = 12345
    api_hash = "a" * 32

    def __init__(self, *, migrate=False):
        self.handlers = []
        self.accepted = False
        self.authorized = False
        self.exports = 0
        self.migrate = migrate
        self.dc = None

    async def qr_login(self):
        from telethon.tl.custom.qrlogin import QRLogin

        qr = QRLogin(self, [])
        await qr.recreate()
        return qr

    def add_event_handler(self, handler, event):
        self.handlers.append(handler)

    def remove_event_handler(self, handler):
        self.handlers.remove(handler)

    async def _on_login(self, user):
        self.authorized = True

    async def get_me(self):
        from telethon import types

        return types.User(id=123) if self.accepted else None

    async def _switch_dc(self, dc):
        self.dc = dc

    async def __call__(self, request):
        from datetime import UTC, datetime, timedelta

        from telethon import functions, types

        if isinstance(request, functions.auth.ExportLoginTokenRequest):
            self.exports += 1
            if not self.accepted:
                return types.auth.LoginToken(
                    expires=datetime.now(UTC) + timedelta(seconds=30),
                    token=b"synthetic-token-" + bytes([self.exports]),
                )
            if self.migrate:
                return types.auth.LoginTokenMigrateTo(dc_id=2, token=b"synthetic-migration")
        else:
            assert isinstance(request, functions.auth.ImportLoginTokenRequest)
        return types.auth.LoginTokenSuccess(
            authorization=types.auth.Authorization(user=types.User(id=123))
        )


@pytest.mark.parametrize("migrate", [False, True])
async def test_real_telethon_qr_wait_registers_before_render_and_removes_handler(
    monkeypatch, migrate
):
    from telethon import types

    client = ProtocolClient(migrate=migrate)

    def render(url):
        assert client.handlers
        client.accepted = True
        asyncio.create_task(client.handlers[0](types.UpdateLoginToken()))

    monkeypatch.setattr(auth, "_display_qr", render)
    await auth._qr_login(client)
    assert client.authorized and client.handlers == []
    assert client.dc == (2 if migrate else None)


async def test_real_telethon_qr_refresh_removes_expired_wait_handler(monkeypatch):
    from telethon import types

    client = ProtocolClient()
    seen = []

    def render(url):
        assert len(client.handlers) == 1
        seen.append(url)
        if len(seen) == 2:
            client.accepted = True
            asyncio.create_task(client.handlers[0](types.UpdateLoginToken()))

    monkeypatch.setattr(auth, "_display_qr", render)
    # Leave room for Windows event-loop timers with a 15.6 ms tick.
    monkeypatch.setattr(auth, "_QR_WAIT_SECONDS", 0.15)
    await auth._qr_login(client)
    assert client.authorized and client.handlers == []
    assert len(seen) == 2 and seen[0] != seen[1]


@pytest.mark.parametrize("cached_authorization", [False, True])
async def test_confirmation_timeout_checks_fresh_authorization_before_refresh(
    setup, cached_authorization
):
    install, _, renders, _ = setup
    client = Client(errors=[TimeoutError()])
    original = client.qr.wait

    async def wait(timeout=None):
        try:
            await original(timeout)
        except TimeoutError:
            client.server_authorized = True
            client.authorized = cached_authorization
            raise

    client.qr.wait = wait
    vault = install(client)
    await auth.login(vault, method="qr")
    assert len(renders) == 1 and client.qr.generation == 0
    assert vault.saved is not None and client.disconnected


async def test_real_telethon_confirmation_timeout_keeps_authorized_session(monkeypatch):
    from telethon import types

    client = ProtocolClient()

    async def slow_on_login(user):
        client.authorized = True
        await asyncio.Event().wait()

    client._on_login = slow_on_login

    def render(url):
        assert client.handlers
        client.accepted = True
        asyncio.create_task(client.handlers[0](types.UpdateLoginToken()))

    monkeypatch.setattr(auth, "_display_qr", render)
    monkeypatch.setattr(auth, "_QR_WAIT_SECONDS", 0.15)
    monkeypatch.setattr(auth, "_QR_CONFIRM_GRACE_SECONDS", 0.1, raising=False)
    # Parent timeout below keeps a missing implementation from hanging 15 seconds.
    async with asyncio.timeout(1):
        await auth._qr_login(client)
    assert client.exports == 2
    assert client.authorized and client.handlers == []
