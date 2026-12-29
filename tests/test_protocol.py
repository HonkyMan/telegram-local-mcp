import json
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def test_real_stdio_handshake_and_auth_free_status(tmp_path):
    tmp_path.chmod(0o700)
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "telegram_local_mcp.cli", "serve"],
        env={
            "TG_LOCAL_STATE_DIR": str(tmp_path),
            "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
        },
    )
    async with (
        stdio_client(params) as (read, write),
        ClientSession(read, write) as client,
    ):
        await client.initialize()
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
        result = await client.call_tool("telegram_status", {})
        text = " ".join(part.text for part in result.content if part.type == "text")
        status = json.loads(text)
        # A missing registry can also mean a pre-profile installation.
        assert status["initialized"] is None
        assert status["credential_store"] == status["credential_check"] == "not_checked"
        result = await client.call_tool("telegram_status", {"verify_credentials": True})
        verified = json.loads(result.content[0].text)
        assert verified["initialized"] is None
        assert verified["credential_store"] == verified["credential_check"] == "unavailable"
        result = await client.call_tool("telegram_list_chats", {"limit": 10})
        text = " ".join(part.text for part in result.content if part.type == "text")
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
    assert json.loads(result[0].text) == {"ok": True, "opened": True}
    assert requests == ["switch"]
    tool = next(tool for tool in await app.list_tools() if tool.name == "telegram_open_setup")
    assert set(tool.inputSchema["properties"]) == {"action"}


async def test_native_status_reports_current_standalone_cli(monkeypatch, tmp_path):
    from telegram_local_mcp.service import Service

    binary = str(tmp_path / "cache with spaces" / "telegram-local")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", binary)
    status = await Service(None, None, tmp_path).status()
    assert status["local_cli"] == binary
    assert status["send_policy"] == "local_terminal_approval"


async def test_default_status_never_discovers_a_backend(monkeypatch, tmp_path):
    from telegram_local_mcp import server, vault

    calls = []
    monkeypatch.setattr(vault.keyring, "get_keyring", lambda: calls.append("discovery"))
    monkeypatch.setenv("TG_LOCAL_STATE_DIR", str(tmp_path / "state"))
    app = server.build_server()
    result = await app.call_tool("telegram_status", {})
    assert not calls
    status = json.loads(result[0].text)
    assert status["initialized"] is None
    assert status["network_checked"] is False
    assert status["credential_check"] == "not_checked"
