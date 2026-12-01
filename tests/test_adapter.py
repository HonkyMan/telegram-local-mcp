from datetime import UTC, datetime
from types import SimpleNamespace

from telethon.tl.types import PeerUser

from telegram_local_mcp.adapter import serialize_message


def msg(**kwargs):
    return SimpleNamespace(
        id=7,
        message="hello",
        sender_id=20,
        date=datetime(2026, 11, 17, tzinfo=UTC),
        reply_to=None,
        media=None,
        fwd_from=None,
        **kwargs,
    )


def test_telegram_service_auth_messages_are_withheld():
    value = serialize_message(msg(), chat_id=777000)
    assert value["text"] == "[Telegram authentication service content withheld]"


def test_forwarded_auth_and_long_content_are_withheld_or_bounded():
    value = msg()
    value.fwd_from = SimpleNamespace(from_id=PeerUser(777000))
    assert "withheld" in serialize_message(value, chat_id=123)["text"]
    value.fwd_from = None
    value.message = "x" * 5000
    result = serialize_message(value, chat_id=123)
    assert len(result["text"]) <= 4000
    assert result["truncated"] is True


def test_auth_codes_and_terminal_escapes_are_removed():
    value = msg()
    value.message = "Telegram login code: 12345\x1b[31m"
    result = serialize_message(value, chat_id=123)
    assert "12345" not in result["text"]
    assert "\x1b" not in result["text"]


def test_secret_redaction_happens_before_truncation():
    value = msg()
    secret = "a" * 32
    value.message = "x" * 3990 + secret
    result = serialize_message(value, chat_id=123, secrets=(secret,))
    assert not result["text"].endswith("a" * 10)
    assert "a" * 10 not in result["text"]


def test_adapter_isolates_telethon_logging(caplog):
    import logging

    from telegram_local_mcp.adapter import TelegramAdapter

    TelegramAdapter(None)
    with caplog.at_level(logging.WARNING):
        logging.getLogger("telethon.utils").warning("SENSITIVE_NETWORK_REQUEST")
    assert "SENSITIVE_NETWORK_REQUEST" not in caplog.text
