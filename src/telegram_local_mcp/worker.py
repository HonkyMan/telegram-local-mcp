"""One disposable process per credential-bearing MCP operation.

The parent owns the deadlines. A native call can block even Python's cancellation
machinery. Keep both the vault and the Telegram client on the same side of the
pipe so a session, application key or draft key never needs an IPC representation.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import threading
from contextlib import contextmanager, suppress

import anyio
from anyio.streams.buffered import BufferedByteReceiveStream

from .cache import CacheError, CacheManager
from .paths import PathError
from .profiles import ProfileError, Profiles
from .vault import VaultError

_READS_AND_DRAFTS = frozenset(
    {
        "list_chats",
        "find_chats",
        "history",
        "search",
        "unread",
        "unread_chat",
        "replies",
        "prepare_reply",
    }
)
_STORE_SECONDS = 8
_WORKER_SECONDS = 55  # Includes process startup, the vault, I/O and native preview rendering.
_SETUP_STORE_SECONDS = 60  # A person may need to approve access during enrollment.
_MAX_REQUEST = 128 * 1024
_MAX_RESPONSE = 16 * 1024 * 1024


def _worker_args():
    if getattr(sys, "frozen", False):
        return ["--mcp-worker"]
    return ["-I", "-m", "telegram_local_mcp.worker"]


def _invocation(profiles: Profiles):
    env = {**os.environ, "TG_LOCAL_STATE_DIR": os.fspath(profiles.root)}
    executable = sys.executable
    if sys.platform == "win32" and not getattr(sys, "frozen", False):
        # Match CPython's multiprocessing.popen_spawn_win32 (bpo-35797).
        # A venv's python.exe redirects to a grandchild, so killing that
        # launcher alone would leave the vault operation running.
        base = getattr(sys, "_base_executable", executable)
        if os.path.normcase(base) != os.path.normcase(executable):
            env["__PYVENV_LAUNCHER__"] = executable
            executable = base
    return [executable, *_worker_args()], env


async def run_worker(profiles: Profiles, operation: str, *args, opened=None) -> dict:
    """Run a single allowlisted operation. Never forward diagnostics into MCP."""
    request = json.dumps([operation, *args]).encode("ascii") + b"\n"
    if len(request) > _MAX_REQUEST:
        return {"ok": False, "error": "invalid_arguments"}
    in_store = False
    try:
        # The setup UI has its own inactivity timer after the window opens.
        budget = 15 if operation in ("verify", "setup") else _WORKER_SECONDS
        store_limit = _SETUP_STORE_SECONDS if operation == "setup" else _STORE_SECONDS
        command, env = _invocation(profiles)
        async with await anyio.open_process(command, env=env, stderr=subprocess.DEVNULL) as child:
            try:
                assert child.stdout is not None and child.stdin is not None
                replies = BufferedByteReceiveStream(child.stdout)
                with anyio.fail_after(budget) as overall:
                    await child.stdin.send(f"{child.pid}\n".encode("ascii") + request)
                    while True:
                        with anyio.fail_after(store_limit if in_store else None):
                            line = await replies.receive_until(b"\n", _MAX_RESPONSE)
                        if line == b"store":
                            in_store = True
                        elif line == b"resume":
                            in_store = False
                        elif line == b"opened" and operation == "setup" and opened is not None:
                            overall.deadline = float("inf")
                            opened()
                        else:
                            result = json.loads(line)
                            if type(result) is not dict or type(result.get("ok")) is not bool:
                                raise ValueError()
                            if await child.wait() != 0:
                                raise ValueError()
                            return result
            finally:
                # AnyIO closes the pipes and reaps the process, including on MCP cancellation.
                if child.returncode is None:
                    with suppress(ProcessLookupError):
                        child.kill()
    except TimeoutError:
        code = (
            "credential_store_timeout" if in_store or operation == "verify" else "operation_timeout"
        )
    except (
        OSError,
        ValueError,
        anyio.BrokenResourceError,
        anyio.IncompleteRead,
        anyio.DelimiterNotFound,
    ):
        code = "operation_failed"
    return {"ok": False, "error": code}


def _emit(line: bytes):
    sys.stdout.buffer.write(line + b"\n")
    sys.stdout.buffer.flush()


@contextmanager
def _credential_access():
    _emit(b"store")
    try:
        yield
    finally:
        _emit(b"resume")


def _cache_call(manager, operation, args):
    from .adapter import TelegramError
    from .service import Service

    try:
        if operation == "cache_status":
            chat, largest = args
            if chat is not None:
                Service._chat(chat)
            Service._int(largest, 0, 20, "invalid_limit")
            return manager.status(chat, largest)
        if operation == "cache_clear":
            chat, age, cache_id, confirmed = args
            if confirmed is not True:
                raise CacheError("cache_confirmation_required")
            if chat is not None:
                Service._chat(chat)
            Service._int(age, 0, 3650, "invalid_age")
            if cache_id is not None and not re.fullmatch(r"[a-f0-9]{32}", cache_id):
                raise CacheError("invalid_cache_id")
            return manager.clear(chat, age, cache_id)
        if operation == "cache_configure":
            enabled, capacity, limit, days, confirmed = args
            if confirmed is not True:
                raise CacheError("cache_confirmation_required")
            values = {
                "enabled": enabled,
                "max_size_mb": capacity,
                "max_file_mb": limit,
                "retention_days": days,
            }
            return manager.configure(**{k: v for k, v in values.items() if v is not None})
        if operation == "release_attachment":
            lease, owner = args
            if not re.fullmatch(r"[a-f0-9]{32}", lease):
                raise CacheError("invalid_lease_id")
            return manager.release(lease, owner)
        raise CacheError("invalid_arguments")
    except TelegramError as exc:
        raise CacheError(exc.code) from None


async def execute(profiles, operation, *args):
    try:
        return await _execute(profiles, operation, *args)
    except CacheError as exc:
        return {"ok": False, "error": exc.code}
    except sqlite3.DatabaseError:
        return {"ok": False, "error": "cache_index_unavailable"}
    except OSError:
        return {"ok": False, "error": "local_state_unavailable"}


async def _execute(profiles, operation, *args):
    """Only model-safe results can leave the worker. No generic RPC or send."""
    from .service import Service

    if operation == "setup" and len(args) == 1 and args[0] in ("setup", "add", "switch"):
        from .browser_setup import BrowserSetupError
        from .profile_flow import browser_setup

        try:
            await browser_setup(profiles, args[0], opened=lambda: _emit(b"opened"))
        except BrowserSetupError as exc:
            return {"ok": False, "error": exc.code}
        return {"ok": True}

    if operation == "sweep_cache":
        reconcile, owner = args
        deadline = CacheManager(profiles.root, profiles.root).sweep(
            reconcile=reconcile, owner=owner
        )
        return {"ok": True, "next_expiry": deadline}

    with profiles.lease() as active:
        if operation == "get_attachment" or operation in (
            "cache_status",
            "cache_clear",
            "cache_configure",
            "release_attachment",
        ):
            manager = CacheManager(profiles.root, active.root)
            if operation == "get_attachment":
                return await Service(active.vault, None, active.root).get_attachment(manager, *args)
            return {"ok": True, "data": _cache_call(manager, operation, args)}
        if operation == "verify" and not args:
            if active.name is None:
                return {"ok": True, "backend": "not_checked", "present": False}
            return {
                "ok": True,
                "backend": active.vault.backend_name(),
                "present": active.vault.load() is not None,
            }
        if operation not in _READS_AND_DRAFTS:
            return {"ok": False, "error": "invalid_arguments"}
        service = Service(active.vault, None, active.root)
        return await getattr(service, operation)(*args)


def _exit_on_parent_close(fd):
    # The supervisor keeps its write end open until we exit. Use the raw
    # descriptor so a blocked daemon never owns a buffered stream at shutdown.
    try:
        os.read(fd, 1)
    finally:
        os._exit(1)


def main():
    logging.disable(logging.CRITICAL)
    try:
        # Refuse to touch the vault unless the supervisor can kill us directly.
        if sys.stdin.buffer.readline(32) != f"{os.getpid()}\n".encode("ascii"):
            return 1
        request = sys.stdin.buffer.readline(_MAX_REQUEST + 1)
        if len(request) > _MAX_REQUEST or not request.endswith(b"\n"):
            return 1
        args = json.loads(request)
        if type(args) is not list or not args or type(args[0]) is not str:
            return 1
        threading.Thread(
            target=_exit_on_parent_close,
            args=(sys.stdin.fileno(),),
            daemon=True,
        ).start()
        profiles = Profiles(credential_access=_credential_access)
        result = asyncio.run(execute(profiles, *args))
    except (ProfileError, PathError) as exc:
        result = {"ok": False, "error": exc.code}
    except VaultError:
        result = {"ok": False, "error": "credential_store_unavailable"}
    except (TypeError, ValueError):
        return 1
    _emit(json.dumps(result).encode("ascii"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
