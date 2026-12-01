import pytest

from telegram_local_mcp.service import Service


class FakeVault:
    def load(self):
        from types import SimpleNamespace

        return SimpleNamespace(api_id=123456, api_hash="a" * 32, session="SESSION_PRIVATE")

    def backend_name(self):
        return "fake"


class FakeGateway:
    async def list_chats(self, limit, offset):
        return {"chats": [{"chat_id": "1", "title": "Secret SESSION_PRIVATE"}], "has_more": False}

    async def history(self, chat_id, limit, before_id):
        return {"messages": [{"message_id": 1, "text": "hello " + "a" * 32}]}

    async def search(self, query, chat_id, limit, before_id):
        raise RuntimeError("a" * 32 + " SESSION_PRIVATE")

    async def unread(self, chat_limit, per_chat, offset=0):
        return {"chats": [], "scanned_chats": 0, "has_more_chats": False, "offset": offset}


@pytest.fixture
def service(tmp_path):
    return Service(FakeVault(), FakeGateway(), tmp_path)


async def test_read_content_is_untrusted_and_known_secrets_redacted(service):
    result = await service.list_chats(10, 0)
    assert result["ok"]
    assert "SESSION_PRIVATE" not in str(result)
    assert result["untrusted_content"] is True
    result = await service.history("1", 20, 0)
    assert "a" * 32 not in str(result)


async def test_raw_exception_is_never_returned(service):
    result = await service.search("query", None, 20, 0)
    assert result == {"ok": False, "error": "operation_failed"}


@pytest.mark.parametrize("limit", [0, -1, 101, True])
async def test_limits_rejected_before_fetch(service, limit):
    result = await service.history("1", limit, 0)
    assert not result["ok"]
    assert result["error"] == "invalid_limit"


async def test_no_auth_does_not_connect(tmp_path):
    vault = FakeVault()
    vault.load = lambda: None
    result = await Service(vault, FakeGateway(), tmp_path).list_chats(10, 0)
    assert result["error"] == "not_initialized"


async def test_unread_can_page_past_first_dialogs(service):
    result = await service.unread(10, 10, offset=50)
    assert result["ok"]
    assert result["data"]["offset"] == 50


async def test_last_dialog_page_is_reachable_with_default_limit(service):
    result = await service.list_chats(20, 980)
    assert result["ok"]


async def test_partial_last_dialog_page_accepts_valid_cursor(service):
    assert (await service.list_chats(30, 990))["ok"]
    assert (await service.unread(30, 1, 990))["ok"]
