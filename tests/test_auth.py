import io
import logging
from types import SimpleNamespace

import pytest
from telethon import TelegramClient, functions, password, types
from telethon.errors import (
    PasswordHashInvalidError,
    PhoneCodeInvalidError,
    SessionPasswordNeededError,
)
from telethon.sessions import StringSession

from telegram_local_mcp import auth
from telegram_local_mcp.vault import Credentials


class FakeVault:
    def __init__(self, credentials=None):
        self.credentials = credentials
        self.loads = 0
        self.deletes = 0

    def load(self):
        self.loads += 1
        return self.credentials

    def save(self, credentials):
        self.credentials = credentials

    def delete(self):
        self.deletes += 1
        self.credentials = None


class FakeClient:
    def __init__(self, *, bot=False, code_errors=(), password_errors=(), logout=True):
        self.bot = bot
        self.code_errors = list(code_errors)
        self.password_errors = list(password_errors)
        self.logout_result = logout
        self.connected = False
        self.disconnected = False
        self.authorized = False
        self.code_requests = []
        self.code_attempts = []
        self.password_attempts = []
        self.session = SimpleNamespace(save=lambda: "authorized-session")

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.disconnected = True

    async def is_user_authorized(self):
        return self.authorized

    async def send_code_request(self, phone):
        self.code_requests.append(phone)
        return SimpleNamespace(phone_code_hash="phone-code-hash")

    async def sign_in(self, **kwargs):
        if "password" in kwargs:
            self.password_attempts.append(kwargs["password"])
            if self.password_errors:
                raise self.password_errors.pop(0)
        else:
            self.code_attempts.append(kwargs)
            if self.code_errors:
                raise self.code_errors.pop(0)
        self.authorized = True
        return SimpleNamespace(id=123, bot=self.bot)

    async def get_me(self):
        return SimpleNamespace(id=123, bot=self.bot)

    async def log_out(self):
        return self.logout_result


@pytest.fixture
def interactive(monkeypatch):
    monkeypatch.setattr(auth, "require_local_tty", lambda: None)
    prompts = []
    answers = iter(["12345", "a" * 32, "+15555555555", "12345"])

    def hidden(prompt, **kwargs):
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr(auth.getpass, "getpass", hidden)

    def supply(values):
        nonlocal answers
        answers = iter(values)

    return prompts, supply


@pytest.fixture
def client_factory(monkeypatch):
    calls = []

    def install(client):
        def factory(session, api_id, api_hash, **kwargs):
            calls.append((session, api_id, api_hash, kwargs))
            return client

        monkeypatch.setattr(auth, "TelegramClient", factory)

    return calls, install


