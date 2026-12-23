"""Interactive human login with in-memory Telethon sessions."""

from __future__ import annotations

import asyncio
import getpass
import logging
import os
import re
import sys
import unicodedata
import warnings
from itertools import count

from telethon import TelegramClient
from telethon.errors import (
    ApiIdInvalidError,
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeEmptyError,
    PhoneCodeExpiredError,
    PhoneCodeHashEmptyError,
    PhoneCodeInvalidError,
    PhoneNumberBannedError,
    PhoneNumberFloodError,
    PhoneNumberInvalidError,
    ServerError,
    SessionPasswordNeededError,
    SrpIdInvalidError,
    SrpPasswordChangedError,
)
from telethon.sessions import StringSession

from .vault import Credentials, Vault, VaultError

_ATTEMPTS = 3
_QR_WAIT_SECONDS = 30
_QR_CONFIRM_GRACE_SECONDS = 15
_DIGIT_SEPARATORS = (
    "\u00ad\u061c\u200b\u200e\u200f\u202a\u202b\u202c\u202d\u202e"
    "\u2066\u2067\u2068\u2069\ufeff-‐‑‒–—−－"
)


class AuthError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _windows_console_mode(stream) -> int | None:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    # Inspect the actual streams, never a separately opened CONIN$/CONOUT$.
    get_mode = ctypes.WinDLL("kernel32", use_last_error=True).GetConsoleMode
    get_mode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    get_mode.restype = wintypes.BOOL
    mode = wintypes.DWORD()
    try:
        if get_mode(msvcrt.get_osfhandle(stream.fileno()), ctypes.byref(mode)):
            return mode.value
    except (AttributeError, OSError, ValueError):
        pass
    return None


def _qr_ansi_available() -> bool:
    # Without ENABLE_VIRTUAL_TERMINAL_PROCESSING, raw ANSI escapes damage the QR.
    return sys.platform != "win32" or bool((_windows_console_mode(sys.stdout) or 0) & 0x04)


def _has_controlling_tty() -> bool:
    """Check actual console handles or a foreground POSIX controlling terminal."""
    if sys.platform == "win32":
        return all(_windows_console_mode(s) is not None for s in (sys.stdin, sys.stdout))
    fd = None
    try:
        fd = os.open("/dev/tty", os.O_RDONLY | getattr(os, "O_NOCTTY", 0))
        return os.isatty(fd) and os.tcgetpgrp(fd) == os.getpgrp()
    except (OSError, AttributeError):
        return False
    finally:
        if fd is not None:
            os.close(fd)


def require_local_tty() -> None:
    # A terminal check cannot distinguish a human terminal from a same-user
    # process that deliberately provisions a PTY. Setup instructions prohibit
    # running login or approvals through the agent's terminal tool.
    try:
        ready = sys.stdin.isatty() and sys.stdout.isatty() and _has_controlling_tty()
    except (AttributeError, OSError, ValueError):
        ready = False
    if not ready:
        raise AuthError("local_terminal_required")


def _hidden(prompt: str, *, limit: int = 4096) -> str:
    try:
        with warnings.catch_warnings():
            # getpass otherwise falls back to echoing stdin when terminal
            # settings fail. Never accept that fallback for credentials.
            warnings.simplefilter("error", getpass.GetPassWarning)
            value = getpass.getpass(prompt, stream=sys.stdout)
    except (getpass.GetPassWarning, EOFError, OSError):
        raise AuthError("local_terminal_required") from None
    if not value or len(value) > limit:
        raise AuthError("invalid_login_input")
    return value


def _quiet_telethon() -> logging.Logger:
    # A parent's ``disabled`` flag does not stop records propagated from its
    # children. Isolate the entire branch, including Telethon utility loggers
    # which do not use the client-supplied base logger.
    telethon_logger = logging.getLogger("telethon")
    telethon_logger.handlers = [logging.NullHandler()]
    telethon_logger.propagate = False
    telethon_logger.setLevel(logging.CRITICAL + 1)
    telethon_logger.disabled = True
    for name, existing in tuple(logging.Logger.manager.loggerDict.items()):
        if name.startswith("telethon.") and isinstance(existing, logging.Logger):
            existing.handlers = [logging.NullHandler()]
            existing.propagate = False
            existing.disabled = True
    logger = logging.getLogger("telegram_local_mcp.telethon_silent")
    logger.handlers = [logging.NullHandler()]
    logger.propagate = False
    logger.setLevel(logging.CRITICAL + 1)
    logger.disabled = True
    return logger


def _client(
    session: StringSession, api_id: int, api_hash: str, *, receive_updates=False
) -> TelegramClient:
    return TelegramClient(
        session,
        api_id,
        api_hash,
        receive_updates=receive_updates,
        flood_sleep_threshold=0,
        request_retries=0,
        connection_retries=1,
        auto_reconnect=False,
        base_logger=_quiet_telethon(),
    )


