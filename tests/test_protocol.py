import asyncio
import json
import sys

import pytest
from mcp import Client, StdioServerParameters


@pytest.mark.parametrize(("mode", "version"), [("auto", "2026-07-28"), ("legacy", "2025-11-25")])
async def test_real_stdio_handshake_and_auth_free_status(tmp_path, mode, version):
    tmp_path.chmod(0o700)
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "telegram_local_mcp.cli", "serve"],
        env={
            "TG_LOCAL_STATE_DIR": str(tmp_path),
            "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
        },
    )
    async with Client(params, mode=mode) as client:
        assert client.protocol_version == version
        tools = (await client.list_tools()).tools
        names = {tool.name for tool in tools}
        assert {
            "telegram_status",
            "telegram_open_setup",
            "telegram_search",
            "telegram_unread",
            "telegram_prepare_reply",
        } <= names
        assert not names & {"login", "send_message", "execute", "export_session", "approve"}
        # Multiple chats can have requests in flight on the same stdio connection.
        status_result, chats_result = await asyncio.gather(
            client.call_tool("telegram_status", {}),
            client.call_tool("telegram_list_chats", {"limit": 10}),
        )
        status = json.loads(" ".join(p.text for p in status_result.content if p.type == "text"))
        assert status["initialized"] is False
        assert status["credential_store"] == "unavailable"
        assert status["network_checked"] is False
        text = " ".join(part.text for part in chats_result.content if part.type == "text")
        assert "credential_store_unavailable" in text


async def test_mcp_can_request_a_local_window_but_cannot_select_an_account(monkeypatch):
    from telegram_local_mcp import server

    requests = []

    async def launch(action):
        requests.append(action)
        return {"ok": True, "opened": True}

    monkeypatch.setattr(server, "BrowserLauncher", lambda *_: launch)
    app = server.build_server()
    result = await app.call_tool("telegram_open_setup", {"action": "switch"})
    assert json.loads(result.content[0].text) == {"ok": True, "opened": True}
    assert requests == ["switch"]
    tool = next(tool for tool in await app.list_tools() if tool.name == "telegram_open_setup")
    assert set(tool.input_schema["properties"]) == {"action"}


async def test_native_status_reports_current_standalone_cli(monkeypatch, tmp_path):
    from telegram_local_mcp.service import Service

    binary = str(tmp_path / "cache with spaces" / "telegram-local")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", binary)
    status = await Service(None, None, tmp_path).status()
    assert status["local_cli"] == binary
    assert status["send_policy"] == "local_terminal_approval"
