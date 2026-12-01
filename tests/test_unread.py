from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

from telegram_local_mcp.adapter import TelegramAdapter


def message(message_id, outgoing):
    return SimpleNamespace(
        id=message_id,
        out=outgoing,
        message="hello",
        sender_id=123,
        date=datetime(2026, 11, 17, tzinfo=UTC),
        reply_to=None,
        media=None,
        fwd_from=None,
    )


class Client:
    def __init__(self):
        self.requests = []

    async def iter_messages(self, peer, **kwargs):
        self.requests.append(kwargs)
        data = [message(i, i >= 18) for i in range(20, 10, -1)]
        data = [
            m
            for m in data
            if m.id > kwargs["min_id"]
            and (not kwargs.get("offset_id") or m.id < kwargs["offset_id"])
        ]
        for m in data[: kwargs["limit"]]:
            yield m


def gateway():
    adapter = TelegramAdapter(None)
    client = Client()

    @asynccontextmanager
    async def connection():
        yield client

    dialog = SimpleNamespace(
        id=123,
        name="test",
        unread_count=7,
        is_user=True,
        is_group=False,
        input_entity="peer",
        dialog=SimpleNamespace(read_inbox_max_id=10),
    )

    async def dialogs(c, limit=1000):
        return [dialog]

    adapter.connection = connection
    adapter._dialogs = dialogs
    return adapter, client


async def test_outgoing_head_still_produces_usable_unread_cursor():
    adapter, client = gateway()
    result = await adapter.unread(1, 2)
    chat = result["chats"][0]
    assert chat["messages"] == []
    assert chat["has_more"] is True
    assert chat["next_before_id"] == 19
    assert chat["scanned_messages"] == 2
    continuation = await adapter.unread_chat("123", 2, chat["next_before_id"])
    assert [m["message_id"] for m in continuation["messages"]] == [17]
    assert client.requests[-1]["min_id"] == 10
    assert client.requests[-1]["offset_id"] == 19


async def test_dialog_scan_budget_does_not_return_an_unusable_cursor():
    adapter, _ = gateway()
    dialog = SimpleNamespace(id=123, name="test", unread_count=0, is_user=True, is_group=False)

    async def dialogs(client, limit=1000):
        return [dialog] * min(limit, 1001)

    adapter._dialogs = dialogs
    chats = await adapter.list_chats(20, 980)
    assert chats["next_offset"] is None
    assert chats["scan_limit_reached"] is True
    unread = await adapter.unread(20, 1, 980)
    assert unread["next_offset"] is None
    assert unread["scan_limit_reached"] is True
    chats = await adapter.list_chats(30, 990)
    assert len(chats["chats"]) == 10
    assert chats["next_offset"] is None
    unread = await adapter.unread(30, 1, 990)
    assert unread["scanned_chats"] == 10
    assert unread["next_offset"] is None
