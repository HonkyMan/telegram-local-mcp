"""Human profile enrollment and selection via the local browser or terminal."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
from collections.abc import Callable

from .auth import AuthError, authenticate, normalize_phone, parse_application, terminal_authenticate
from .browser_setup import BrowserSetup, BrowserSetupError, SetupBack
from .paths import PathError, advisory_lock
from .profiles import ProfileError, Profiles
from .vault import Credentials, VaultError


def _browser_open(url: str) -> None:
    if sys.platform == "win32":
        try:
            os.startfile(url)
        except (OSError, NotImplementedError):
            raise BrowserSetupError("browser_open_failed") from None
        return
    launcher = "/usr/bin/open" if sys.platform == "darwin" else shutil.which("xdg-open")
    if launcher is None:
        raise BrowserSetupError("browser_open_failed")
    try:
        subprocess.run(
            [launcher, url],
            check=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        raise BrowserSetupError("browser_open_failed") from None


async def _publish(profiles: Profiles, name: str, credentials: Credentials) -> bool:
    # An ordinary read can acquire a shared lease while the user scans the QR.
    # Wait for it off the critical path so the new authorization can be saved.
    try:
        async with asyncio.timeout(46):
            while True:
                try:
                    return profiles.add(name, credentials)
                except ProfileError as exc:
                    if exc.code != "profile_busy":
                        raise
                    await asyncio.sleep(0.25)
    except TimeoutError:
        raise ProfileError("profile_busy") from None


async def terminal_enroll(profiles: Profiles, name: str, method: str) -> None:
    with advisory_lock(profiles.root / "setup.lock", blocking=False):
        profiles.check_add(name)
        credentials = await terminal_authenticate(method, profiles.application())
        await _publish(profiles, name, credentials)


async def _browser_flow(profiles: Profiles, ui: BrowserSetup, action: str) -> tuple[str, bool]:
    while True:
        try:
            names = profiles.names()
            saved_application = None if action == "switch" else profiles.application()
            selected = None
            if action == "switch" and names:
                with profiles.lease() as current:
                    selected = current.name
            break
        except (ProfileError, VaultError, PathError) as exc:
            await ui.prompt("retry", error=exc.code)

    if action == "switch":
        if not names:
            raise ProfileError("no_profiles")
        error = None
        while True:
            choice = await ui.prompt("switch", profiles=tuple(names), active=selected, error=error)
            try:
                profiles.select(choice["name"])
                return choice["name"], True
            except (ProfileError, VaultError, PathError) as exc:
                error = exc.code
    if action == "setup" and names:
        raise AuthError("already_authenticated")

    return await _browser_enroll(profiles, ui, saved_application)


async def _browser_enroll(
    profiles: Profiles, ui: BrowserSetup, saved_application: tuple[int, str] | None
) -> tuple[str, bool]:
    application = saved_application
    method_back = "app" if application is None else "profile"
    step = "profile"
    error = None
    phone = None
    while True:
        try:
            if step == "profile":
                name = (await ui.prompt("profile", error=error))["name"].strip()
                profiles.check_add(name)
                step = "app" if saved_application is None else "method"
            elif step == "app":
                form = await ui.prompt("app", back="profile", error=error)
                application = parse_application(form["api_id"].strip(), form["api_hash"].strip())
                step = "method"
            elif step == "method":
                method = (await ui.prompt("method", back=method_back, error=error))["method"]
                step = "phone" if method == "code" else "auth"
            elif step == "phone":
                form = await ui.prompt("phone", back="method", error=error)
                phone = normalize_phone(form["phone"])
                step = "auth"
            else:
                credentials = await ui.run_auth(
                    authenticate(application, method=method, phone=phone, ui=ui),
                    back="phone" if method == "code" else "method",
                )
                break
        except SetupBack as exc:
            step, error = exc.target, None
            continue
        except (AuthError, ProfileError, VaultError, PathError) as exc:
            error = exc.code
            if step == "phone" and error == "invalid_login_input":
                error = "invalid_phone_number"
            elif step == "auth":
                step = _login_recovery_step(error, method, saved_application is None)
            continue
        error = None

    ui.show_progress()
    while True:
        try:
            return name, await _publish(profiles, name, credentials)
        except (ProfileError, VaultError, PathError) as exc:
            await ui.prompt("retry", error=exc.code)


def _login_recovery_step(error: str, method: str, can_edit_app: bool) -> str:
    if error == "invalid_telegram_application" and can_edit_app:
        return "app"
    if method == "code" and error in {
        "invalid_phone_number", "phone_number_banned", "login_code_expired",
    }:
        return "phone"
    return "method"


async def browser_setup(
    profiles: Profiles, action: str, *, opened: Callable[[], None] | None = None
) -> None:
    with advisory_lock(profiles.root / "setup.lock", blocking=False):
        async with BrowserSetup(_browser_open) as ui:
            if opened is not None:
                opened()
            try:
                name, active = await ui.run(_browser_flow(profiles, ui, action))
            except BrowserSetupError as exc:
                if exc.code == "setup_timed_out":
                    await ui.fail(exc.code)
                raise
            except (AuthError, ProfileError, VaultError, PathError) as exc:
                await ui.fail(exc.code)
                raise
            await ui.finish(name, active=active)


class BrowserLauncher:
    """Keep setup running locally after the MCP launcher returns a fixed status."""

    def __init__(self, profiles: Profiles):
        self.profiles = profiles
        self._task: asyncio.Task | None = None

    async def __call__(self, action: str) -> dict:
        if self._task is not None and not self._task.done():
            return {"ok": False, "error": "setup_already_open"}
        ready = asyncio.get_running_loop().create_future()

        def opened():
            if not ready.done():
                ready.set_result({"ok": True, "opened": True})

        async def run():
            error = "setup_failed"
            try:
                await browser_setup(self.profiles, action, opened=opened)
            except (AuthError, ProfileError, VaultError, PathError, BrowserSetupError) as exc:
                error = exc.code
            except Exception:  # noqa: BLE001 -- Never put browser or auth details in MCP.
                error = "setup_failed"
            finally:
                if not ready.done():
                    ready.set_result({"ok": False, "error": error})

        self._task = asyncio.create_task(run())
        return await ready
