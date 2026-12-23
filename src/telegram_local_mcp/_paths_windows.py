"""Private state on a local Windows volume, shared by x64 and ARM64 processes."""

from __future__ import annotations

import re
import secrets
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

import pywintypes
import win32api
import win32con as con
import win32file as fs
import win32security as security

from ._path_error import PathError

_OPEN_REPARSE_POINT = 0x00200000
_READ_ATTRIBUTES = 0x80
_DELETE_CHILD = 0x40
_UNSAFE_ANCESTOR = (
    con.WRITE_DAC | con.WRITE_OWNER | _DELETE_CHILD | con.DELETE
    | con.GENERIC_ALL | con.GENERIC_WRITE | 0x100  # FILE_WRITE_ATTRIBUTES
)
_WRITE_THROUGH = 0x08
_SHARE = con.FILE_SHARE_READ | con.FILE_SHARE_WRITE
_ADMIN = "S-1-5-32-544"
_SYSTEM = "S-1-5-18"
_INSTALLER = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
_ERRORS = (OSError, pywintypes.error, ValueError, TypeError, OverflowError)


def _identity():
    token = security.OpenProcessToken(win32api.GetCurrentProcess(), con.TOKEN_QUERY)
    try:
        sid = security.GetTokenInformation(token, security.TokenUser)[0]
    finally:
        token.Close()
    user = security.ConvertSidToStringSid(sid)
    attributes = pywintypes.SECURITY_ATTRIBUTES()
    # Protect at creation, including temporary files. Do not repair a shared location.
    attributes.SECURITY_DESCRIPTOR = security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"O:{user}D:P(A;OICI;FA;;;{user})(A;OICI;FA;;;SY)", 1
    )
    return user, attributes


def _check_acl(handle, user: str, *, private: bool) -> None:
    descriptor = security.GetSecurityInfo(
        handle, security.SE_FILE_OBJECT,
        security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION,
    )
    owner = security.ConvertSidToStringSid(descriptor.GetSecurityDescriptorOwner())
    trusted = {user, _ADMIN, _SYSTEM}
    if not private:
        trusted.add(_INSTALLER)
    if owner not in trusted or (private and owner != user):
        raise PathError()
    # OWNER RIGHTS refers to the verified owner. CPython uses this ACE for 0700.
    trusted.add("S-1-3-4")
    acl = descriptor.GetSecurityDescriptorDacl()
    if acl is None:
        raise PathError()
    for i in range(acl.GetAceCount()):
        (kind, flags), mask, *fields = acl.GetAce(i)
        if flags & con.INHERIT_ONLY_ACE or kind == security.ACCESS_DENIED_ACE_TYPE:
            continue
        if kind != security.ACCESS_ALLOWED_ACE_TYPE:
            raise PathError()
        if security.ConvertSidToStringSid(fields[-1]) in trusted:
            continue
        # Public ancestors may be traversable, but must not allow replacing a child.
        if private or mask & _UNSAFE_ANCESTOR:
            raise PathError()


def _validate(path: Path) -> None:
    if not path.is_absolute() or not re.fullmatch(r"[a-zA-Z]:", path.drive):
        raise PathError()
    if len(path.parts) < 2 or fs.GetDriveType(path.anchor) != fs.DRIVE_FIXED:
        raise PathError()
    for name in path.parts[1:]:
        if (name.endswith((" ", ".")) or ":" in name or "\0" in name
                or Path(name).is_reserved()):
            raise PathError()


@contextmanager
def _directory(path: Path, *, create=False):
    _validate(path)
    user, attributes = _identity()
    with ExitStack() as stack:
        # Keep each component pinned without FILE_SHARE_DELETE until the operation ends.
        for current in (*reversed(path.parents), path):
            args = (
                str(current), con.READ_CONTROL | _READ_ATTRIBUTES, _SHARE, None,
                con.OPEN_EXISTING, _OPEN_REPARSE_POINT | con.FILE_FLAG_BACKUP_SEMANTICS, None,
            )
            try:
                handle = fs.CreateFile(*args)
            except pywintypes.error as exc:
                if exc.winerror not in (2, 3):
                    raise
                if not create or current == Path(path.anchor):
                    raise FileNotFoundError() from None
                try:
                    fs.CreateDirectory(str(current), attributes)
                except pywintypes.error as exc:
                    if exc.winerror != 183:  # ERROR_ALREADY_EXISTS
                        raise
                handle = fs.CreateFile(*args)
            stack.callback(handle.Close)
            flags = fs.GetFileInformationByHandle(handle)[0]
            if flags & con.FILE_ATTRIBUTE_REPARSE_POINT or not flags & con.FILE_ATTRIBUTE_DIRECTORY:
                raise PathError()
            _check_acl(handle, user, private=current == path)
        yield user, attributes


