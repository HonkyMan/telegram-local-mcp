"""Use a private state directory for tests that pass tmp_path directly as a root."""
import sys

import pytest

if sys.platform == "win32":
    from telegram_local_mcp.paths import ensure_private_dir

    @pytest.fixture
    def tmp_path(tmp_path):
        return ensure_private_dir(tmp_path / "private")
