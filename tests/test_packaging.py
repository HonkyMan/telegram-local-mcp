"""Release content is deliberately selected, never a recursive checkout copy."""

from __future__ import annotations

import importlib.util
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/package_release.py"
SPEC = importlib.util.spec_from_file_location("telegram_release_packager", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
packaging = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(packaging)


class PackagingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="telegram-packaging-test-")
        self.root = Path(self.temporary.name) / "source"
        self.root.mkdir()
        for relative in packaging.REQUIRED_FILES:
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fixture\n")
        (self.root / ".codex-plugin/plugin.json").write_text(
            json.dumps({"name": "telegram-local-mcp", "version": "0.1.0"})
        )
        (self.root / "pyproject.toml").write_text(
            '[project]\nname = "telegram-local-mcp"\nversion = "0.1.0"\n'
        )

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def write(self, relative: str, content: str = "fixture") -> None:
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    def test_only_named_setup_view_assets_ship(self) -> None:
        view = "src/telegram_local_mcp/setup_view"
        names = {"index.html", "setup.css", "setup.js"}
        for name in names:
            self.write(f"{view}/{name}")
        self.write(f"{view}/local-preview.html", "LOCAL_PREVIEW_NOT_FOR_RELEASE")
        archive, _ = packaging.create_archive(self.root, Path(self.temporary.name))
        with zipfile.ZipFile(archive) as bundle:
            included = {Path(path).name for path in bundle.namelist() if f"/{view}/" in path}
        self.assertEqual(included, names)

    def offline_installer(self):
        """Keep the shell, copy, path checks, and entrypoint execution real."""
        for name in ("install.sh", "run.sh", "package_release.py"):
            target = self.root / "scripts" / name
            target.write_bytes((SCRIPT.parent / name).read_bytes())
            target.chmod(0o755)
        directory = Path(self.temporary.name) / "offline-bin"
        directory.mkdir(exist_ok=True)
        shim = directory / "shim.py"
        shim.write_text(
            "import pathlib, sys\n"
            "args=sys.argv[1:]\n"
            "if args[:2] == ['python', 'find']: print(sys.executable)\n"
            "elif args[0] == 'sync':\n"
            "    root=pathlib.Path(args[args.index('--project')+1])\n"
            "    entry=root/'.venv/bin/telegram-local'\n"
            "    entry.parent.mkdir(parents=True,exist_ok=True)\n"
            "    if not entry.exists():\n"
            "        entry.write_text('#!/bin/sh\\nexit 0\\n')\n"
            "        entry.chmod(0o700)\n"
        )
        uv = directory / "uv"
        uv.write_text(
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(shim))} "$@"\n'
        )
        uv.chmod(0o700)
        env = dict(os.environ, PATH=f"{directory}{os.pathsep}{os.environ['PATH']}")
        return env

    def install(self, prefix, env):
        return subprocess.run(
            ["sh", str(self.root / "scripts/install.sh"), "--prefix", str(prefix), "--no-register"],
            check=False,
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
        )

    def test_shared_installation_never_executes_existing_venv(self) -> None:
        env = self.offline_installer()
        prefix = Path(self.temporary.name) / "installed"
        first = self.install(prefix, env)
        self.assertEqual(first.returncode, 0, first.stderr)
        marker = Path(self.temporary.name) / "untrusted-code-executed"
        entry = prefix / "current/.venv/bin/telegram-local"
        entry.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\n")
        prefix.chmod(0o777)
        result = self.install(prefix, env)
        self.assertFalse(
            marker.exists(), "shared-prefix entrypoint executed before trust validation"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(prefix.stat().st_mode & 0o777, 0o777)

    def test_installer_rejects_shared_ancestor(self) -> None:
        env = self.offline_installer()
        parent = Path(self.temporary.name) / "shared"
        parent.mkdir(mode=0o777)
        parent.chmod(0o777)
        result = self.install(parent / "installed", env)
        self.assertNotEqual(result.returncode, 0, "world-writable parent accepted")
        self.assertFalse((parent / "installed").exists())

    def test_installer_rejects_symlinked_prefix_component(self) -> None:
        env = self.offline_installer()
        real = Path(self.temporary.name) / "real-parent"
        real.mkdir(mode=0o700)
        link = Path(self.temporary.name) / "linked-parent"
        link.symlink_to(real, target_is_directory=True)
        result = self.install(link / "installed", env)
        self.assertNotEqual(result.returncode, 0, "symlink parent accepted")
        self.assertFalse((real / "installed").exists())

    def test_installer_rejects_writable_existing_runtime(self) -> None:
        env = self.offline_installer()
        prefix = Path(self.temporary.name) / "installed"
        first = self.install(prefix, env)
        self.assertEqual(first.returncode, 0, first.stderr)
        entry = prefix / "current/.venv/bin/telegram-local"
        entry.chmod(0o777)
        marker = Path(self.temporary.name) / "untrusted-code-executed"
        entry.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\n")
        result = self.install(prefix, env)
        self.assertFalse(marker.exists(), "writable runtime entrypoint executed")
        self.assertNotEqual(result.returncode, 0)

    def test_installer_rejects_symlinked_bin_before_overwriting_target(self) -> None:
        env = self.offline_installer()
        prefix = Path(self.temporary.name) / "installed"
        prefix.mkdir(mode=0o700)
        foreign = Path(self.temporary.name) / "other-bin"
        foreign.mkdir(mode=0o700)
        target = foreign / "telegram-local"
        target.write_text("do not overwrite")
        (prefix / "bin").symlink_to(foreign, target_is_directory=True)
        result = self.install(prefix, env)
        self.assertEqual(target.read_text(), "do not overwrite")
        self.assertNotEqual(result.returncode, 0)

    def test_installer_secures_uv_lock_created_during_sync(self) -> None:
        env = self.offline_installer()
        shim = Path(self.temporary.name) / "offline-bin/shim.py"
        with shim.open("a") as output:
            output.write(
                "if args[0] == 'sync':\n"
                "    lock=root/'.venv/.lock'\n"
                "    lock.touch()\n"
                "    lock.chmod(0o666)\n"
            )
        prefix = Path(self.temporary.name) / "installed"
        result = self.install(prefix, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((prefix / "current/.venv/.lock").stat().st_mode & 0o777, 0o600)
        repeated = self.install(prefix, env)
        self.assertEqual(repeated.returncode, 0, repeated.stderr)

    def test_interpreter_link_cannot_hide_shared_target_with_parent_traversal(self) -> None:
        trusted = Path(self.temporary.name) / "trusted"
        shared = Path(self.temporary.name) / "shared"
        trusted.mkdir(mode=0o700)
        (shared / "subdirectory").mkdir(parents=True)
        shared.chmod(0o777)
        (trusted / "alias").symlink_to(shared / "subdirectory", target_is_directory=True)
        (trusted / "python").write_text("trusted interpreter")
        (shared / "python").write_text("untrusted interpreter")
        prefix = Path(self.temporary.name) / "installation"
        prefix.mkdir(mode=0o700)
        releases = prefix / "releases"
        releases.mkdir(mode=0o700)
        entry = releases / "0.1.0-fixture/.venv/bin/python"
        entry.parent.mkdir(parents=True, mode=0o700)
        entry.symlink_to(trusted / "alias/../python")
        self.assertEqual(entry.read_text(), "untrusted interpreter")
        with self.assertRaisesRegex(ValueError, "interpreter"):
            packaging.check_installation(prefix)

    def test_archive_omits_sessions_credentials_and_build_junk(self) -> None:
        secrets = [
            ".env",
            "credentials.json",
            "telegram.session",
            "state/account.json",
            "src/telegram_local_mcp/account.session",
            "src/telegram_local_mcp/__pycache__/leak.py",
            "docs/account.json",
            "skills/read/secrets.json",
            ".venv/bin/python",
            "build/lib/leak.py",
            ".git/config",
            "dist/old.zip",
            "scripts/debug-local.sh",
        ]
        for relative in secrets:
            self.write(relative, "NEVER_DISTRIBUTE_PRIVATE_STATE")
        self.write("skills/telegram-local/SKILL.md")
        self.write("docs/install.md")
        archive, checksum = packaging.create_archive(
            self.root, Path(self.temporary.name) / "output"
        )
        with zipfile.ZipFile(archive) as bundle:
            names = bundle.namelist()
            self.assertIn("telegram-local-mcp-0.1.0/skills/telegram-local/SKILL.md", names)
            self.assertIn("telegram-local-mcp-0.1.0/docs/install.md", names)
            self.assertFalse(
                any(b"NEVER_DISTRIBUTE_PRIVATE_STATE" in bundle.read(name) for name in names)
            )
            for relative in secrets:
                self.assertNotIn(f"telegram-local-mcp-0.1.0/{relative}", names)
        self.assertIn(archive.name, checksum.read_text())

    def test_archive_is_reproducible(self) -> None:
        one, _ = packaging.create_archive(self.root, Path(self.temporary.name) / "one")
        two, _ = packaging.create_archive(self.root, Path(self.temporary.name) / "two")
        self.assertEqual(one.read_bytes(), two.read_bytes())

    def test_allowed_symlink_is_rejected(self) -> None:
        outside = Path(self.temporary.name) / "secret.py"
        outside.write_text("private")
        (self.root / "src/telegram_local_mcp/leak.py").symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "non-regular"):
            packaging.release_files(self.root)

    def test_symlinked_source_directory_is_rejected(self) -> None:
        outside = Path(self.temporary.name) / "private"
        outside.mkdir()
        (self.root / "skills").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            packaging.release_files(self.root)

    def test_missing_lock_fails_release(self) -> None:
        (self.root / "uv.lock").unlink()
        with self.assertRaisesRegex(ValueError, "uv.lock"):
            packaging.release_files(self.root)

    def test_version_mismatch_fails_release(self) -> None:
        (self.root / "pyproject.toml").write_text(
            '[project]\nname = "telegram-local-mcp"\nversion = "9.9.9"\n'
        )
        with self.assertRaisesRegex(ValueError, "must match"):
            packaging.release_metadata(self.root)

    def test_stage_refuses_existing_directory(self) -> None:
        destination = Path(self.temporary.name) / "installed"
        packaging.stage_release(self.root, destination)
        with self.assertRaisesRegex(ValueError, "already exists"):
            packaging.stage_release(self.root, destination)

    def test_stage_excludes_runtime_state(self) -> None:
        self.write(".venv/bin/telegram-local", "private-environment")
        destination = Path(self.temporary.name) / "installed"
        packaging.stage_release(self.root, destination)
        self.assertTrue((destination / "src/telegram_local_mcp/__init__.py").is_file())
        self.assertFalse((destination / ".venv").exists())

    def test_installer_handles_spaces_and_keeps_runtime_out_of_source(self) -> None:
        """Run the real shell installer with an offline uv test double."""
        repository = SCRIPT.parent.parent
        for name in ("install.sh", "run.sh", "package_release.py"):
            target = self.root / "scripts" / name
            target.write_bytes((repository / "scripts" / name).read_bytes())
            target.chmod(0o755)
        self.write(".env", "NEVER_DISTRIBUTE_PRIVATE_STATE")
        fake_bin = Path(self.temporary.name) / "fake bin"
        fake_bin.mkdir()
        fake_script = fake_bin / "fake_uv.py"
        fake_script.write_text(
            "import json, os, pathlib, sys\n"
            "args = sys.argv[1:]\n"
            "with open(os.environ['TELEGRAM_TEST_UV_LOG'], 'a') as log:\n"
            "    log.write(json.dumps(args) + '\\n')\n"
            "if args[:2] == ['python', 'find']:\n"
            "    print(sys.executable)\n"
            "elif args[0] == 'sync':\n"
            "    root = pathlib.Path(args[args.index('--project') + 1])\n"
            "    entrypoint = root / '.venv/bin/telegram-local'\n"
            "    entrypoint.parent.mkdir(parents=True, exist_ok=True)\n"
            "    entrypoint.write_text('#!/bin/sh\\nprintf \\'%s\\\\n\\' \\\"$@\\\"\\n')\n"
            "    entrypoint.chmod(0o755)\n"
        )
        fake_uv = fake_bin / "uv"
        fake_uv.write_text(
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(fake_script))} "$@"\n'
        )
        fake_uv.chmod(0o755)
        uv_log = Path(self.temporary.name) / "uv.log"
        prefix = Path(self.temporary.name) / "user installation with spaces"
        env = dict(os.environ)
        env["PATH"] = f"{fake_bin}{os.pathsep}{env.get('PATH', '')}"
        env["TELEGRAM_TEST_UV_LOG"] = str(uv_log)
        command = [
            "sh",
            str(self.root / "scripts/install.sh"),
            "--prefix",
            str(prefix),
            "--no-register",
        ]
        first = subprocess.run(
            command, check=False, env=env, text=True, capture_output=True, timeout=30
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        second = subprocess.run(
            command, check=False, env=env, text=True, capture_output=True, timeout=30
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        catalog = json.loads((prefix / ".agents/plugins/marketplace.json").read_text())
        installed = prefix / catalog["plugins"][0]["source"]["path"]
        self.assertEqual((prefix / "current").resolve(), installed.resolve())
        self.assertFalse((installed / ".env").exists())
        self.assertFalse((self.root / ".venv").exists())
        calls = [json.loads(line) for line in uv_log.read_text().splitlines()]
        sync = next(call for call in calls if call[0] == "sync")
        self.assertTrue({"--frozen", "--no-dev", "--no-editable"}.issubset(sync))
        result = subprocess.run(
            [str(prefix / "bin/telegram-local"), "status"],
            check=False,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "status")


if __name__ == "__main__":
    unittest.main()
