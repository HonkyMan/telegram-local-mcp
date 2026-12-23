"""Per-user state. Choose the OS backend before any access to profile data."""

import os
from pathlib import Path

from platformdirs import user_state_dir

from ._path_error import PathError

if os.name == "nt":
    from . import _paths_windows as _backend
else:
    from . import _paths_posix as _backend

ensure_private_dir = _backend.ensure_private_dir
secure_read = _backend.secure_read
secure_write = _backend.secure_write
secure_delete = _backend.secure_delete
advisory_lock = _backend.advisory_lock


def state_dir() -> Path:
    try:
        override = os.environ.get("TG_LOCAL_STATE_DIR")
        location = override or user_state_dir("telegram-local-mcp", appauthor=False)
        return ensure_private_dir(Path(location).expanduser())
    except PathError:
        raise
    except (OSError, ValueError, TypeError, RuntimeError):
        raise PathError() from None
