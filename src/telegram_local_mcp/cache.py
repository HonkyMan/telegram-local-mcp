"""A device-local attachment cache. Only disposable workers open this store.

The index contains opaque identifiers, sizes and times, never chat names, file
names, keys or content. Serialize a private SQLite index under a short guard so
the same checked, atomic file primitives work on POSIX and Windows. No SQLite
journals beside the index. Network and rendering happen outside this guard.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import ExitStack, closing, contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from platformdirs import user_cache_dir, user_state_dir

from .paths import (
    PathError,
    advisory_lock,
    ensure_private_dir,
    secure_delete,
    secure_read,
    secure_write,
)

MIB = 1024 * 1024
DAY = 86400
LEASE_SECONDS = 900
_OVERHEAD = 12 + 16
_INDEX_LIMIT = 32 * MIB
_MAX_ROWS = 30_000
_FOLDERS = {"files", "extracted", "previews", "temporary"}
_ID = re.compile(r"[a-f0-9]{32}")
_NAME = re.compile(r"[a-f0-9]{32}\.[a-z0-9]{1,6}")
_WRITE = re.compile(r"\.write-[a-f0-9]{16,64}")
_SQL = """
CREATE TABLE IF NOT EXISTS objects (
 account TEXT, chat TEXT, origin TEXT, revision TEXT,
 area TEXT, variant TEXT, name TEXT PRIMARY KEY, size INTEGER,
 created REAL, used REAL, hits INTEGER, deadline REAL, owner TEXT
);
CREATE INDEX IF NOT EXISTS by_origin ON objects(origin, variant);
CREATE INDEX IF NOT EXISTS by_account ON objects(account, chat);
"""


class CacheError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Policy:
    enabled: bool = True
    max_size_mb: int = 5120
    max_file_mb: int = 100
    retention_days: int = 30

    def __post_init__(self):
        if type(self.enabled) is not bool or any(
            type(value) is not int or not 1 <= value <= high
            for value, high in (
                (self.max_size_mb, 102400),
                (self.max_file_mb, 100),
                (self.retention_days, 365),
            )
        ):
            raise CacheError("invalid_cache_settings")

    @property
    def limit(self):
        return self.max_size_mb * MIB


def _digest(*parts):
    return hashlib.sha256("\0".join(str(p) for p in parts).encode()).hexdigest()[:32]


def cache_location(state: Path) -> Path:
    # A portable state override must never read or clean another installation's files.
    if state == Path(user_state_dir("telegram-local-mcp", appauthor=False)):
        return Path(user_cache_dir("telegram-local-mcp", appauthor=False))
    return state / "attachment-cache"


class CacheManager:
    def __init__(self, state: Path, profile: Path, *, clock=time.time):
        self.state = state
        self.root = cache_location(state)
        self.account = _digest(os.path.normcase(str(profile)))
        self.clock = clock
        self.config = state / "attachment-policy.json"
        self.index = self.root / "index.sqlite"

    def policy(self):
        try:
            values = json.loads(secure_read(self.config, max_bytes=1024))
            return Policy(**values)
        except FileNotFoundError:
            return Policy()
        except (ValueError, TypeError):
            raise CacheError("cache_settings_invalid") from None

    @contextmanager
    def _index(self, *, repair=False):
        ensure_private_dir(self.root)
        with advisory_lock(self.root / "guard.lock"), ExitStack() as stack:

            def connect():
                db = stack.enter_context(closing(sqlite3.connect(":memory:")))
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA trusted_schema = OFF")
                db.execute("PRAGMA temp_store = MEMORY")
                return db

            db = connect()
            try:
                raw = secure_read(self.index, max_bytes=_INDEX_LIMIT)
            except FileNotFoundError:
                raw = None
            try:
                if raw is not None:
                    db.deserialize(raw)
                db.executescript(_SQL)
                if repair and db.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                    raise sqlite3.DatabaseError()
            except sqlite3.DatabaseError:
                if not repair:
                    raise
                # A corrupt index cannot authorize a hit. Rebuild only during
                # reconciliation, which also removes orphaned managed files.
                db = connect()
                db.executescript(_SQL)
                raw = None
            yield db
            if db.total_changes or raw is None:
                db.commit()
                data = db.serialize()
                if len(data) > _INDEX_LIMIT:
                    raise CacheError("cache_index_full")
                secure_write(self.index, data)

    def _path(self, row):
        account, area, name = row["account"], row["area"], row["name"]
        if not (_ID.fullmatch(account) and area in _FOLDERS and _NAME.fullmatch(name)):
            raise CacheError("invalid_cache_path")
        directory = ensure_private_dir(self.root / "accounts" / account / area)
        return directory / name

    def _slot(self, origin, *, wait):
        # A fixed number of lock files, including across unclean worker exits.
        if not _ID.fullmatch(origin):
            raise CacheError("invalid_cache_path")
        return advisory_lock(self.root / ("slot-" + origin[:2] + ".lock"), blocking=wait)

    @contextmanager
    def _idle(self, origin):
        entered = False
        try:
            with self._slot(origin, wait=False):
                entered = True
                yield True
        except PathError as exc:
            if entered or exc.code != "state_lock_busy":
                raise
            yield False

    def _remove(self, db, row):
        secure_delete(self._path(row))
        db.execute("DELETE FROM objects WHERE name=?", (row["name"],))

    def _evict(self, db, policy, *, extra=0, own=None):
        now = self.clock()
        cutoff = now - policy.retention_days * DAY
        total, count = db.execute("SELECT coalesce(sum(size),0),count(*) FROM objects").fetchone()
        # Plan under the index guard. A worker acquiring a stripe later must
        # still enter this guard before it can read or change the chosen files.
        candidates = []
        rows = db.execute(
            """
            SELECT * FROM objects
            ORDER BY CASE WHEN variant='pending' OR (deadline>0 AND deadline<=?) THEN 0
                          WHEN used<=? THEN 1 ELSE 2 END, used, created
        """,
            (now, cutoff),
        )
        for row in rows:
            if row["origin"] == own:
                continue
            if row["area"] == "temporary" and row["deadline"] > now:
                continue
            if (
                row["variant"] != "pending"
                and row["area"] != "temporary"
                and policy.enabled
                and row["used"] > cutoff
                and total + extra <= policy.limit
                and count + bool(extra) <= _MAX_ROWS
            ):
                break  # Expired objects and pending reservations were ordered first.
            with self._idle(row["origin"]) as idle:
                if idle:
                    candidates.append(row)
                    total -= row["size"]
                    count -= 1
        fits = total + extra <= policy.limit and count + bool(extra) <= _MAX_ROWS
        # Never purge unrelated files for a reservation or preview that cannot fit.
        if fits or not extra:
            for row in candidates:
                self._remove(db, row)
        return fits

    def _reconcile(self, db):
        """Clean interrupted writes, missing/wrong-size files and stale reservations."""
        names = set()
        for row in db.execute("SELECT * FROM objects").fetchall():
            with self._idle(row["origin"]) as idle:
                if idle:
                    file = self._path(row)
                    try:
                        size = file.lstat().st_size
                    except FileNotFoundError:
                        size = -1
                    if size != row["size"] or row["variant"] == "pending":
                        self._remove(db, row)
                        continue
            names.add((row["account"], row["area"], row["name"]))
        # Files are only written under the index guard. Do not follow links or
        # recursively delete arbitrary directory trees, even in a damaged cache.
        accounts = ensure_private_dir(self.root / "accounts")
        for profile in accounts.iterdir():
            if not _ID.fullmatch(profile.name):
                continue
            ensure_private_dir(profile)
            for area in _FOLDERS:
                directory = profile / area
                if not directory.exists():
                    continue
                for file in ensure_private_dir(directory).iterdir():
                    if _WRITE.fullmatch(file.name) or (
                        _NAME.fullmatch(file.name) and (profile.name, area, file.name) not in names
                    ):
                        secure_delete(file)
        for file in self.root.iterdir():
            if _WRITE.fullmatch(file.name):
                secure_delete(file)

    def sweep(self, *, reconcile=False, owner=None):
        if not self.root.exists():
            return
        with self._index(repair=reconcile) as db:
            if reconcile:
                self._reconcile(db)
            if owner:
                for row in db.execute(
                    "SELECT * FROM objects WHERE area='temporary' AND owner=?", (owner,)
                ).fetchall():
                    self._remove(db, row)
            policy = self.policy()
            fits = self._evict(db, policy)
            now = self.clock()
            deadline = db.execute(
                "SELECT min(deadline) FROM objects WHERE area='temporary'"
            ).fetchone()[0]
            # A busy worker may have pinned expired files or blocked a new
            # policy. Retry soon, without polling past-due leases in a tight loop.
            if deadline is not None and deadline <= now:
                return now + 30
            if not fits or db.execute(
                """SELECT 1 FROM objects WHERE area!='temporary'
                   AND (NOT ? OR used<=? OR variant='pending') LIMIT 1""",
                (policy.enabled, now - policy.retention_days * DAY),
            ).fetchone():
                return min(deadline or now + 30, now + 30)
            return deadline

    def _chat(self, chat_id):
        return _digest(self.account, "chat", chat_id)

    @contextmanager
    def item(self, chat_id, message_id):
        chat = self._chat(chat_id)
        origin = _digest(chat, message_id)
        ensure_private_dir(self.root)
        with self._slot(origin, wait=True):
            obj = CacheItem(self, chat, origin)
            try:
                yield obj
            finally:
                if obj.reservation:
                    with self._index() as db:
                        db.execute("DELETE FROM objects WHERE name=?", (obj.reservation,))

    def status(self, chat_id=None, largest=5):
        with self._index() as db:
            policy = self.policy()
            params: tuple[str, ...] = (self.account,)
            where = "account=?"
            if chat_id is not None:
                where += " AND chat=?"
                params += (self._chat(chat_id),)
            rows = db.execute(
                f"SELECT area,sum(size),count(*) FROM objects WHERE {where} GROUP BY area", params
            ).fetchall()
            largest_rows = db.execute(
                f"""SELECT origin AS cache_id, revision AS attachment_id, sum(size) AS bytes, min(created) AS created, max(used) AS last_used,
                    max(hits) AS uses FROM objects WHERE {where}
                    GROUP BY origin ORDER BY bytes DESC LIMIT ?""",
                (*params, largest),
            ).fetchall()
            return {
                "policy": asdict(policy),
                "policy_scope": "this_device",
                "scope": "active_profile" if chat_id is None else "chat",
                "bytes": sum(r[1] for r in rows),
                "device_bytes": db.execute("SELECT coalesce(sum(size),0) FROM objects").fetchone()[
                    0
                ],
                "categories": {r[0]: {"bytes": r[1], "count": r[2]} for r in rows},
                "largest": [dict(row) for row in largest_rows],
            }

    def configure(self, **changes):
        with self._index() as db:
            policy = replace(self.policy(), **changes)
            secure_write(self.config, json.dumps(asdict(policy)).encode())
            within_limit = self._evict(db, policy)
            pending = not within_limit or (
                not policy.enabled
                and bool(
                    db.execute("SELECT 1 FROM objects WHERE area!='temporary' LIMIT 1").fetchone()
                )
            )
            return {"policy": asdict(policy), "scope": "this_device", "cleanup_pending": pending}

    def clear(self, chat_id=None, older_than_days=0, cache_id=None):
        deleted = skipped = freed = 0
        with self._index() as db:
            rows = db.execute(
                "SELECT * FROM objects WHERE account=? AND used<=?",
                (self.account, self.clock() - older_than_days * DAY),
            ).fetchall()
            for row in rows:
                if chat_id is not None and row["chat"] != self._chat(chat_id):
                    continue
                if cache_id and cache_id != row["origin"]:
                    continue
                with self._idle(row["origin"]) as idle:
                    if not idle or row["area"] == "temporary" and row["deadline"] > self.clock():
                        skipped += 1
                        continue
                    self._remove(db, row)
                    deleted += 1
                    freed += row["size"]
        return {"deleted": deleted, "freed_bytes": freed, "in_use": skipped}

    def release(self, lease_id, owner):
        with self._index() as db:
            row = db.execute(
                """SELECT * FROM objects WHERE account=? AND area='temporary'
                   AND owner=? AND substr(name,1,32)=?""",
                (self.account, owner, lease_id),
            ).fetchone()
            if row:
                self._remove(db, row)
            return {"released": row is not None}

    def forget(self):
        if not self.root.exists():
            return
        # Caller holds an exclusive profile lease.
        with self._index() as db:
            for row in db.execute(
                "SELECT * FROM objects WHERE account=?", (self.account,)
            ).fetchall():
                self._remove(db, row)


class CacheItem:
    """One message under its interprocess stripe, spanning validation through delivery."""

    def __init__(self, manager, chat, origin):
        self.manager, self.chat, self.origin = manager, chat, origin
        self.revision = None
        self.cipher = None
        self.reservation = None

    def invalidate(self, *, keep=None):
        with self.manager._index() as db:
            cutoff = self.manager.clock() - self.manager.policy().retention_days * DAY
            for row in db.execute(
                "SELECT * FROM objects WHERE origin=?", (self.origin,)
            ).fetchall():
                if (
                    keep is None
                    or row["revision"] != keep
                    or row["variant"] == "pending"
                    or row["area"] != "temporary"
                    and row["used"] <= cutoff
                    or row["area"] == "temporary"
                    and row["deadline"] <= self.manager.clock()
                ):
                    self.manager._remove(db, row)

    def bind(self, revision, key):
        self.invalidate(keep=revision)
        self.revision = revision
        if key is not None:
            derived = HKDF(
                algorithm=hashes.SHA256(),
                length=32,
                salt=None,
                info=b"telegram-local-mcp/attachment-cache/v1",
            ).derive(base64.urlsafe_b64decode(key))
            self.cipher = AESGCM(derived)

    def _aad(self, variant):
        return f"{self.manager.account}/{self.origin}/{self.revision}/{variant}".encode()

    def read(self, variant):
        if not self.cipher or not self.manager.policy().enabled:
            return None
        with self.manager._index() as db:
            row = db.execute(
                "SELECT * FROM objects WHERE origin=? AND variant=? AND revision=?",
                (self.origin, variant, self.revision),
            ).fetchone()
            if not row:
                return None
            path = self.manager._path(row)
        try:
            data = secure_read(path, max_bytes=100 * MIB + _OVERHEAD)
            if len(data) < _OVERHEAD or len(data) != row["size"]:
                raise InvalidTag
            result = self.cipher.decrypt(data[:12], data[12:], self._aad(variant))
        except (FileNotFoundError, InvalidTag):
            with self.manager._index() as db:
                self.manager._remove(db, row)
            return None
        with self.manager._index() as db:
            db.execute(
                "UPDATE objects SET used=?,hits=hits+1 WHERE origin=? AND area!='temporary'",
                (self.manager.clock(), self.origin),
            )
        return result

    def _insert(self, db, variant, name, size, area, *, deadline=0, owner=""):
        now = self.manager.clock()
        db.execute(
            "INSERT INTO objects VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                self.manager.account,
                self.chat,
                self.origin,
                self.revision,
                area,
                variant,
                name,
                size,
                now,
                now,
                1,
                deadline,
                owner,
            ),
        )

    def reserve(self, size, *, export=False, cached=False):
        """Reserve disk space before starting a download, never trust its reported length."""
        policy = self.manager.policy()
        if not 0 < size <= policy.max_file_mb * MIB:
            raise CacheError("attachment_too_large")
        extra = size + _OVERHEAD if self.cipher and policy.enabled and not cached else 0
        if export:
            extra += size
        if not extra:
            return
        if extra > policy.limit:
            raise CacheError("cache_limit_exceeded")
        with self.manager._index() as db:
            if not self.manager._evict(db, policy, extra=extra, own=self.origin):
                raise CacheError("cache_busy_or_full")
            self.reservation = secrets.token_hex(16) + ".bin"
            self._insert(db, "pending", self.reservation, extra, "files")

    def write(self, variant, payload, *, area="files", owner="", suffix="bin"):
        export = area == "temporary"
        if not export:
            if not self.cipher:
                return False
            nonce = secrets.token_bytes(12)
            payload = nonce + self.cipher.encrypt(nonce, payload, self._aad(variant))
        name = secrets.token_hex(16) + "." + suffix
        path = self.manager._path({"account": self.manager.account, "area": area, "name": name})
        deadline = self.manager.clock() + LEASE_SECONDS if export else 0
        with self.manager._index() as db:
            policy = self.manager.policy()
            if not export and not policy.enabled:
                return False
            if self.reservation:
                db.execute(
                    "UPDATE objects SET size=size-? WHERE name=?", (len(payload), self.reservation)
                )
                db.execute("DELETE FROM objects WHERE name=? AND size<=0", (self.reservation,))
            if not self.manager._evict(db, policy, extra=len(payload), own=self.origin):
                if not export and variant != "original":
                    return False  # Derivatives are optional when the original fills the budget.
                raise CacheError("cache_busy_or_full")
            secure_write(path, payload)
            self._insert(db, variant, name, len(payload), area, deadline=deadline, owner=owner)
        if export:
            return {"path": str(path), "lease_id": name[:32], "expires_at": int(deadline)}
        return True
