import json

import pytest
from cryptography.fernet import Fernet

from telegram_local_mcp.outbox import Outbox, OutboxError


@pytest.fixture
def box(tmp_path):
    tmp_path.chmod(0o700)
    return Outbox(tmp_path, Fernet.generate_key())


def test_draft_is_encrypted_bound_and_single_use(box):
    action = box.prepare("account-a", "123", "Alice", "private reply", None, now=100)
    raw = (box.root / (action["draft_id"] + ".draft")).read_bytes()
    assert b"private reply" not in raw
    assert b"Alice" not in raw
    assert b"account-a" not in raw
    with pytest.raises(OutboxError, match="account_mismatch"):
        box.claim(action["draft_id"], "account-b", now=101)
    draft = box.claim(action["draft_id"], "account-a", now=101)
    assert draft["text"] == "private reply"
    with pytest.raises(OutboxError, match="draft_unavailable"):
        box.claim(action["draft_id"], "account-a", now=102)


def test_expired_draft_and_path_traversal_rejected(box):
    action = box.prepare("a", "123", "A", "reply", 4, now=100)
    with pytest.raises(OutboxError, match="draft_expired"):
        box.peek(action["draft_id"], now=2000)
    with pytest.raises(OutboxError, match="invalid_draft_id"):
        box.peek("../outside", now=101)


def test_drafts_cannot_be_edited_without_key(box):
    action = box.prepare("a", "123", "A", "reply", None, now=100)
    path = box.root / (action["draft_id"] + ".draft")
    path.write_bytes(json.dumps({"text": "tampered"}).encode())
    with pytest.raises(OutboxError, match="draft_corrupt"):
        box.peek(action["draft_id"], now=101)


def test_concurrent_claims_only_one_wins(box):
    from concurrent.futures import ThreadPoolExecutor

    action = box.prepare("a", "123", "A", "reply", None, now=100)

    def attempt(_):
        try:
            box.claim(action["draft_id"], "a", now=101)
            return True
        except OutboxError:
            return False

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(attempt, range(8))) == 1
