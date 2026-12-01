"""Owner-only local state without following symbolic links.

The initial supported runtimes are macOS and Linux (including WSL).
"""

from __future__ import annotations

import os
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from platformdirs import user_state_dir


class PathError(RuntimeError):
    def __init__(self, code: str = "unsafe_state_path"):
        self.code = code
        super().__init__(code)


def _check_directory(fd: int, *, private: bool) -> None:
    info = os.fstat(fd)
    uid = os.getuid()
    mode = stat.S_IMODE(info.st_mode)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (uid, 0):
        raise PathError()
    if private:
        if info.st_uid != uid or mode != 0o700:
            raise PathError()
    elif mode & 0o022 and not (info.st_uid == 0 and info.st_mode & stat.S_ISVTX):
        raise PathError()


def _open_directory(path: Path, *, create: bool = False) -> int:
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "getuid"):
        raise PathError("unsupported_state_platform")
    if not path.is_absolute() or ".." in path.parts or path == Path("/"):
        raise PathError()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        _check_directory(fd, private=False)
        parts = path.parts[1:]
        for index, part in enumerate(parts):
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            _check_directory(fd, private=index == len(parts) - 1)
        return fd
    except BaseException:
        os.close(fd)
        raise


def state_dir() -> Path:
    """Return/create the checked private state root; this override is not secret."""
    try:
        root = Path(
            os.environ.get("TG_LOCAL_STATE_DIR") or user_state_dir("telegram-local-mcp")
        ).expanduser()
        fd = _open_directory(root, create=True)
        os.close(fd)
        return root
    except PathError:
        raise
    except (OSError, ValueError, TypeError):
        raise PathError() from None


def _file_info(info: os.stat_result) -> None:
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink != 1
    ):
        raise PathError("unsafe_state_file")


def _existing_file(parent: int, name: str) -> bool:
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return False
    _file_info(info)
    return True


def secure_read(path: Path, *, max_bytes: int = 16 * 1024 * 1024) -> bytes:
    parent = fd = None
    try:
        path = Path(path)
        parent = _open_directory(path.parent)
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        _file_info(os.fstat(fd))
        if max_bytes < 0 or os.fstat(fd).st_size > max_bytes:
            raise PathError("state_file_too_large")
        with os.fdopen(fd, "rb") as source:
            fd = None
            result = source.read(max_bytes + 1)
        if len(result) > max_bytes:
            raise PathError("state_file_too_large")
        return result
    except FileNotFoundError:
        raise
    except PathError:
        raise
    except (OSError, ValueError, TypeError):
        raise PathError("unsafe_state_file") from None
    finally:
        if fd is not None:
            os.close(fd)
        if parent is not None:
            os.close(parent)


def secure_write(path: Path, data: bytes) -> None:
    parent = fd = None
    temporary = None
    try:
        path = Path(path)
        parent = _open_directory(path.parent)
        _existing_file(parent, path.name)
        temporary = ".write-" + secrets.token_hex(16)
        fd = os.open(
            temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent
        )
        _file_info(os.fstat(fd))
        with os.fdopen(fd, "wb") as destination:
            fd = None
            destination.write(data)
            destination.flush()
            os.fsync(destination.fileno())
        _existing_file(parent, path.name)
        os.replace(temporary, path.name, src_dir_fd=parent, dst_dir_fd=parent)
        temporary = None
        os.fsync(parent)
    except PathError:
        raise
    except (OSError, ValueError, TypeError):
        raise PathError("state_write_failed") from None
    finally:
        if fd is not None:
            os.close(fd)
        if temporary is not None and parent is not None:
            try:
                os.unlink(temporary, dir_fd=parent)
            except OSError:
                pass
        if parent is not None:
            os.close(parent)


def secure_delete(path: Path) -> None:
    parent = None
    try:
        path = Path(path)
        parent = _open_directory(path.parent)
        if _existing_file(parent, path.name):
            os.unlink(path.name, dir_fd=parent)
            os.fsync(parent)
    except PathError:
        raise
    except (OSError, ValueError, TypeError):
        raise PathError("state_delete_failed") from None
    finally:
        if parent is not None:
            os.close(parent)


@contextmanager
def advisory_lock(path: Path, *, shared: bool = False, blocking: bool = True) -> Iterator[None]:
    """Serialize cooperating processes using a private owner-only lock file."""
    import fcntl

    parent = fd = None
    try:
        path = Path(path)
        parent = _open_directory(path.parent)
        fd = os.open(
            path.name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent
        )
        _file_info(os.fstat(fd))
        mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        try:
            fcntl.flock(fd, mode if blocking else mode | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PathError("state_lock_busy") from None
        yield
    except PathError:
        raise
    except OSError:
        raise PathError("state_lock_failed") from None
    finally:
        if fd is not None:
            os.close(fd)
        if parent is not None:
            os.close(parent)


def ensure_private_dir(path: Path) -> Path:
    """Create checked private directories for a state or preferences subtree."""
    try:
        path = Path(path)
        fd = _open_directory(path, create=True)
        os.close(fd)
        return path
    except PathError:
        raise
    except (OSError, ValueError, TypeError):
        raise PathError() from None
