import multiprocessing
import os
import sqlite3

import pytest
from cryptography.fernet import Fernet

from telegram_local_mcp.cache import DAY, LEASE_SECONDS, MIB, CacheError, CacheManager
from telegram_local_mcp.paths import PathError, secure_write


@pytest.fixture
def store(tmp_path):
    now = [1_800_000_000.0]
    manager = CacheManager(tmp_path, tmp_path, clock=lambda: now[0])
    manager.now = now
    return manager


def save(manager, msg, data, key, *, chat="501"):
    with manager.item(chat, msg) as item:
        item.bind("revision", key)
        item.reserve(len(data))
        return item.write("original", data)


def read(manager, msg, key, *, chat="501"):
    with manager.item(chat, msg) as item:
        item.bind("revision", key)
        return item.read("original")


def test_encrypted_reuse_integrity_and_isolation(store):
    key = Fernet.generate_key()
    data = b"private attachment contents 1945623"
    assert save(store, 11, data, key)
    assert read(CacheManager(store.state, store.state), 11, key) == data
    assert read(store, 11, key, chat="502") is None
    other = CacheManager(store.state, store.state / "different-profile")
    assert read(other, 11, key) is None
    assert other.status()["bytes"] == 0
    assert store.status()["largest"][0]["uses"] == 2
    for p in store.root.rglob("*"):
        if p.is_file():
            assert data not in p.read_bytes()
    blob = next(store.root.glob("accounts/*/files/*"))
    if os.name == "posix":
        assert blob.stat().st_mode & 0o777 == 0o600
    secure_write(blob, b"X" * blob.stat().st_size)
    assert read(store, 11, key) is None
    assert not blob.exists()
    save(store, 11, data, key)
    assert read(store, 11, Fernet.generate_key()) is None


def test_last_use_resets_but_status_does_not(store):
    key = Fernet.generate_key()
    save(store, 1, b"a", key)
    save(store, 2, b"b", key)
    store.now[0] += 29 * DAY
    assert read(store, 2, key) == b"b"
    assert len(store.status()["largest"]) == 2
    store.now[0] += DAY
    store.sweep()
    assert read(store, 1, key) is None
    assert read(store, 2, key) == b"b"
    store.now[0] += 31 * DAY
    assert read(store, 2, key) is None  # no sweep required to deny stale data


def test_reservations_lru_partial_failure_and_limit(store):
    key = Fernet.generate_key()
    store.configure(max_size_mb=1, max_file_mb=1)
    for i in range(2):
        save(store, i, bytes(400000), key)
        store.now[0] += 1
    assert read(store, 0, key)
    store.now[0] += 1
    save(store, 3, bytes(400000), key)
    assert read(store, 1, key) is None
    assert read(store, 0, key)
    with pytest.raises(CacheError, match="attachment_too_large"):
        save(store, 10, bytes(MIB + 1), key)
    with pytest.raises(RuntimeError), store.item("501", 40) as item:
        item.bind("r", key)
        item.reserve(20000)
        assert store.status()["bytes"] >= 820000
        raise RuntimeError("interrupted")
    assert store.status()["bytes"] == 2 * (400000 + 28)


def test_refused_reservation_preserves_other_files_when_lease_fills_budget(store):
    key = Fernet.generate_key()
    store.configure(max_size_mb=1)
    save(store, 1, b"still useful", key)
    with store.item("501", 2) as item:
        item.bind("revision", None)
        item.reserve(600000, export=True)
        item.write("copy", bytes(600000), area="temporary", owner="session")
    before = store.status()["device_bytes"]
    with pytest.raises(CacheError, match="cache_busy_or_full"):
        save(store, 3, bytes(600000), key)
    assert store.status()["device_bytes"] == before
    assert read(store, 1, key) == b"still useful"


def test_optional_preview_too_large_for_remaining_budget_preserves_other_files(store):
    key = Fernet.generate_key()
    store.configure(max_size_mb=1)
    save(store, 1, b"still useful", key)
    with store.item("501", 3) as item:
        item.bind("revision", key)
        item.reserve(600000)
        assert item.write("original", bytes(600000))
        assert not item.write("v", bytes(600000), area="previews")
    assert read(store, 1, key) == b"still useful"
    assert read(store, 3, key) == bytes(600000)


def test_busy_expired_lease_and_disabled_cache_are_retried_promptly(store):
    key = Fernet.generate_key()
    with store.item("501", 2) as item:
        item.bind("revision", key)
        item.write("original", b"private")
        assert store.configure(enabled=False)["cleanup_pending"]
        assert store.clock() < store.sweep() <= store.clock() + 60
        item.write("copy", b"temporary", area="temporary", owner="session")
        store.now[0] += LEASE_SECONDS
        assert store.clock() < store.sweep() <= store.clock() + 60
    assert store.sweep() is None
    assert store.status()["device_bytes"] == 0


