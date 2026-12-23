import json
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX executable bit")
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


@pytest.mark.skipif(sys.platform == "win32", reason="requires symlink permissions")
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


def _fixture_exe(path, machine):
    import struct

    path.parent.mkdir(parents=True, exist_ok=True)
    data = bytearray(512)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 128)
    struct.pack_into("<4sHHIIIHHH", data, 128, b"PE\0\0", machine, 2, 0, 0, 0, 240, 2, 0x20B)
    struct.pack_into("<H", data, 128 + 24 + 68, 3)
    path.write_bytes(data)
    return path


def test_single_marketplace_entry_and_arch_specific_windows_zips(tmp_path):
    amd = _fixture_exe(tmp_path / "amd/telegram-local.exe", 0x8664)
    arm = _fixture_exe(tmp_path / "arm/telegram-local.exe", 0xAA64)
    launcher = _fixture_exe(tmp_path / "launch.exe", 0x8664)
    stage = tmp_path / "one plugin"
    output = tmp_path / "dist"
    result = subprocess.run([
        sys.executable, str(ROOT / "scripts/package_codex.py"),
        "--runtime", f"windows-x64={amd}", "--runtime", f"windows-arm64={arm}",
        "--windows-launcher", str(launcher), "--stage", str(stage), "--output", str(output),
    ], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    servers = json.loads((stage / "mcp.json").read_text())["mcpServers"]
    assert list(servers) == ["telegram-local"]
    assert servers["telegram-local"]["command"] == "./runtime/launch"
    assert (stage / "runtime/launch.exe").read_bytes() == launcher.read_bytes()
    if sys.platform != "win32":
        assert (stage / "runtime/launch.exe").stat().st_mode & 0o111
        assert (stage / "runtime/launch").stat().st_mode & 0o111
    assert (stage / "runtime/launch").is_file()
    for arch, exe in (("x64", amd), ("arm64", arm)):
        name = f"runtime/windows-{arch}/telegram-local.exe"
        assert (stage / name).read_bytes() == exe.read_bytes()
        with zipfile.ZipFile(next(output.glob(f"*-windows-{arch}.zip"))) as archive:
            root = "telegram-local-mcp/"
            # WindowsPath sorts case-insensitively. ZIP order must match a Unix build.
            assert archive.namelist() == sorted(archive.namelist())
            server = json.loads(archive.read(root + "mcp.json"))["mcpServers"]["telegram-local"]
            assert server["command"] == "./" + name
            assert server["args"] == ["serve"]
            assert [i for i in archive.namelist() if i.endswith(".exe")] == [root + name]
            assert archive.read(root + name) == exe.read_bytes()


def test_windows_packager_rejects_mislabeled_architecture(tmp_path):
    exe = _fixture_exe(tmp_path / "telegram-local.exe", 0x8664)
    result = subprocess.run([
        sys.executable, str(ROOT / "scripts/package_codex.py"),
        "--runtime", f"windows-arm64={exe}", "--output", str(tmp_path / "out"),
    ], capture_output=True, text=True, check=False)
    assert result.returncode == 1
    assert "PE" in result.stderr


def test_windows_stage_requires_selector_and_both_windows_binaries(tmp_path):
    exe = _fixture_exe(tmp_path / "telegram-local.exe", 0x8664)
    stage = tmp_path / "stage"
    result = subprocess.run([
        sys.executable, str(ROOT / "scripts/package_codex.py"),
        "--runtime", f"windows-x64={exe}", "--output", str(tmp_path / "out"),
        "--stage", str(stage),
    ], capture_output=True, text=True, check=False)
    assert result.returncode == 1
    assert "--windows-launcher" in result.stderr
    assert not stage.exists()


def test_smoke_checks_runtime_selection_and_rejects_other_commands(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import smoke_codex as smoke

    root = tmp_path / "тестовая папка"
    common = {"command": "./runtime/launch", "args": ["serve"], "cwd": "${PLUGIN_ROOT}"}
    for target in ("windows-arm64", "windows-x64"):
        launch, expected = smoke.launch_command(root, common, target)
        assert launch == [str(root / "runtime/launch.exe"), "serve"]
        assert expected == root / f"runtime/{target}/telegram-local.exe"
        direct = {**common, "command": "./runtime/windows-x64/telegram-local.exe"}
        launch, expected = smoke.launch_command(root, direct, target)
        assert expected == root / "runtime/windows-x64/telegram-local.exe"
        assert launch == [str(expected), "serve"]
        for unsafe in ({"command": "cmd"}, {"command": "./runtime/../foobar.exe"}, {"args": ["login"]}):
            with pytest.raises(ValueError):
                smoke.launch_command(root, {**common, **unsafe}, target)


def test_windows_ci_uses_packaged_selector_without_falling_back_to_another_cpu(
    tmp_path, monkeypatch
):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import smoke_codex as smoke

    launcher = _fixture_exe(tmp_path / "source/launch.exe", 0x8664)
    plugin = tmp_path / "plugin"
    _fixture_exe(plugin / "runtime/windows-arm64/telegram-local.exe", 0xAA64)
    with pytest.raises(ValueError):
        smoke.install_test_selector(plugin, launcher, "windows-x64")
    smoke.install_test_selector(plugin, launcher, "windows-arm64")
    assert (plugin / "runtime/launch.exe").read_bytes() == launcher.read_bytes()
    assert (plugin / "runtime/launch").read_bytes().startswith(b"#!/bin/sh")
    manifest = json.loads((plugin / "mcp.json").read_text())
    assert manifest["mcpServers"]["telegram-local"]["command"] == "./runtime/launch"
