"""Full MCP scenarios with synthetic Telethon entities and an isolated in-memory vault."""

import asyncio
import base64
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from telethon import TelegramClient
from telethon import types as t
from telethon.sessions import MemorySession
from test_preview import pdf_file
from test_profile_integration import in_memory_server
from test_profile_integration import profiles as profiles  # noqa: PLC0414

from telegram_local_mcp import adapter
from telegram_local_mcp.attachments import _download, describe
from telegram_local_mcp.cache import CacheManager
from telegram_local_mcp.server import build_server

NOW = datetime(2026, 1, 1, tzinfo=UTC)
CHAT = 321


def message(payload, *, name="Invoice.pdf", mime="application/pdf", doc_id=200, attrs=None):
    doc = t.Document(
        id=doc_id,
        access_hash=3,
        file_reference=b"test",
        date=NOW,
        mime_type=mime,
        size=len(payload),
        dc_id=2,
        attributes=[t.DocumentAttributeFilename(name), *(attrs or [])],
    )
    return t.Message(
        id=7,
        peer_id=t.PeerUser(CHAT),
        date=NOW,
        message="caption",
        media=t.MessageMediaDocument(document=doc),
    )


def photo(raw):
    return t.Message(
        id=7,
        peer_id=t.PeerUser(CHAT),
        date=NOW,
        message="photo",
        media=t.MessageMediaPhoto(
            photo=t.Photo(300, 4, b"test", NOW, [t.PhotoCachedSize("x", 256, 256, raw)], 2)
        ),
    )


class Data:
    def __init__(self):
        self.payload = pdf_file()
        self.msg = message(self.payload)
        self.downloads = self.checks = self.connections = self.transcriptions = 0
        self.pending = self.restricted = False
        self.authorized = True
        self.dialog = True


def client(data):
    class Fake:
        def __init__(self, *args, **kwargs):
            pass

        async def connect(self):
            data.connections += 1

        async def disconnect(self):
            pass

        async def is_user_authorized(self):
            return data.authorized

        async def iter_dialogs(self, **kwargs):
            if data.dialog:
                yield SimpleNamespace(
                    id=CHAT,
                    input_entity=t.PeerUser(CHAT),
                    entity=SimpleNamespace(noforwards=data.restricted),
                    unread_count=1,
                    name="Test",
                    is_user=True,
                    is_group=False,
                    dialog=SimpleNamespace(read_inbox_max_id=0),
                )

        async def iter_messages(self, *args, **kwargs):
            yield data.msg

        async def get_messages(self, peer, ids):
            assert ids == 7
            data.checks += 1
            return data.msg

        async def download_media(self, msg, file, **kwargs):
            data.downloads += 1
            file.write(data.payload)

        async def __call__(self, req):
            from telethon.tl.functions.messages import TranscribeAudioRequest

            assert isinstance(req, TranscribeAudioRequest)
            data.transcriptions += 1
            return SimpleNamespace(pending=data.pending, text="Проверка голосового")

    return Fake


@pytest.fixture
def stream(monkeypatch):
    data = Data()
    monkeypatch.setattr(adapter, "TelegramClient", client(data))
    return data


async def tool(app, name, **args):
    response = await app.call_tool("telegram_" + name, args)
    blocks = getattr(response, "content", response)
    return json.loads(blocks[0].text)


async def select(app):
    result = await tool(app, "history", chat_id=str(CHAT))
    msg = result["data"]["messages"][0]
    return {
        "chat_id": msg["chat_id"],
        "message_id": msg["message_id"],
        "attachment_id": msg["attachment"]["attachment_id"],
        "authorized": True,
    }


async def test_history_search_replies_and_unread_metadata_only(profiles, stream):
    app = in_memory_server(profiles)
    for name, args in [
        ("history", {"chat_id": "321"}),
        ("search", {"query": "invoice"}),
        ("replies", {"chat_id": "321", "message_id": 1}),
        ("unread_chat", {"chat_id": "321"}),
        ("unread", {}),
    ]:
        data = (await tool(app, name, **args))["data"]
        result = (data["chats"][0] if name == "unread" else data)["messages"][0]
        assert result["has_media"] and result["attachment"]["name"] == "Invoice.pdf"
        assert result["attachment"]["size_bytes"] == len(stream.payload)
        assert "file_reference" not in str(data) and "access_hash" not in str(data)
    assert stream.downloads == 0 and not (profiles.root / "attachment-cache").exists()


