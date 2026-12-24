import asyncio
import json
from types import SimpleNamespace

import pytest
from telethon.crypto import AuthKey
from telethon.sessions import StringSession
from test_vault import MemoryBackend

from telegram_local_mcp import adapter, vault
from telegram_local_mcp.outbox import Outbox, OutboxError
from telegram_local_mcp.profiles import ProfileError, Profiles
from telegram_local_mcp.server import build_server
from telegram_local_mcp.vault import Credentials


def credentials(marker):
    session = StringSession()
    session.set_dc(2, "192.0.2.1", 443)
    session.auth_key = AuthKey(bytes([marker]) * 256)
    return Credentials(12345, "a" * 32, session.save())


@pytest.fixture
def profiles(monkeypatch, tmp_path):
    backend = MemoryBackend()
    monkeypatch.setattr(vault, "_native_backend_types", lambda: (MemoryBackend,))
    monkeypatch.setattr(vault.keyring, "get_keyring", lambda: backend)
    registry = Profiles(tmp_path / "state")
    registry.add("work", credentials(1))
    registry.add("home", credentials(2))
    return registry


@pytest.fixture
def transport(monkeypatch):
    connections = []
    connected = asyncio.Event()
    release = asyncio.Event()
    release.set()

    class FakeTelegramClient:
        def __init__(self, session, api_id, api_hash, **kwargs):
            self.marker = session.auth_key.key[0]

        async def connect(self):
            connections.append(self.marker)
            connected.set()
            await release.wait()

        async def disconnect(self):
            pass

        async def is_user_authorized(self):
            return True

        async def iter_dialogs(self, limit):
            titles = {1: "Work account chat", 2: "Home account chat"}
            yield SimpleNamespace(
                id=321,
                name=titles[self.marker],
                unread_count=0,
                is_user=True,
                is_group=False,
                input_entity=object(),
            )

    monkeypatch.setattr(adapter, "TelegramClient", FakeTelegramClient)
    return SimpleNamespace(connections=connections, connected=connected, release=release)


async def call(app, tool, **arguments):
    result = await app.call_tool(tool, arguments)
    return json.loads(next(content.text for content in result.content if content.type == "text"))


async def test_long_lived_mcp_switches_session_and_profile_data(profiles, transport):
    app = build_server(profiles=profiles)

    work_chats = await call(app, "telegram_list_chats")
    assert work_chats["data"]["chats"][0]["title"] == "Work account chat"
    assert await call(app, "telegram_feedback", category="too_brief") == {"ok": True}
    work_preferences = await call(app, "telegram_preferences")
    assert work_preferences["data"]["feedback"] == {"too_brief": 1}

    profiles.select("home")
    home_chats = await call(app, "telegram_list_chats")
    assert home_chats["data"]["chats"][0]["title"] == "Home account chat"
    home_preferences = await call(app, "telegram_preferences")
    assert home_preferences["data"]["feedback"] == {}
    assert transport.connections == [1, 2]


async def test_draft_is_available_only_in_the_originating_profile(profiles, transport):
    app = build_server(profiles=profiles)
    result = await call(app, "telegram_prepare_reply", chat_id="321", text="Work draft")
    work_draft_id = result["data"]["draft_id"]

    profiles.select("home")
    with (
        profiles.lease() as active,
        pytest.raises(OutboxError, match="draft_unavailable"),
    ):
        Outbox(active.root / "outbox", active.vault.local_key()).peek(work_draft_id)

    profiles.select("work")
    with profiles.lease() as active:
        draft = Outbox(active.root / "outbox", active.vault.local_key()).peek(work_draft_id)
    assert draft["title"] == "Work account chat"
    assert draft["text"] == "Work draft"


async def test_in_flight_mcp_operation_prevents_profile_switch(profiles, transport):
    app = build_server(profiles=profiles)
    transport.release.clear()
    operation = asyncio.create_task(call(app, "telegram_list_chats"))
    try:
        async with asyncio.timeout(2):
            await transport.connected.wait()
        with pytest.raises(ProfileError, match="profile_busy"):
            profiles.select("home")
    finally:
        transport.release.set()
        result = await operation
    assert result["data"]["chats"][0]["title"] == "Work account chat"

    profiles.select("home")
    result = await call(app, "telegram_list_chats")
    assert result["data"]["chats"][0]["title"] == "Home account chat"


async def test_mcp_needs_explicit_selection_after_active_profile_removed(profiles, transport):
    app = build_server(profiles=profiles)
    with profiles.lease(exclusive=True) as active:
        active.vault.delete()

    assert await call(app, "telegram_list_chats") == {"ok": False, "error": "not_initialized"}
    assert transport.connections == []
    profiles.select("home")
    result = await call(app, "telegram_list_chats")
    assert result["data"]["chats"][0]["title"] == "Home account chat"
    assert transport.connections == [2]
