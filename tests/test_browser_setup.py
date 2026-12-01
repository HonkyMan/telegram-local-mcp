import asyncio
import base64
import json
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import pytest
from telethon.errors import (
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    SessionPasswordNeededError,
    SrpIdInvalidError,
)
from test_auth import FakeClient

from telegram_local_mcp import auth, profile_flow
from telegram_local_mcp.browser_setup import BrowserSetup, BrowserSetupError
from telegram_local_mcp.vault import VaultError


def _request(url, path, data=None, headers=None):
    request = Request(url + path, data=data, headers=headers or {})
    try:
        response = urlopen(request, timeout=3)
    except HTTPError as exc:
        response = exc
    with response:
        return response.status, response.headers, response.read()


class Browser:
    def __init__(self, launch_url):
        url = urlsplit(launch_url)
        self.origin = f"{url.scheme}://{url.netloc}"
        self.headers = {
            "Origin": self.origin,
            "X-Setup-Token": url.fragment,
            "Content-Type": "application/json",
        }

    async def post(self, route, payload=None, **headers):
        return await asyncio.to_thread(
            _request,
            self.origin,
            "/api/" + route,
            json.dumps(payload or {}).encode(),
            self.headers | headers,
        )

    async def state(self):
        status, _, body = await self.post("state")
        assert status == 200
        return json.loads(body)

    async def step(self, expected):
        async with asyncio.timeout(3):
            while True:
                state = await self.state()
                if state["step"] == expected:
                    return state
                await asyncio.sleep(0.01)

    async def submit(self, expected, **values):
        state = await self.step(expected)
        assert (await self.post("submit", {"revision": state["revision"], "values": values}))[0] == 200

    async def back(self, expected):
        state = await self.step(expected)
        assert state["can_back"]
        assert (await self.post("back", {"revision": state["revision"]}))[0] == 200
        assert (await self.post("back", {"revision": state["revision"]}))[0] == 409


@pytest.fixture
async def setup():
    launched = []
    async with BrowserSetup(launched.append, timeout=8) as ui:
        yield ui, Browser(launched[0])


async def test_browser_setup_page_is_private_and_assets_are_local(setup):
    _, browser = setup
    status, headers, body = await asyncio.to_thread(_request, browser.origin, "/")
    assert status == 200
    assert headers["Cache-Control"] == "no-store"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert browser.headers["X-Setup-Token"].encode() not in body
    assert b"/setup.js" in body and b"/setup.css" in body
    for asset, mime in (("/setup.js", "text/javascript"), ("/setup.css", "text/css")):
        status, headers, body = await asyncio.to_thread(_request, browser.origin, asset)
        assert status == 200 and headers["Content-Type"].startswith(mime) and body


@pytest.mark.parametrize(
    ("header", "value"),
    [
        ("Host", "localhost:12"),
        ("Origin", "http://attacker.invalid"),
        ("Origin", "null"),
        ("X-Setup-Token", "invalid"),
        ("Content-Type", "text/plain"),
    ],
)
async def test_browser_api_rejects_untrusted_requests(setup, header, value):
    ui, browser = setup
    ui.show_qr("tg://login?token=synthetic-token")
    status, headers, body = await browser.post("state", **{header: value})
    assert status == 403
    assert headers["Access-Control-Allow-Origin"] is None
    assert b"image" not in body


async def test_stale_form_cannot_submit_to_the_next_step(setup):
    ui, browser = setup
    first = asyncio.create_task(ui.prompt("code"))
    await asyncio.sleep(0)
    state = await browser.state()
    assert state["step"] == "code"
    payload = {"revision": state["revision"], "values": {"code": "12345"}}
    assert (await browser.post("submit", payload))[0] == 200
    assert await first == {"code": "12345"}
    second = asyncio.create_task(ui.prompt("code", retry=True))
    await asyncio.sleep(0)
    assert (await browser.post("submit", payload))[0] == 409
    state = await browser.state()
    assert state["retry"] is True and "12345" not in str(state)
    payload = {"revision": state["revision"], "values": {"code": "54321"}}
    assert (await browser.post("submit", payload))[0] == 200
    assert await second == {"code": "54321"}


async def test_qr_is_available_as_an_image_only_and_is_cleared_on_progress(setup):
    ui, browser = setup
    ui.show_qr("tg://login?token=synthetic-token")
    state = await browser.state()
    assert state["step"] == "qr"
    prefix, encoded = state["image"].split(",", 1)
    image = base64.b64decode(encoded)
    assert prefix == "data:image/svg+xml;base64"
    assert b"<svg" in image and b"synthetic-token" not in image
    ui.show_progress()
    assert (await browser.state())["step"] == "progress"
    assert "image" not in await browser.state()


async def test_browser_cancellation_interrupts_operation(setup):
    ui, browser = setup
    stopped = asyncio.Event()

    async def login():
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    task = asyncio.create_task(ui.run(login()))
    assert (await browser.post("cancel"))[0] == 200
    with pytest.raises(BrowserSetupError, match="setup_cancelled"):
        await task
    assert stopped.is_set()


async def test_switch_only_allows_profiles_shown_to_the_user(setup):
    ui, browser = setup
    choice = asyncio.create_task(ui.prompt("switch", profiles=("personal", "work"), active="work"))
    await asyncio.sleep(0)
    state = await browser.state()
    assert state["profiles"] == ["personal", "work"] and state["active"] == "work"
    payload = {"revision": state["revision"], "values": {"name": "hidden"}}
    assert (await browser.post("submit", payload))[0] == 400
    payload["values"]["name"] = "personal"
    assert (await browser.post("submit", payload))[0] == 200
    assert await choice == {"name": "personal"}