@contextmanager
def _file(path, identity, access=con.GENERIC_READ, creation=con.OPEN_EXISTING):
    user, attributes = identity
    try:
        handle = fs.CreateFile(
            str(path), access | con.READ_CONTROL | _READ_ATTRIBUTES, _SHARE,
            attributes if creation != con.OPEN_EXISTING else None,
            creation, _OPEN_REPARSE_POINT | con.FILE_ATTRIBUTE_NORMAL, None,
        )
    except pywintypes.error as exc:
        if exc.winerror == 2 and creation == con.OPEN_EXISTING:
            raise FileNotFoundError() from None
        raise
    try:
        info = fs.GetFileInformationByHandle(handle)
        if (fs.GetFileType(handle) != con.FILE_TYPE_DISK or info[7] != 1
                or info[0] & (con.FILE_ATTRIBUTE_DIRECTORY | con.FILE_ATTRIBUTE_REPARSE_POINT)):
            raise PathError("unsafe_state_file")
        _check_acl(handle, user, private=True)
        yield handle
    finally:
        handle.Close()


def _existing(path, identity):
    try:
        with _file(path, identity):
            return True
    except FileNotFoundError:
        return False


def ensure_private_dir(path: Path) -> Path:
    try:
        path = Path(path)
        with _directory(path, create=True):
            return path
    except _ERRORS:
        raise PathError() from None


def secure_read(path: Path, *, max_bytes: int = 16 * 1024 * 1024) -> bytes:
    try:
        path = Path(path)
        _validate(path)
        with _directory(path.parent) as identity, _file(path, identity) as handle:
            size = fs.GetFileSize(handle)
            if size > max_bytes:
                raise PathError("state_file_too_large")
            _, data = fs.ReadFile(handle, size + 1)
            if len(data) != size:
                raise PathError("state_file_too_large")
            return data
    except FileNotFoundError:
        raise
    except _ERRORS:
        raise PathError("unsafe_state_file") from None


def secure_write(path: Path, data: bytes) -> None:
    try:
        path = Path(path)
        _validate(path)
        with _directory(path.parent) as identity:
            _existing(path, identity)
            tmp = path.with_name(".write-" + secrets.token_hex(16))
            created = False
            try:
                with _file(tmp, identity, con.GENERIC_WRITE, con.CREATE_NEW) as handle:
                    created = True
                    _, written = fs.WriteFile(handle, data)
                    if written != len(data):
                        raise PathError("state_write_failed")
                    fs.FlushFileBuffers(handle)
                _existing(path, identity)
                fs.MoveFileEx(str(tmp), str(path), con.MOVEFILE_REPLACE_EXISTING | _WRITE_THROUGH)
                created = False
            finally:
                if created:
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
    except _ERRORS:
        raise PathError("state_write_failed") from None


def secure_delete(path: Path) -> None:
    try:
        path = Path(path)
        _validate(path)
        with _directory(path.parent) as identity:
            if _existing(path, identity):
                path.unlink()
    except _ERRORS:
        raise PathError("state_delete_failed") from None


@contextmanager
def advisory_lock(path: Path, *, shared: bool = False, blocking: bool = True) -> Iterator[None]:
    with ExitStack() as stack:
        try:
            path = Path(path)
            _validate(path)
            identity = stack.enter_context(_directory(path.parent))
            handle = stack.enter_context(_file(
                path, identity, con.GENERIC_READ | con.GENERIC_WRITE, con.OPEN_ALWAYS
            ))
            flags = 0 if shared else con.LOCKFILE_EXCLUSIVE_LOCK
            if not blocking:
                flags |= con.LOCKFILE_FAIL_IMMEDIATELY
            overlap = pywintypes.OVERLAPPED()
            fs.LockFileEx(handle, flags, 1, 0, overlap)
        except _ERRORS as exc:
            if not blocking and getattr(exc, "winerror", None) == 33:  # ERROR_LOCK_VIOLATION
                raise PathError("state_lock_busy") from None
            raise PathError("state_lock_failed") from None
        try:
            yield
        finally:
            try:
                fs.UnlockFileEx(handle, 1, 0, overlap)
            except _ERRORS:
                raise PathError("state_lock_failed") from None