def test_tty_guard_requires_both_streams_and_controlling_terminal(monkeypatch):
    monkeypatch.setattr(auth, "_has_controlling_tty", lambda: True)
    for input_tty, output_tty in ((False, False), (False, True), (True, False)):
        monkeypatch.setattr(
            auth.sys, "stdin", SimpleNamespace(isatty=lambda ready=input_tty: ready)
        )
        monkeypatch.setattr(
            auth.sys, "stdout", SimpleNamespace(isatty=lambda ready=output_tty: ready)
        )
        with pytest.raises(auth.AuthError) as caught:
            auth.require_local_tty()
        assert caught.value.code == "local_terminal_required"
    monkeypatch.setattr(auth.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(auth.sys, "stdout", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(auth, "_has_controlling_tty", lambda: False)
    with pytest.raises(auth.AuthError):
        auth.require_local_tty()


@pytest.mark.asyncio
async def test_noninteractive_login_never_reads_vault_or_inputs(monkeypatch):
    vault = FakeVault()
    monkeypatch.setattr(auth.sys, "stdin", io.StringIO("private-input"))
    monkeypatch.setattr(auth.sys, "stdout", io.StringIO())
    with pytest.raises(auth.AuthError) as caught:
        await auth.login(vault)
    assert caught.value.code == "local_terminal_required"
    assert vault.loads == 0
    assert vault.credentials is None


@pytest.mark.asyncio
async def test_login_uses_hidden_inputs_in_memory_session_and_no_updates(
    interactive, client_factory
):
    calls, install = client_factory
    client = FakeClient()
    install(client)
    vault = FakeVault()
    await auth.login(vault)
    assert vault.credentials == Credentials(12345, "a" * 32, "authorized-session")
    assert isinstance(calls[0][0], StringSession)
    assert calls[0][3]["receive_updates"] is False
    assert calls[0][3]["flood_sleep_threshold"] == 0
    assert client.code_requests == ["+15555555555"]
    assert client.code_attempts == [
        {"phone": "+15555555555", "code": "12345", "phone_code_hash": "phone-code-hash"}
    ]
    assert client.disconnected
    assert len(interactive[0]) == 4
    assert logging.getLogger("telethon").disabled


@pytest.mark.asyncio
async def test_login_refuses_existing_login_before_asking_for_secrets(interactive, client_factory):
    _, install = client_factory
    install(FakeClient())
    vault = FakeVault(Credentials(12345, "a" * 32, "existing-session"))
    with pytest.raises(auth.AuthError) as caught:
        await auth.login(vault)
    assert caught.value.code == "already_authenticated"
    assert interactive[0] == []


async def test_additional_login_reuses_application_but_creates_a_fresh_session(
    interactive, client_factory
):
    prompts, supply = interactive
    supply(["+15555555555", "12345"])
    calls, install = client_factory
    install(FakeClient())
    vault = FakeVault()
    await auth.login(vault, application=(98765, "b" * 32))
    assert calls[0][1:3] == (98765, "b" * 32)
    assert isinstance(calls[0][0], StringSession)
    assert vault.credentials == Credentials(98765, "b" * 32, "authorized-session")
    assert len(prompts) == 2


async def test_browser_code_login_retries_code_and_opens_2fa_form(client_factory):
    calls, install = client_factory
    install(FakeClient(code_errors=[PhoneCodeInvalidError(None), SessionPasswordNeededError(None)]))
    prompts = []

    class Browser:
        async def prompt(self, step, *, retry):
            prompts.append((step, retry))
            return {step: "12345" if step == "code" else "synthetic-password"}

        def show_progress(self):
            pass

    credentials = await auth.authenticate(
        (12345, "a" * 32), method="code", phone="+15555555555", ui=Browser()
    )
    assert credentials == Credentials(12345, "a" * 32, "authorized-session")
    assert prompts == [("code", False), ("code", True), ("password", False)]
    assert calls[0][3]["receive_updates"] is False


@pytest.mark.parametrize("number", [
    "+7 999 050 5030",
    "+7 (999) 050 5030",
    "+7 999 050 50-30",
    "tel:+７（９９９）０５０－５０－３０",
    "00\u202f٧ (٩٩٩) ٠٥٠ ٥٠–٣٠",
    "7 (999) 050.50.30",
])
def test_formatted_phone_numbers_have_one_international_representation(number):
    assert auth.normalize_phone(number) == "+79990505030"


@pytest.mark.parametrize("number", [
    "+7 999 050 50-30 ext 6", "tel:+79990505030;ext=6", "+7 999 call-me",
    "7+9990505030", "+1234567890123456", "+-------",
])
def test_ambiguous_or_out_of_range_phone_is_not_sent(number):
    with pytest.raises(auth.AuthError, match="invalid_login_input"):
        auth.normalize_phone(number)


async def test_browser_payload_at_the_telethon_request_boundary(monkeypatch):
    expected_password = '  Тест+🔐&"  '
    requests = []
    challenge = object()
    proof = types.InputCheckPasswordSRP(123, b"A", b"M1")
    user = SimpleNamespace(id=123, bot=False)
    authorized = False

    class TestTransportClient(TelegramClient):
        async def connect(self):
            pass

        async def disconnect(self):
            pass

        async def is_user_authorized(self):
            return authorized

        async def get_me(self):
            return user if authorized else None

        async def _on_login(self, _):
            nonlocal authorized
            authorized = True
            return user

        async def __call__(self, request):
            requests.append(request)
            if isinstance(request, functions.auth.SendCodeRequest):
                return types.auth.SentCode(types.auth.SentCodeTypeApp(5), "synthetic-code-hash")
            if isinstance(request, functions.auth.SignInRequest):
                raise SessionPasswordNeededError(request)
            if isinstance(request, functions.account.GetPasswordRequest):
                return challenge
            if isinstance(request, functions.auth.CheckPasswordRequest):
                assert request.password is proof
                return SimpleNamespace(user=user)
            raise AssertionError(type(request))

    def compute_check(received_challenge, received_password):
        assert received_challenge is challenge
        assert received_password.encode("utf-8") == expected_password.encode("utf-8")
        return proof

    class Browser:
        async def prompt(self, step, *, retry):
            assert not retry
            return {"code": "０１２-３４"} if step == "code" else {"password": expected_password}

        def show_progress(self):
            pass

    monkeypatch.setattr(auth, "TelegramClient", TestTransportClient)
    monkeypatch.setattr(password, "compute_check", compute_check)
    await auth.authenticate((12345, "a" * 32), method="code", phone="+7 (999) 050 50-30", ui=Browser())
    assert [type(request) for request in requests] == [
        functions.auth.SendCodeRequest, functions.auth.SignInRequest,
        functions.account.GetPasswordRequest, functions.auth.CheckPasswordRequest,
    ]
    assert requests[0].phone_number == requests[1].phone_number == "79990505030"
    assert requests[1].phone_code == "01234"
    assert requests[1].phone_code_hash == "synthetic-code-hash"


@pytest.mark.asyncio
async def test_login_handles_two_factor_with_hidden_password(interactive, client_factory):
    prompts, supply = interactive
    supply(["12345", "a" * 32, "+15555555555", "12345", "first-password", "second-password"])
    client = FakeClient(
        code_errors=[SessionPasswordNeededError(None)],
        password_errors=[PasswordHashInvalidError(None)],
    )
    client_factory[1](client)
    vault = FakeVault()
    await auth.login(vault)
    assert vault.credentials.session == "authorized-session"
    assert client.password_attempts == ["first-password", "second-password"]
    assert len(prompts) == 6
    assert client.disconnected


@pytest.mark.asyncio
async def test_invalid_codes_are_bounded_and_error_contains_no_secrets(interactive, client_factory):
    interactive[1](["12345", "a" * 32, "+15555555555", "bad-code", "bad-code", "bad-code"])
    client = FakeClient(code_errors=[PhoneCodeInvalidError(None)] * 3)
    client_factory[1](client)
    vault = FakeVault()
    with pytest.raises(auth.AuthError) as caught:
        await auth.login(vault)
    assert caught.value.code == "authentication_failed"
    assert "bad-code" not in str(caught.value)
    assert len(client.code_attempts) == 3
    assert vault.credentials is None
    assert client.disconnected


@pytest.mark.asyncio
async def test_bot_login_never_persists_session(interactive, client_factory):
    client = FakeClient(bot=True)
    client_factory[1](client)
    vault = FakeVault()
    with pytest.raises(auth.AuthError) as caught:
        await auth.login(vault)
    assert caught.value.code == "user_account_required"
    assert vault.credentials is None
    assert client.disconnected


@pytest.mark.asyncio
async def test_login_sanitizes_unexpected_network_exception(interactive, client_factory):
    client = FakeClient()

    async def broken():
        raise RuntimeError("leaked-phone-and-session")

    client.connect = broken
    client_factory[1](client)
    with pytest.raises(auth.AuthError) as caught:
        await auth.login(FakeVault())
    assert str(caught.value) == "authentication_failed"
    assert caught.value.__cause__ is None
    assert client.disconnected


@pytest.mark.asyncio
@pytest.mark.parametrize("remote_success", [True, False])
async def test_logout_preserves_vault_until_remote_revocation_confirmed(
    client_factory, remote_success
):
    # An empty StringSession is a valid serializable test fixture with no live auth key.
    credentials = Credentials(12345, "a" * 32, "")
    vault = FakeVault(credentials)
    client = FakeClient(logout=remote_success)
    client_factory[1](client)
    if remote_success:
        await auth.logout(vault)
        assert vault.credentials is None
        assert vault.deletes == 1
    else:
        with pytest.raises(auth.AuthError) as caught:
            await auth.logout(vault)
        assert caught.value.code == "remote_logout_failed"
        assert vault.credentials is credentials
        assert vault.deletes == 0
    assert client.disconnected


@pytest.mark.asyncio
async def test_logout_without_credentials_does_not_connect(client_factory):
    calls, _ = client_factory
    await auth.logout(FakeVault())
    assert calls == []


@pytest.mark.asyncio
async def test_hidden_input_echo_fallback_is_rejected(interactive, client_factory, monkeypatch):
    import warnings

    def unsafe(*args, **kwargs):
        warnings.warn("echo fallback", auth.getpass.GetPassWarning)
        return "should-never-use"

    monkeypatch.setattr(auth.getpass, "getpass", unsafe)
    with pytest.raises(auth.AuthError) as caught:
        await auth.login(FakeVault())
    assert caught.value.code == "local_terminal_required"
    assert client_factory[0] == []


@pytest.mark.asyncio
async def test_two_factor_password_attempts_are_bounded(interactive, client_factory):
    interactive[1](["12345", "a" * 32, "+15555555555", "12345", "p1", "p2", "p3"])
    client = FakeClient(
        code_errors=[SessionPasswordNeededError(None)],
        password_errors=[PasswordHashInvalidError(None)] * 3,
    )
    client_factory[1](client)
    vault = FakeVault()
    with pytest.raises(auth.AuthError) as caught:
        await auth.login(vault)
    assert caught.value.code == "authentication_failed"
    assert client.password_attempts == ["p1", "p2", "p3"]
    assert vault.credentials is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "inputs",
    [
        ["0", "a" * 32, "+15555555555"],
        ["12345", "invalid-hash", "+15555555555"],
        ["12345", "a" * 32, "12345:bot-token"],
    ],
)
async def test_invalid_login_inputs_do_not_connect(interactive, client_factory, inputs):
    interactive[1](inputs)
    with pytest.raises(auth.AuthError) as caught:
        await auth.login(FakeVault())
    assert caught.value.code == "invalid_login_input"
    assert client_factory[0] == []


@pytest.mark.asyncio
async def test_logout_network_failure_keeps_credentials(client_factory):
    client = FakeClient()

    async def broken():
        raise RuntimeError("secret-session")

    client.log_out = broken
    client_factory[1](client)
    credentials = Credentials(12345, "a" * 32, "")
    vault = FakeVault(credentials)
    with pytest.raises(auth.AuthError) as caught:
        await auth.logout(vault)
    assert caught.value.code == "remote_logout_failed"
    assert "secret-session" not in str(caught.value)
    assert vault.credentials is credentials
    assert vault.deletes == 0
    assert client.disconnected


def test_telethon_child_loggers_cannot_leak_even_through_root_handler(caplog):
    auth._quiet_telethon()
    logger = logging.getLogger("telethon.utils")
    with caplog.at_level(logging.DEBUG):
        logger.warning("private-session-warning")
        logging.getLogger("telethon.new_child").error("private-phone-error")
    assert "private-session-warning" not in caplog.text
    assert "private-phone-error" not in caplog.text
