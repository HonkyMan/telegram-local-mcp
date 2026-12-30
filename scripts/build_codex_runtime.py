"""Build the console executable in the target OS and Python architecture."""

import argparse
import os
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

from package_codex import PROJECT_ROOT, check_pe
from package_release import release_files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    windows = sys.platform == "win32"
    if windows:
        # platform.machine() can report the host CPU under x64 emulation.
        target = {"win-amd64": "windows-x64", "win-arm64": "windows-arm64"}.get(
            sysconfig.get_platform()
        )
        if target is None:
            parser.error("Use Windows CPython x64 or ARM64")
    with tempfile.TemporaryDirectory(prefix="telegram-build-") as work:
        options = [
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--console",
            "--name", "telegram-local", "--distpath", output, "--specpath", work,
            "--workpath", Path(work) / "build",
            "--collect-submodules", "keyring.backends", "--copy-metadata", "keyring",
            "--collect-binaries", "pypdfium2_raw", "--collect-data", "pypdfium2_raw",
            "--collect-data", "pypdfium2",
        ]
        # Do not let PyInstaller recursively collect local data from an editable install.
        for path in release_files(PROJECT_ROOT):
            if path.parent == PROJECT_ROOT / "src/telegram_local_mcp/setup_view":
                options += ["--add-data", f"{path}:telegram_local_mcp/setup_view"]
        if windows:
            options += ["--hidden-import", "win32cred", "--hidden-import", "win32timezone"]
        if sys.platform == "darwin" and (identity := os.getenv("TELEGRAM_CODE_SIGN_IDENTITY")):
            options += ["--codesign-identity", identity]
        subprocess.run([*options, "scripts/codex_frozen_entry.py"], cwd=PROJECT_ROOT, check=True)
    if windows:
        check_pe(output / "telegram-local.exe", target)
        print(f"Verified architecture: {target}")


if __name__ == "__main__":
    main()