def test_temporary_export_is_private_expires_even_when_cache_disabled(store):
    from pathlib import Path

    store.configure(enabled=False)
    assert not save(store, 1, b"private", Fernet.generate_key())
    with store.item("501", 2) as item:
        item.bind("rev", None)
        item.reserve(8, export=True)
        result = item.write("copy", b"original", area="temporary", owner="session", suffix="pdf")
    path = Path(result["path"])
    assert path.read_bytes() == b"original" and path.suffix == ".pdf"
    assert store.status()["bytes"] == 8
    assert store.clear()["in_use"] == 1
    assert not store.release(result["lease_id"], "wrong")["released"]
    store.now[0] += LEASE_SECONDS
    store.sweep()
    assert not path.exists()
    assert store.status()["bytes"] == 0


def test_reconcile_missing_orphans_pending_and_corrupt_sizes(store):
    key = Fernet.generate_key()
    for i in range(3):
        save(store, i, b"data", key)
    blobs = list(store.root.glob("accounts/*/files/*"))
    blobs[0].unlink()
    secure_write(blobs[1], b"bad")
    secure_write(blobs[1].with_name("f" * 32 + ".bin"), b"orphan")
    secure_write(blobs[1].with_name(".write-" + "0" * 32), b"orphan")
    store.sweep(reconcile=True)
    assert list(store.root.glob("accounts/*/files/*")) == [blobs[2]]
    assert store.status()["bytes"] == 32


def test_clear_age_chat_and_forget(store):
    key = Fernet.generate_key()
    save(store, 1, b"data", key)
    store.now[0] += 10 * DAY
    save(store, 2, b"data", key)
    save(store, 1, b"other", key, chat="9")
    assert store.clear("501", 9)["deleted"] == 1
    assert store.clear("501")["deleted"] == 1
    assert read(store, 1, key, chat="9") == b"other"
    store.forget()
    assert store.status()["bytes"] == 0
    with pytest.raises(CacheError):
        store.configure(retention_days=True)
    assert store.policy().retention_days == 30


def _crash(root, key, ready, stop):
    manager = CacheManager(root, root)
    with manager.item("501", 17) as item:
        item.bind("revision", key)
        item.reserve(700000)
        ready.set()
        stop.wait(10)
        os._exit(0)


def test_cross_process_busy_reservation_and_crash_recovery(store):
    ctx = multiprocessing.get_context("spawn")
    ready, stop = ctx.Event(), ctx.Event()
    key = Fernet.generate_key()
    store.configure(max_size_mb=1)
    process = ctx.Process(target=_crash, args=(store.state, key, ready, stop))
    process.start()
    try:
        assert ready.wait(10)
        store.sweep(reconcile=True)
        assert store.clear()["in_use"] == 1
        with pytest.raises(CacheError, match="cache_busy_or_full"):
            save(store, 18, bytes(400000), key)
    finally:
        stop.set()
        process.join(12)
        if process.is_alive():
            process.kill()
            process.join()
    assert process.exitcode == 0
    store.sweep(reconcile=True)
    assert store.status()["bytes"] == 0


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink fixture")
def test_index_link_refused_and_outside_data_untouched(store, tmp_path):
    store.root.mkdir(mode=0o700)
    target = tmp_path / "keep"
    secure_write(target, b"keep")
    store.index.symlink_to(target)
    with pytest.raises(PathError):
        store.sweep(reconcile=True)
    assert target.read_bytes() == b"keep"


def test_corrupt_index_fails_closed(store):
    store.status()
    secure_write(store.index, b"invalid sqlite header")
    with pytest.raises(sqlite3.DatabaseError):
        store.status()


def test_rebuild_corrupted_index_during_startup_removes_only_managed_files(store):
    key = Fernet.generate_key()
    save(store, 55, b"example", key)
    original = next(store.root.glob("accounts/*/files/*"))
    keep = original.with_name("unrelated")
    secure_write(keep, b"keep")
    secure_write(store.index, b"invalid sqlite header")
    store.sweep(reconcile=True)
    assert store.status()["bytes"] == 0 and not original.exists()
    assert keep.read_bytes() == b"keep"
    assert save(store, 55, b"fresh", key)
    assert read(store, 55, key) == b"fresh"


def test_device_quota_and_profile_only_clear(store):
    key = Fernet.generate_key()
    second = CacheManager(store.state, store.state / "other", clock=store.clock)
    store.configure(max_size_mb=1)
    save(store, 1, bytes(650000), key)
    store.now[0] += 1
    save(second, 1, bytes(650000), key)
    assert store.status()["bytes"] == 0
    assert store.clear()["deleted"] == 0
    assert second.status()["device_bytes"] == 650028
    assert store.configure(enabled=False)["cleanup_pending"] is False
    assert second.status()["bytes"] == 0 and second.policy().enabled is False


def test_released_on_session_exit_without_affecting_other_sessions(store):
    from pathlib import Path

    with store.item("1", 1) as item:
        item.bind("revision", None)
        a, b = [
            item.write("copy", b"data", area="temporary", owner=owner)
            for owner in ("session1", "session2")
        ]
    assert store.sweep(owner="session1") == b["expires_at"]
    assert not Path(a["path"]).exists()
    assert Path(b["path"]).read_bytes() == b"data"