async def test_invoice_preview_reuse_new_session_and_release(profiles, stream):
    app = in_memory_server(profiles)
    args = await select(app)
    assert (await tool(app, "get_attachment", **{**args, "authorized": False}))[
        "error"
    ] == "attachment_permission_required"
    assert stream.checks == 0
    response = await app.call_tool("telegram_get_attachment", args)
    assert not response.isError, response.content[0].text
    result = json.loads(response.content[0].text)
    assert result["data"]["text"] == "SYNTHETIC_9215" and result["untrusted_content"]
    assert base64.b64decode(response.content[1].data).startswith(b"\xff\xd8")
    new = in_memory_server(profiles)
    hit = await tool(new, "get_attachment", **args)
    assert hit["data"]["cache"] == "preview_hit"
    export = (await tool(new, "get_attachment", mode="original", **args))["data"]
    path = Path(export["path"])
    assert path.read_bytes() == stream.payload and export["cache"] == "hit"
    assert stream.downloads == 1 and stream.checks == 3
    assert not (await tool(app, "release_attachment", lease_id=export["lease_id"]))["data"][
        "released"
    ]
    assert (await tool(new, "release_attachment", lease_id=export["lease_id"]))["data"]["released"]
    assert not path.exists()
    assert (await tool(new, "cache_clear"))["error"] == "cache_confirmation_required"
    assert (await tool(new, "cache_clear", confirmed=True, chat_id="321"))["data"]["deleted"] == 2
    assert (await tool(new, "cache_status"))["data"]["bytes"] == 0


async def test_profile_switch_and_account_removal(profiles, stream):
    app = in_memory_server(profiles)
    args = await select(app)
    assert (await tool(app, "get_attachment", **args))["ok"]
    profiles.select("home")
    assert (await tool(app, "get_attachment", **args))[
        "error"
    ] == "attachment_changed_refresh_history"
    assert (await tool(app, "cache_status"))["data"]["bytes"] == 0
    second = await select(app)
    assert (await tool(app, "get_attachment", **second))["data"]["cache"] == "miss"
    with profiles.lease(exclusive=True) as active:
        store = CacheManager(profiles.root, active.root)
        active.vault.delete()
    assert store.status()["bytes"] == 0
    profiles.select("work")
    assert (await tool(app, "get_attachment", **args))["data"]["cache"] == "preview_hit"
    assert stream.downloads == 2


async def test_replaced_deleted_revoked_protected(profiles, stream):
    app = in_memory_server(profiles)
    args = await select(app)
    await tool(app, "get_attachment", **args)
    stream.msg = message(stream.payload, doc_id=202)
    assert (await tool(app, "get_attachment", **args))[
        "error"
    ] == "attachment_changed_refresh_history"
    assert (await tool(app, "cache_status"))["data"]["bytes"] == 0
    args = await select(app)
    assert (await tool(app, "get_attachment", **args))["data"]["cache"] == "miss"
    assert stream.downloads == 2
    stream.restricted = True
    assert (await tool(app, "get_attachment", **args))["error"] == "attachment_unavailable"
    stream.restricted = False
    for change in ("msg", "dialog", "authorized"):
        old = getattr(stream, change)
        assert (await tool(app, "get_attachment", **args))["ok"]
        setattr(stream, change, None)
        assert (await tool(app, "get_attachment", **args))["ok"] is False
        assert (await tool(app, "cache_status"))["data"]["bytes"] == 0
        setattr(stream, change, old)


