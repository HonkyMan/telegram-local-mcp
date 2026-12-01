import json
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_codex_archive_has_runnable_self_contained_layout(tmp_path):
    binary = tmp_path / "binary"
    binary.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
    binary.chmod(0o755)
    notices = tmp_path / "THIRD_PARTY_NOTICES.txt"
    notices.write_text("Runtime notices\n")
    output = tmp_path / "dist"
    result = subprocess.run(
        [
            sys.executable, str(ROOT / "scripts/package_codex.py"),
            "--runtime", f"macos-arm64={binary}", "--output", str(output),
        ],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    archive = next(output.glob("*-macos-arm64.zip"))
    with zipfile.ZipFile(archive) as bundle:
        names = set(bundle.namelist())
        prefix = "telegram-local-mcp/"
        manifest = json.loads(bundle.read(prefix + "plugin.json"))
        mcp = json.loads(bundle.read(prefix + "mcp.json"))["mcpServers"]["telegram-local"]
        assert manifest["name"] == "telegram-local-mcp"
        interface = manifest["extensions"]["com.openai"]["interface"]
        for field in ("logo", "logoDark", "composerIcon"):
            icon = Path(interface[field])
            assert icon == Path("assets/telegram-local.png")
            assert bundle.read(prefix + icon.as_posix()) == (ROOT / icon).read_bytes()
        assert manifest["extensions"]["com.openai"]["requires_local_executor"] is True
        assert manifest["extensions"]["com.openai"]["onboardingSkill"] == "./skills/telegram-setup/SKILL.md"
        assert mcp["command"] == "sh"
        assert mcp["args"] == ["${PLUGIN_ROOT}/scripts/codex-launch.sh", "serve"]
        assert bundle.getinfo(prefix + "runtime/macos-arm64/telegram-local").external_attr >> 16 == (
            stat.S_IFREG | 0o755
        )
        assert bundle.read(prefix + "runtime/macos-arm64/THIRD_PARTY_NOTICES.txt") == notices.read_bytes()
        assert prefix + "skills/telegram-setup/SKILL.md" in names
        assert all(".venv" not in name and "install.sh" not in name for name in names)
    assert archive.with_suffix(".zip.sha256").is_file()


def test_packager_rejects_runtime_symlink(tmp_path):
    binary = tmp_path / "binary"
    binary.write_text("fixture")
    binary.chmod(0o755)
    link = tmp_path / "link"
    link.symlink_to(binary)
    result = subprocess.run(
        [
            sys.executable, str(ROOT / "scripts/package_codex.py"),
            "--runtime", f"macos-arm64={link}", "--output", str(tmp_path / "dist"),
        ],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 1
    assert "regular executable" in result.stderr
