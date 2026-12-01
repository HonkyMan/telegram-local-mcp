"""Short-lived, loopback-only UI for human Telegram setup and profile selection."""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import hmac
import json
import re
import secrets
import threading
from collections.abc import Awaitable, Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import Self, TypeVar

import qrcode
from qrcode.image.svg import SvgPathFillImage

_RESULT_SECONDS = 8
_REQUEST_BYTES = 32768
_FIELDS = {
    "profile": {"name": 96},
    "switch": {"name": 32},
    "app": {"api_id": 32, "api_hash": 64},
    "method": {"method": 4},
    "phone": {"phone": 96},
    "code": {"code": 64},
    "password": {"password": 4096},
    "retry": {"action": 5},
}
_ASSETS = {
    "/": ("text/html; charset=utf-8", "index.html"),
    "/setup.css": ("text/css; charset=utf-8", "setup.css"),
    "/setup.js": ("text/javascript; charset=utf-8", "setup.js"),
}
_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src data:; "
    "connect-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)
_T = TypeVar("_T")


class BrowserSetupError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class SetupBack(Exception):
    def __init__(self, target: str):
        self.target = target
        super().__init__(target)


class BrowserSetup:
    def __init__(self, open_url: Callable[[str], bool | None], *, timeout: float = 600):
        self._open_url = open_url
        self._timeout = timeout
        self._state = {"step": "progress", "revision": 0}
        self._answers: asyncio.Future[dict[str, str]] | None = None
        self._navigation: asyncio.Future[str] | None = None
        self._back_target: str | None = None
        self._auth_back: str | None = None
        self._timer: asyncio.Timeout | None = None
        self._closed = False

    async def __aenter__(self) -> Self:
        self._loop = asyncio.get_running_loop()
        self._token = secrets.token_urlsafe(32)
        self._cancelled = self._loop.create_future()
        self._acknowledged = self._loop.create_future()
        try:
            directory = files(__package__).joinpath("setup_view")
            assets = {
                path: (mime, directory.joinpath(name).read_bytes())
                for path, (mime, name) in _ASSETS.items()
            }
            self._listener = _SetupListener(self, assets)
        except OSError:
            raise BrowserSetupError("setup_listener_failed") from None
        thread = threading.Thread(
            target=self._listener.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True
        )
        try:
            thread.start()
        except RuntimeError:
            self._listener.server_close()
            raise BrowserSetupError("setup_listener_failed") from None
        try:
            if (
                await asyncio.to_thread(self._open_url, f"{self._listener.origin}/#{self._token}")
                is False
            ):
                raise BrowserSetupError("browser_open_failed")
        except BaseException as exc:
            await self._close()
            if isinstance(exc, Exception):
                raise BrowserSetupError("browser_open_failed") from None
            raise
        return self

    async def __aexit__(self, *_):
        await self._close()

    async def _close(self):
        self._closed = True
        self._set_step("closed")
        try:
            await asyncio.to_thread(self._listener.shutdown)
        finally:
            self._listener.server_close()

    def _set_step(self, step: str, *, back: str | None = None, **details):
        self._back_target = back
        self._state = {
            "step": step, "revision": self._state["revision"] + 1,
            "can_back": back is not None, **details,
        }

    def _touch(self):
        if self._timer is not None and not self._timer.expired():
            self._timer.reschedule(self._loop.time() + self._timeout)

    async def run(self, operation: Awaitable[_T]) -> _T:
        """Run the wizard until completion, cancellation, or inactivity."""
        task = asyncio.ensure_future(operation)
        timeout = self._timer = asyncio.timeout(self._timeout)
        try:
            async with timeout:
                done, _ = await asyncio.wait(
                    (task, self._cancelled), return_when=asyncio.FIRST_COMPLETED
                )
                if task in done:
                    return task.result()
                raise BrowserSetupError("setup_cancelled")
        except TimeoutError:
            if timeout.expired():
                raise BrowserSetupError("setup_timed_out") from None
            raise
        finally:
            self._timer = None
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def prompt(
        self,
        step: str,
        *,
        retry: bool = False,
        back: str | None = None,
        error: str | None = None,
        profiles: tuple[str, ...] = (),
        active: str | None = None,
    ) -> dict[str, str]:
        """Display one form and wait for a single validated submission."""
        if step not in _FIELDS or self._answers is not None:
            raise BrowserSetupError("invalid_setup_step")
        details = {"profiles": list(profiles), "active": active} if step == "switch" else {}
        self._set_step(step, back=back or self._auth_back, retry=retry, error=error, **details)
        self._answers = self._loop.create_future()
        try:
            return await self._answers
        finally:
            self._answers = None

    async def run_auth(self, operation: Awaitable[_T], *, back: str) -> _T:
        """Abandon the current Telegram login and clean up before going back."""
        navigation = self._navigation = self._loop.create_future()
        self._auth_back = back
        self.show_progress()
        task = asyncio.ensure_future(operation)
        try:
            await asyncio.wait((task, navigation), return_when=asyncio.FIRST_COMPLETED)
            if navigation.done():
                raise SetupBack(navigation.result())
            return task.result()
        finally:
            self._auth_back = None
            self._navigation = None
            navigation.cancel()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def show_progress(self) -> None:
        self._set_step("progress", back=self._auth_back)

    def show_qr(self, url: str) -> None:
        if (
            not isinstance(url, str)
            or re.fullmatch(r"tg://login\?token=[A-Za-z0-9_-]{1,512}", url) is None
        ):
            raise BrowserSetupError("qr_token_invalid")
        image = qrcode.make(url, border=4, image_factory=SvgPathFillImage)
        encoded = base64.b64encode(image.to_string()).decode("ascii")
        self._set_step("qr", back=self._auth_back, image=f"data:image/svg+xml;base64,{encoded}")

    async def finish(self, profile: str, *, active: bool = True) -> None:
        self._set_step("complete", profile=profile, active=active)
        await self._wait_for_result()

    async def fail(self, code: str) -> None:
        # Only a fixed machine-readable error is consumed by the page. No exception
        # strings or user-entered form values are part of browser state.
        self._set_step("error", code=code)
        await self._wait_for_result()

    async def _wait_for_result(self):
        try:
            async with asyncio.timeout(_RESULT_SECONDS):
                await self._acknowledged
        except TimeoutError:
            pass

    async def _post(self, route, payload):
        # All transitions run on the CLI's asyncio thread. The HTTP handlers
        # never read or mutate an intermediate state from another thread.
        if self._closed:
            return 410, {}
        step = self._state["step"]
        if route == "/api/state" and payload == {}:
            return 200, self._state
        if route == "/api/cancel" and payload == {}:
            if step in {"complete", "error"}:
                return 409, {}
            if not self._cancelled.done():
                self._set_step("cancelled")
                self._cancelled.set_result(None)
            return 200, {}
        if route == "/api/done" and set(payload) == {"revision"}:
            if step not in {"complete", "error"} or not self._matches_revision(payload):
                return 409, {}
            if not self._acknowledged.done():
                self._acknowledged.set_result(None)
            return 200, {}
        if route == "/api/back" and set(payload) == {"revision"}:
            target = self._back_target
            if target is None or not self._matches_revision(payload):
                return 409, {}
            if self._navigation is not None and not self._navigation.done():
                self._navigation.set_result(target)
            elif self._answers is not None and not self._answers.done():
                self._answers.set_exception(SetupBack(target))
            else:
                return 409, {}
            self._set_step("progress")
            self._touch()
            return 200, {}
        if route == "/api/submit":
            if not self._matches_revision(payload) or self._answers is None or self._answers.done():
                return 409, {}
            values = payload.get("values")
            if set(payload) != {"revision", "values"} or not self._valid_answers(step, values):
                return 400, {}
            self._set_step("progress")
            self._answers.set_result(values)
            self._touch()
            return 200, {}
        return 404, {}

    def _matches_revision(self, payload):
        revision = payload.get("revision")
        return type(revision) is int and revision == self._state["revision"]

    def _valid_answers(self, step, values):
        if (
            step not in _FIELDS
            or not isinstance(values, dict)
            or values.keys() != _FIELDS[step].keys()
        ):
            return False
        if not all(
            isinstance(value, str) and 0 < len(value) <= _FIELDS[step][name]
            for name, value in values.items()
        ):
            return False
        if step == "method":
            return values["method"] in {"qr", "code"}
        if step == "retry":
            return values["action"] == "retry"
        if step == "switch":
            return values["name"] in self._state["profiles"]
        return True