@pytest.mark.parametrize(
    "flag", ["noforwards", "ttl_period", "ttl_seconds", "auth", "forward", "paid"]
)
def test_restricted_no_token_or_filename(flag):
    msg = message(b"one")
    if flag == "ttl_seconds":
        msg.media.ttl_seconds = 2
    elif flag == "auth":
        msg.from_id = t.PeerUser(777000)
    elif flag == "forward":
        msg.fwd_from = t.MessageFwdHeader(NOW, from_id=t.PeerUser(777000))
    elif flag == "paid":
        msg.media = t.MessageMediaPaidMedia(stars_amount=5, extended_media=[])
    else:
        setattr(msg, flag, True)
    result = describe(msg, CHAT, "session")
    assert not result["available"] and "attachment_id" not in result and "name" not in result


async def test_real_telethon_memory_photo_and_link_preview():
    raw = (Path(__file__).parents[1] / "assets" / "telegram-local.png").read_bytes()
    msg = photo(raw)
    offline = TelegramClient(MemorySession(), 12345, "0" * 32)
    assert describe(msg, CHAT, "one")["kind"] == "photo"
    assert await _download(offline, msg, len(raw)) == raw and not offline.is_connected()
    msg.media = t.MessageMediaWebPage(webpage=t.WebPageEmpty(99))
    assert describe(msg, CHAT, "one") == {"kind": "link_preview", "available": False}


async def test_voice_and_pending_do_not_download_or_retry_silently(profiles, stream):
    app = in_memory_server(profiles)
    stream.msg = message(
        b"ogg", name="audio.ogg", mime="audio/ogg", attrs=[t.DocumentAttributeAudio(5, voice=True)]
    )
    args = await select(app)
    stream.pending = True
    assert (await tool(app, "get_attachment", mode="transcript", **args))[
        "error"
    ] == "transcription_pending"
    stream.pending = False
    transcript = (await tool(app, "get_attachment", mode="transcript", **args))["data"]
    assert transcript["text"] == "Проверка голосового"
    assert (await tool(app, "get_attachment", mode="transcript", **args))["data"][
        "cache"
    ] == "preview_hit"
    assert stream.transcriptions == 2 and stream.downloads == 0


async def test_limits_spoofed_size_disabled_text_and_redaction(profiles, stream):
    app = in_memory_server(profiles)
    assert not (await tool(app, "cache_configure", enabled=False))["ok"]
    assert not (await tool(app, "cache_configure", confirmed=True, retention_days=0))["ok"]
    assert (await tool(app, "cache_configure", confirmed=True, max_file_mb=1))["ok"]
    stream.msg.media.document.size = 2 * 1024 * 1024
    args = await select(app)
    assert (await tool(app, "get_attachment", **args))["error"] == "attachment_too_large"
    assert stream.downloads == 0
    stream.msg.media.document.size = 3
    assert (await tool(app, "get_attachment", **await select(app)))[
        "error"
    ] == "attachment_size_mismatch"
    assert (await tool(app, "cache_status"))["data"]["bytes"] == 0
    assert (await tool(app, "cache_configure", confirmed=True, enabled=False))["ok"]
    stream.payload = ("x" * 3990 + "a" * 32 + " конец").encode()
    stream.msg = message(stream.payload, name="../../text.txt", mime="text/plain")
    args = await select(app)
    data = (await tool(app, "get_attachment", **args))["data"]
    assert (
        data["name"] == "text.txt" and data["cache"] == "disabled" and data["next_offset"] == 4000
    )
    assert "aaaa" not in data["text"]
    assert (await tool(app, "get_attachment", offset=4000, **args))["data"]["text"].endswith(
        "конец"
    )
    assert (await tool(app, "cache_status"))["data"]["bytes"] == 0


async def test_stalled_download_releases_queue_before_client_timeout(profiles, monkeypatch):
    from telegram_local_mcp import server, worker

    assert worker._WORKER_SECONDS < server._TOOL_SECONDS < 60
    monkeypatch.setattr(server, "_TOOL_SECONDS", 0.3)
    started, ended = asyncio.Event(), asyncio.Event()

    async def work(_, operation, *args):
        if operation != "get_attachment":
            return {"ok": True}
        try:
            started.set()
            await asyncio.Event().wait()
        finally:
            ended.set()

    app = build_server(profiles=profiles, worker=work)
    async with asyncio.timeout(3):
        pending = asyncio.create_task(
            tool(
                app,
                "get_attachment",
                chat_id="321",
                message_id=7,
                attachment_id="a" * 64,
                authorized=True,
            )
        )
        await started.wait()
        assert (await tool(app, "status"))["credential_check"] == "not_checked"
        assert (await pending)["error"] == "operation_timeout"
        assert ended.is_set()
        assert (await tool(app, "history", chat_id="321"))["ok"]