async def _password_login(client: TelegramClient, ui=None) -> None:
    for attempt in range(_ATTEMPTS) if ui is None else count():
        if ui is None:
            password = _hidden("Telegram two-step verification password (hidden): ")
        else:
            password = (await ui.prompt("password", retry=attempt > 0))["password"]
            validate_input(password, limit=4096)
            ui.show_progress()
        try:
            try:
                await client.sign_in(password=password)
            except (SrpIdInvalidError, SrpPasswordChangedError):
                # sign_in requests fresh SRP parameters on each call.
                await client.sign_in(password=password)
            return
        except (PasswordHashInvalidError, SrpIdInvalidError, SrpPasswordChangedError):
            continue
    raise AuthError("authentication_failed")


def _validate_qr(url: str) -> None:
    if (
        not isinstance(url, str)
        or re.fullmatch(r"tg://login\?token=[A-Za-z0-9_-]{1,512}", url) is None
    ):
        raise AuthError("qr_token_invalid")


def _display_qr(url: str) -> None:
    """Render only to the user's terminal; never print/store the auth URI itself."""
    require_local_tty()
    _validate_qr(url)
    import qrcode

    qr = qrcode.QRCode(border=4, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(url)
    qr.make(fit=True)
    print("On your phone: Telegram > Settings > Devices > Link Desktop Device.")
    print("Scan the newest QR below. Keep this terminal private; do not share the QR.")
    qr.print_ascii(out=sys.stdout, tty=_qr_ansi_available(), invert=True)
    sys.stdout.flush()


async def _qr_login(client: TelegramClient, ui=None) -> None:
    try:
        async with asyncio.timeout(_QR_WAIT_SECONDS):
            qr = await client.qr_login()
        for attempt in range(_ATTEMPTS):
            if attempt:
                async with asyncio.timeout(_QR_WAIT_SECONDS):
                    await qr.recreate()
            waiter = asyncio.create_task(qr.wait(timeout=_QR_WAIT_SECONDS))
            try:
                # QRLogin registers its event handler only when wait() starts.
                # A scan must not race ahead of handler registration.
                await asyncio.sleep(0)
                if ui is None:
                    _display_qr(qr.url)
                else:
                    _validate_qr(qr.url)
                    ui.show_qr(qr.url)
                async with asyncio.timeout(_QR_WAIT_SECONDS + _QR_CONFIRM_GRACE_SECONDS):
                    await waiter
                return
            except TimeoutError:
                # Telegram may already have accepted the scan while final state
                # synchronization timed out. Probe the server, not the cached
                # pre-login authorization flag, before exporting another token.
                async with asyncio.timeout(_QR_WAIT_SECONDS):
                    if await client.get_me() is not None:
                        return
                if attempt == _ATTEMPTS - 1:
                    raise AuthError("qr_login_timeout") from None
                if ui is None:
                    print("QR expired or confirmation timed out. Generating a fresh QR below.")
                else:
                    ui.show_progress()
            finally:
                if not waiter.done():
                    waiter.cancel()
                # Consume exceptions/cancellation so tokens cannot appear in a
                # background task traceback if rendering or user input fails.
                await asyncio.gather(waiter, return_exceptions=True)
    except SessionPasswordNeededError:
        await _password_login(client, ui)
    except TimeoutError:
        raise AuthError("qr_login_timeout") from None


async def _code_login(client: TelegramClient, phone: str, ui=None) -> None:
    try:
        sent = await client.send_code_request(phone)
    except SessionPasswordNeededError:
        await _password_login(client, ui)
        return
    for attempt in range(_ATTEMPTS) if ui is None else count():
        if ui is None:
            code = _hidden("Telegram login code (hidden): ", limit=32)
        else:
            raw_code = (await ui.prompt("code", retry=attempt > 0))["code"]
            try:
                code = _compact_digits(raw_code, limit=64)
                validate_input(code, limit=32)
            except AuthError:
                continue
            ui.show_progress()
        try:
            await client.sign_in(phone=phone, code=code, phone_code_hash=sent.phone_code_hash)
            return
        except (PhoneCodeEmptyError, PhoneCodeInvalidError):
            continue
        except SessionPasswordNeededError:
            await _password_login(client, ui)
            return
        except (PhoneCodeExpiredError, PhoneCodeHashEmptyError):
            raise AuthError("login_code_expired") from None
    raise AuthError("authentication_failed")


def validate_input(value: str, *, limit: int) -> None:
    if not isinstance(value, str) or not 1 <= len(value) <= limit:
        raise AuthError("invalid_login_input")


def _compact_digits(value: str, *, limit: int, phone: bool = False) -> str:
    validate_input(value, limit=limit)
    separators = _DIGIT_SEPARATORS + "()（）.．/／" if phone else _DIGIT_SEPARATORS
    result = []
    for char in value:
        if char.isdecimal():
            result.append(str(unicodedata.decimal(char)))
        elif char.isspace() or char in separators:
            continue
        elif phone and char in "+＋" and not result:
            result.append("+")
        else:
            raise AuthError("invalid_login_input")
    return "".join(result)


def normalize_phone(value: str) -> str:
    """Accept a formatted international number and return ASCII +countrycode…."""
    validate_input(value, limit=96)
    value = value.strip()
    if value[:4].lower() == "tel:":
        value = value[4:]
    compact = _compact_digits(value, limit=96, phone=True)
    if compact.startswith("+"):
        digits = compact[1:]
    else:
        digits = compact.removeprefix("00")
    if re.fullmatch(r"[1-9][0-9]{4,14}", digits) is None:
        raise AuthError("invalid_login_input")
    return f"+{digits}"


def parse_application(api_id_text: str, api_hash: str) -> tuple[int, str]:
    validate_input(api_id_text, limit=16)
    validate_input(api_hash, limit=32)
    if (
        not api_id_text.isascii()
        or not api_id_text.isdecimal()
        or not 0 < int(api_id_text) < 2**31
        or re.fullmatch(r"[0-9a-fA-F]{32}", api_hash) is None
    ):
        raise AuthError("invalid_login_input")
    return int(api_id_text), api_hash


async def login(vault: Vault, *, method: str = "code", application=None) -> None:
    """Login from the human's terminal and persist only to the supplied vault."""
    require_local_tty()
    if method not in ("code", "qr"):
        raise AuthError("invalid_login_method")
    if vault.load() is not None:
        raise AuthError("already_authenticated")
    vault.save(await terminal_authenticate(method, application))


async def terminal_authenticate(method: str, application=None) -> Credentials:
    require_local_tty()
    if application is None:
        application = parse_application(
            _hidden("Telegram API ID (hidden): ", limit=16),
            _hidden("Telegram API hash (hidden): ", limit=32),
        )
    phone = (
        _hidden("Phone number with country code (hidden): ", limit=96) if method == "code" else None
    )
    return await authenticate(application, method=method, phone=phone)


async def authenticate(
    application, *, method: str, phone: str | None = None, ui=None
) -> Credentials:
    """Create a fresh local session from one of the two human interfaces."""
    api_id, api_hash = parse_application(str(application[0]), application[1])
    if method not in ("code", "qr"):
        raise AuthError("invalid_login_method")
    if method == "code":
        phone = normalize_phone(phone)
    client = None
    try:
        client = _client(StringSession(), api_id, api_hash, receive_updates=method == "qr")
        async with asyncio.timeout(45):
            await client.connect()
            if await client.is_user_authorized():
                raise AuthError("unexpected_authorization_state")
        if method == "qr":
            await _qr_login(client, ui)
        else:
            await _code_login(client, phone, ui)
        if ui is not None:
            ui.show_progress()
        async with asyncio.timeout(45):
            user = await client.get_me()
            if user is None or getattr(user, "bot", True):
                raise AuthError("user_account_required")
            # QR recovery can authorize get_me before Telethon refreshes its cache.
            if method == "code" and not await client.is_user_authorized():
                raise AuthError("authentication_failed")
        # Save on the instance: calling StringSession.save() on the class loses
        # the newly authorized in-memory session.
        return Credentials(api_id, api_hash, client.session.save())
    except (AuthError, VaultError):
        raise
    except (FloodWaitError, PhoneNumberFloodError):
        raise AuthError("authentication_rate_limited") from None
    except ApiIdInvalidError:
        raise AuthError("invalid_telegram_application") from None
    except PhoneNumberInvalidError:
        raise AuthError("invalid_phone_number") from None
    except PhoneNumberBannedError:
        raise AuthError("phone_number_banned") from None
    except (OSError, ServerError):
        raise AuthError("telegram_unreachable") from None
    except Exception:  # noqa: BLE001 -- Auth exceptions may contain secrets; sanitize all.
        raise AuthError("authentication_failed") from None
    finally:
        if client is not None:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001, S110 -- Never log auth cleanup exceptions.
                pass


async def logout(vault: Vault) -> None:
    """Revoke the Telegram session before deleting the native vault entries."""
    credentials = vault.load()
    if credentials is None:
        return
    client = None
    try:
        client = _client(
            StringSession(credentials.session), credentials.api_id, credentials.api_hash
        )
        await client.connect()
        if await client.log_out() is not True:
            raise AuthError("remote_logout_failed")
        vault.delete()
    except (AuthError, VaultError):
        raise
    except Exception:  # noqa: BLE001 -- Auth exceptions may contain secrets; sanitize all.
        raise AuthError("remote_logout_failed") from None
    finally:
        if client is not None:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001, S110 -- Never log auth cleanup exceptions.
                pass