class _SetupListener(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self, setup, assets):
        super().__init__(("127.0.0.1", 0), _SetupHandler)
        self.setup = setup
        self.assets = assets
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.host}"

    def handle_error(self, *_):
        # Stdlib would print a traceback that can include request data.
        pass


class _SetupHandler(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *_):
        pass

    def send_error(self, code, *_args, **_kwargs):
        self._reply(code)

    def _reply(self, status, body=b"", content_type="application/json; charset=utf-8"):
        self.send_response_only(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.end_headers()
        if body:
            try:
                self.wfile.write(body)
            except OSError:
                pass

    def _one(self, name):
        headers = self.headers.get_all(name, [])
        return headers[0] if len(headers) == 1 else None

    def do_GET(self):
        if self._one("Host") != self.server.host:
            self._reply(403)
        elif self.path not in self.server.assets:
            self._reply(404)
        else:
            mime, body = self.server.assets[self.path]
            self._reply(200, body, mime)

    def do_POST(self):
        setup = self.server.setup
        token = self._one("X-Setup-Token")
        if (
            self._one("Host") != self.server.host
            or self._one("Origin") != self.server.origin
            or self._one("Content-Type") != "application/json"
            or token is None
            or not token.isascii()
            or not hmac.compare_digest(token, setup._token)
        ):
            self._reply(403)
            return
        length = self._one("Content-Length")
        if (
            self.headers.get_all("Transfer-Encoding")
            or length is None
            or re.fullmatch(r"[0-9]{1,5}", length) is None
            or not 0 < int(length) <= _REQUEST_BYTES
        ):
            self._reply(400)
            return
        try:
            data = self.rfile.read(int(length))
            payload = json.loads(data.decode("utf-8")) if len(data) == int(length) else None
        except (OSError, ValueError, RecursionError):
            payload = None
        if not isinstance(payload, dict):
            self._reply(400)
            return
        result = asyncio.run_coroutine_threadsafe(setup._post(self.path, payload), setup._loop)
        try:
            status, response = result.result(timeout=3)
        except concurrent.futures.TimeoutError:
            result.cancel()
            self._reply(503)
            return
        self._reply(status, json.dumps(response, ensure_ascii=True).encode("ascii"))