async def test_completion_drops_form_data_and_can_be_acknowledged(setup):
    ui, browser = setup
    finished = asyncio.create_task(ui.finish("work", active=True))
    await asyncio.sleep(0)
    state = await browser.state()
    assert state["step"] == "complete" and state["profile"] == "work" and state["active"] is True
    assert (await browser.post("done", {"revision": state["revision"]}))[0] == 200
    await asyncio.wait_for(finished, 1)


async def test_setup_timeout_cancels_inflight_work():
    async with BrowserSetup(lambda _: None, timeout=0.1) as ui:
        with pytest.raises(BrowserSetupError, match="setup_timed_out"):
            await ui.run(asyncio.sleep(10))


class WizardProfiles:
    def __init__(self, root):
        self.root = root
        self.saved = []
        self.save_error = None

    def names(self):
        return [name for name, _ in self.saved]

    def check_add(self, name):
        pass

    def application(self):
        return None

    def add(self, name, credentials):
        if self.save_error:
            error, self.save_error = self.save_error, None
            raise error
        self.saved.append((name, credentials))
        return True


@pytest.fixture
async def wizard(tmp_path, monkeypatch):
    launch = asyncio.Event()
    profiles = WizardProfiles(tmp_path)
    locations = []
    loop = asyncio.get_running_loop()

    def open_browser(location):
        locations.append(location)
        loop.call_soon_threadsafe(launch.set)

    monkeypatch.setattr(profile_flow, "_browser_open", open_browser)
    task = asyncio.create_task(profile_flow.browser_setup(profiles, "setup"))
    await asyncio.wait_for(launch.wait(), 2)
    try:
        yield profiles, Browser(locations[0]), task
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def choose_method(browser):
    await browser.submit("profile", name="work")
    await browser.submit("app", api_id="12345", api_hash="a" * 32)


async def test_phone_back_expiry_and_storage_failure_keep_same_listener(wizard, monkeypatch):
    profiles, browser, task = wizard
    expired = FakeClient(code_errors=[PhoneCodeExpiredError(None)])
    current = FakeClient(code_errors=[SessionPasswordNeededError(None)])
    clients = iter([expired, current])
    monkeypatch.setattr(auth, "_client", lambda *_, **__: next(clients))
    profiles.save_error = VaultError("credential_backend_unavailable")

    await choose_method(browser)
    await browser.back("method")
    await browser.submit("app", api_id="12345", api_hash="a" * 32)
    await browser.submit("method", method="code")
    await browser.submit("phone", phone="+7 (999) 050 50-30")
    await browser.submit("code", code="０１２-３４")
    assert (await browser.step("phone"))["error"] == "login_code_expired"
    assert expired.disconnected and not task.done()
    assert expired.code_requests == ["+79990505030"]
    assert expired.code_attempts == [
        {"phone": "+79990505030", "code": "01234", "phone_code_hash": "phone-code-hash"}
    ]

    await browser.submit("phone", phone="tel:00 7\u202f999\u00a0050.50–30")
    await browser.submit("code", code="12345")
    password = '  Тест+🔐&"  '
    await browser.submit("password", password=password)
    assert (await browser.step("retry"))["error"] == "credential_backend_unavailable"
    assert current.password_attempts == [password] and not task.done()
    assert profiles.saved == []
    await browser.submit("retry", action="retry")
    result = await browser.step("complete")
    assert (await browser.post("done", {"revision": result["revision"]}))[0] == 200
    await asyncio.wait_for(task, 2)
    assert [name for name, _ in profiles.saved] == ["work"]


async def test_qr_back_cancels_previous_client_and_password_attempts_are_recoverable(
    wizard, monkeypatch
):
    _, browser, task = wizard
    scan = asyncio.Event()
    stopped = asyncio.Event()

    async def wait(*, timeout):
        try:
            await scan.wait()
            raise SessionPasswordNeededError(None)
        finally:
            stopped.set()

    async def fresh_qr():
        return SimpleNamespace(url="tg://login?token=synthetic-token", wait=wait)

    abandoned = FakeClient()
    current = FakeClient(password_errors=[
        PasswordHashInvalidError(None), PasswordHashInvalidError(None),
        PasswordHashInvalidError(None), SrpIdInvalidError(None),
    ])
    abandoned.qr_login = current.qr_login = fresh_qr
    clients = iter([abandoned, current])
    monkeypatch.setattr(auth, "_client", lambda *_, **__: next(clients))
    await choose_method(browser)
    await browser.submit("method", method="qr")
    await browser.back("qr")
    await browser.step("method")
    assert stopped.is_set() and abandoned.disconnected
    await browser.submit("method", method="qr")
    await browser.step("qr")
    scan.set()
    for _ in range(3):
        await browser.submit("password", password="incorrect")
    await browser.submit("password", password='  正确🔐&"  ')
    result = await browser.step("complete")
    assert (await browser.post("done", {"revision": result["revision"]}))[0] == 200
    await asyncio.wait_for(task, 2)
    assert current.password_attempts == ["incorrect"] * 3 + ['  正确🔐&"  '] * 2