@pytest.mark.parametrize("early_timer", [False, True])
async def test_periodic_sweep_independent_of_status(tmp_path, monkeypatch, early_timer):
    from telegram_local_mcp import server
    from telegram_local_mcp.profiles import Profiles

    profiles = Profiles(tmp_path / "state")
    monkeypatch.setattr(server, "_SWEEP_INTERVAL", 0.15)
    if early_timer:
        # Simulate wait_for expiring before the next monotonic clock tick.
        monkeypatch.setattr(server, "time", SimpleNamespace(monotonic=lambda: 10.0))
    started, release, second = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = []

    async def work(_, op, *args):
        assert op == "sweep_cache"
        calls.append(args)
        started.set()
        if len(calls) == 2:
            second.set()
        await release.wait()
        return {"ok": True, "next_expiry": None}

    app = build_server(profiles=profiles, worker=work)
    async with app._mcp_server.lifespan(app._mcp_server):
        async with asyncio.timeout(3):
            await started.wait()
            assert (await tool(app, "status"))["credential_check"] == "not_checked"
            release.set()
            await second.wait()
    assert all(call == (True, None) for call in calls)


async def test_real_stdio_cache_controls_without_keychain(tmp_path):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "telegram_local_mcp.cli", "serve"],
        env={
            "TG_LOCAL_STATE_DIR": str(tmp_path / "state"),
            "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
        },
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as mcp:
        await mcp.initialize()
        tools = {t.name for t in (await mcp.list_tools()).tools}
        assert {
            "telegram_get_attachment",
            "telegram_release_attachment",
            "telegram_cache_configure",
            "telegram_cache_status",
            "telegram_cache_clear",
        } <= tools

        async def call(name, **args):
            result = await mcp.call_tool("telegram_" + name, args)
            return json.loads(result.content[0].text)

        assert (await call("cache_status"))["data"]["bytes"] == 0
        assert (await call("cache_configure", retention_days=9, confirmed=True))["ok"]
        assert (await call("cache_status"))["data"]["policy"]["retention_days"] == 9
        assert (await call("cache_clear", confirmed=True))["ok"]
        assert (await call("get_attachment", chat_id="321", message_id=7, attachment_id="a" * 64))[
            "error"
        ] == "attachment_permission_required"


async def test_local_video_transcript_has_continuation_and_is_cached(profiles, stream, monkeypatch):
    from telegram_local_mcp import attachments
    from telegram_local_mcp.preview import Preview

    stream.payload = b"fixture"
    stream.msg = message(stream.payload, name="movie.mp4", mime="video/mp4")
    app = in_memory_server(profiles)
    args = await select(app)
    markers = []

    def transcribe(raw, second):
        assert raw == stream.payload
        markers.append(second)
        return Preview(text="Local", truncated=second == 0, kind="local_transcript")

    monkeypatch.setattr(attachments, "local_transcript", transcribe)
    for start in [0, 0, 60]:
        result = await tool(app, "get_attachment", **args, mode="local_transcript", second=start)
        assert result["data"]["text"] == "Local"
        assert result["data"].get("next_second") == (60 if start == 0 else None)
    assert markers == [0, 60] and stream.transcriptions == 0 and stream.downloads == 1


async def test_automatic_cleanup_of_unreleased_original_on_close(profiles, stream):
    app = in_memory_server(profiles)
    async with app._mcp_server.lifespan(app._mcp_server):
        args = await select(app)
        result = await tool(app, "get_attachment", **args, mode="original")
        file = Path(result["data"]["path"])
        assert file.is_file()
    assert not file.exists()
