"""Use real pipes and an intentionally unresponsive, synthetic keyring."""

import asyncio
import json
import os
import subprocess
import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from telegram_local_mcp import worker
from telegram_local_mcp.profiles import Profiles

# Inject only into child interpreters owned by the test. No test hooks or secrets
# in the production protocol, no reads of the account running the tests.
_BACKEND = """
import os, sys, threading
from pathlib import Path
from telegram_local_mcp import vault, worker

def stall_once():
    try:
        with Path(os.environ["TEST_MARKER"]).open("x") as handle:
            handle.write(str(os.getpid()))
    except FileExistsError:
        return
    threading.Event().wait(90)

class Backend:
    def get_password(self, service, name):
        if os.environ.get("TEST_DRAFT") and name.startswith("credentials-"):
            return '{"api_id":123,"api_hash":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","session":"TEST"}'
        stall_once()
        return None

def discover():
    if os.environ.get("TEST_DISCOVERY") == "1":
        stall_once()
    return Backend()

vault.keyring.get_keyring = discover
vault._native_backend_types = lambda: (Backend,)
if os.environ.get("TEST_DRAFT"):
    from telegram_local_mcp import adapter
    async def chat_info(self, chat_id):
        return {"title": "Synthetic chat"}
    adapter.TelegramAdapter.chat_info = chat_info
if os.environ.get("TEST_SETUP"):
    from telegram_local_mcp import profile_flow
    profile_flow._browser_open = lambda url: None
raise SystemExit(worker.main())
"""


async def wait_for_call(marker):
    async with asyncio.timeout(15):
        while not marker.is_file() or not marker.stat().st_size:
            await asyncio.sleep(0.01)


def check_reaped(marker, state):
    if os.name == "posix":
        with pytest.raises(ProcessLookupError):
            os.kill(int(marker.read_text()), 0)
    # Windows releases the file lock when the worker process exits too.
    with Profiles(state).lease(exclusive=True):
        pass


@pytest.mark.parametrize("discovery", [False, True])
async def test_stdio_remains_live_during_store_hang_and_recovers(tmp_path, discovery):
    state, marker = tmp_path / "state", tmp_path / "started"
    script = f"""
import sys
from telegram_local_mcp import server, worker
worker._STORE_SECONDS = 1.5
worker._command = lambda: [sys.executable, "-I", "-c", {_BACKEND!r}]
server.serve()
"""
    params = StdioServerParameters(
        command=sys.executable, args=["-I", "-c", script],
        env={
            "TG_LOCAL_STATE_DIR": str(state), "TEST_MARKER": str(marker),
            "TEST_DISCOVERY": str(int(discovery)),
            "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
        },
    )
    async with (
        stdio_client(params) as (read, write),
        ClientSession(read, write) as client,
    ):
        await client.initialize()

        async def call(tool, **args):
            result = await client.call_tool("telegram_" + tool, args)
            assert not result.isError
            return json.loads(result.content[0].text)

        assert (await call("status"))["credential_check"] == "not_checked"
        assert not marker.exists()
        pending = asyncio.create_task(call("status", verify_credentials=True))
        await wait_for_call(marker)
        async with asyncio.timeout(1):
            await client.send_ping()
            assert (await call("preferences"))["ok"]
            assert (await call("status"))["credential_check"] == "not_checked"
            assert (await call("status", verify_credentials=True))["credential_check"] == "busy"
            assert not pending.done()
        async with asyncio.timeout(5):
            status = await pending
        assert status["credential_check"] == "timeout"
        assert status["initialized"] is None and not status["network_checked"]
        check_reaped(marker, state)
        recovered = await call("status", verify_credentials=True)
        assert recovered["initialized"] is False
        assert recovered["credential_check"] == "missing"
        assert (await call("list_chats"))["error"] == "not_initialized"


@pytest.fixture
def blocked(monkeypatch, tmp_path):
    state, marker = tmp_path / "state", tmp_path / "started"
    monkeypatch.setenv("TG_LOCAL_STATE_DIR", str(state))
    monkeypatch.setenv("TEST_MARKER", str(marker))
    monkeypatch.setattr(worker, "_command", lambda: [sys.executable, "-I", "-c", _BACKEND])
    return state, marker


async def test_cancel_stalled_read_reaps_worker_and_releases_selection(blocked):
    state, marker = blocked
    task = asyncio.create_task(worker.run_worker(Profiles(), "list_chats", 1, 0))
    await wait_for_call(marker)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    check_reaped(marker, state)
    result = await worker.run_worker(Profiles(), "list_chats", 1, 0)
    assert result == {"ok": False, "error": "not_initialized"}


async def test_store_timeout_returns_fixed_error_and_allows_retry(blocked, monkeypatch):
    state, marker = blocked
    monkeypatch.setenv("TEST_DRAFT", "1")
    monkeypatch.setattr(worker, "_STORE_SECONDS", 0.3)
    result = await worker.run_worker(Profiles(), "prepare_reply", "1", "test draft", None)
    assert result == {"ok": False, "error": "credential_store_timeout"}
    check_reaped(marker, state)
    assert not (state / "outbox").exists()
    assert (await worker.run_worker(Profiles(), "verify"))["present"] is True


async def test_setup_store_deadline_survives_window_open_and_releases_setup_lock(
    blocked, monkeypatch
):
    from telegram_local_mcp.paths import advisory_lock

    state, marker = blocked
    monkeypatch.setenv("TEST_SETUP", "1")
    monkeypatch.setattr(worker, "_SETUP_STORE_SECONDS", 0.5)
    opened = asyncio.Event()
    result = await asyncio.wait_for(
        worker.run_worker(Profiles(), "setup", "setup", opened=opened.set), timeout=15
    )
    assert opened.is_set()
    assert result == {"ok": False, "error": "credential_store_timeout"}
    check_reaped(marker, state)
    with advisory_lock(state / "setup.lock", blocking=False):
        pass


def test_parent_pipe_close_stops_a_blocked_worker(blocked):
    state, marker = blocked
    with subprocess.Popen(worker._command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            proc.stdin.write(b'["verify"]\n')
            proc.stdin.flush()
            asyncio.run(wait_for_call(marker))
            proc.stdin.close()
            assert proc.wait(timeout=5) != 0
            check_reaped(marker, state)
        finally:
            if proc.poll() is None:
                proc.kill()


async def test_worker_rejects_non_mcp_operations_and_never_relays_stderr(tmp_path, monkeypatch):
    monkeypatch.setenv("TG_LOCAL_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.fail.Keyring")
    for operation in ("approve", "send_approved", "load", "delete", "__getattribute__"):
        result = await worker.execute(Profiles(), operation)
        assert result == {"ok": False, "error": "invalid_arguments"}
    script = 'import sys; sys.stdin.readline(); sys.exit("PRIVATE_BACKEND_ERROR")'
    monkeypatch.setattr(worker, "_command", lambda: [sys.executable, "-I", "-c", script])
    assert await worker.run_worker(Profiles(), "verify") == {"ok": False, "error": "operation_failed"}
