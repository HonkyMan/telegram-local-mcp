"""Package prebuilt Telegram runtimes for the Codex marketplace and ZIP import."""

import argparse
import json
import shutil
import stat
import struct
import tempfile
from pathlib import Path

from package_release import PROJECT_ROOT, release_metadata, write_archive

NAME = "telegram-local-mcp"
WINDOWS = {"windows-x64": 0x8664, "windows-arm64": 0xAA64}
TARGETS = {"macos-arm64", "macos-x64", "linux-arm64", "linux-x64", *WINDOWS}
SCHEMAS = "https://agent-plugins.org/schemas/1.0.0"


def check_pe(path: Path, target: str) -> None:
    """Reject mislabeled, non-console and DLL artifacts before exporting them."""
    error = ValueError(f"Expected a PE32+ console executable for {target}")
    if not stat.S_ISREG(path.lstat().st_mode):
        raise error
    with path.open("rb") as stream:
        dos = stream.read(64)
        if len(dos) != 64 or dos[:2] != b"MZ":
            raise error
        stream.seek(struct.unpack_from("<I", dos, 60)[0])
        header = stream.read(94)
    if len(header) != 94 or header[:4] != b"PE\0\0":
        raise error
    machine = struct.unpack_from("<H", header, 4)[0]
    opt_size, flags, magic = struct.unpack_from("<HHH", header, 20)
    subsystem = struct.unpack_from("<H", header, 92)[0]
    if (machine != WINDOWS[target] or flags & 0x2002 != 2 or opt_size < 70
            or magic != 0x20B or subsystem != 3):
        raise error


def parse_runtimes(items: list[str]) -> dict[str, Path]:
    runtimes = {}
    for item in items:
        target, _, raw_path = item.partition("=")
        if target not in TARGETS or target in runtimes or not raw_path:
            raise ValueError(f"Expected a unique TARGET=EXECUTABLE for {', '.join(sorted(TARGETS))}")
        path = Path(raw_path)
        mode = path.lstat().st_mode
        if target in WINDOWS:
            check_pe(path, target)
        elif not stat.S_ISREG(mode) or not mode & 0o111:
            raise ValueError(f"Expected a regular executable for {target}")
        runtimes[target] = path
    return runtimes


def write_json(path: Path, content: dict) -> None:
    path.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8", newline="\n")


def write_mcp(path: Path, command: str, *args: str) -> None:
    write_json(path, {
        "$schema": f"{SCHEMAS}/mcp.schema.json",
        "mcpServers": {
            "telegram-local": {
                "type": "stdio", "command": command, "args": [*args, "serve"],
                "cwd": "${PLUGIN_ROOT}",
            },
        },
    })


def assemble(source: Path, destination: Path, runtimes: dict[str, Path],
             windows_launcher: Path | None) -> str:
    version, _, allowlist = release_metadata(source)
    legacy = json.loads((source / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
    manifest = {
        "$schema": f"{SCHEMAS}/plugin.schema.json",
        **{key: legacy[key] for key in ("name", "version", "description", "author", "license", "keywords")},
        "extensions": {
            "com.openai": {
                "requires_local_executor": True,
                "onboardingSkill": "./skills/telegram-setup/SKILL.md",
                "interface": legacy["interface"],
            },
        },
    }
    destination.mkdir(parents=True)
    write_json(destination / "plugin.json", manifest)
    write_mcp(destination / "mcp.json", "./runtime/launch")
    for path in allowlist:
        relative = path.relative_to(source)
        if (
            relative.parts[0] in {"assets", "skills"}
            or relative.as_posix() in {"LICENSE", "SECURITY.md"}
        ):
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
    launcher = source / "scripts/codex-launch.sh"
    if launcher.is_symlink() or not launcher.is_file():
        raise ValueError("Expected a regular Codex launcher script")
    launch = destination / "runtime/launch"
    launch.parent.mkdir()
    shutil.copyfile(launcher, launch)
    launch.chmod(0o755)
    if windows_launcher:
        check_pe(windows_launcher, "windows-x64")
        windows_entry = launch.with_suffix(".exe")
        shutil.copyfile(windows_launcher, windows_entry)
        windows_entry.chmod(0o755)
    for name, runtime in sorted(runtimes.items()):
        filename = "telegram-local.exe" if name in WINDOWS else "telegram-local"
        target = destination / "runtime" / name / filename
        target.parent.mkdir(parents=True)
        shutil.copyfile(runtime, target)
        target.chmod(0o755)
        notices = runtime.with_name("THIRD_PARTY_NOTICES.txt")
        if notices.is_symlink():
            raise ValueError(f"Expected a regular third-party notices file for {name}")
        if notices.exists():
            if not notices.is_file():
                raise ValueError(f"Expected a regular third-party notices file for {name}")
            shutil.copyfile(notices, target.with_name(notices.name))
    return version


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=PROJECT_ROOT)
    parser.add_argument("--runtime", action="append", required=True, metavar="TARGET=EXECUTABLE")
    parser.add_argument("--output", type=Path, default=PROJECT_ROOT / "dist")
    parser.add_argument("--stage", type=Path, help="Also export a complete marketplace plugin tree")
    parser.add_argument("--windows-launcher", type=Path, help="x64 selector for the shared plugin")
    args = parser.parse_args()
    try:
        runtimes = parse_runtimes(args.runtime)
        if (args.stage and runtimes.keys() & WINDOWS.keys()
                and (not args.windows_launcher or not WINDOWS.keys() <= runtimes.keys())):
            raise ValueError("A Windows stage needs both Windows runtimes and --windows-launcher")
        if args.stage and (args.stage.exists() or args.stage.is_symlink()):
            raise ValueError(f"Stage destination already exists: {args.stage}")
        with tempfile.TemporaryDirectory(prefix="telegram-codex-") as workspace:
            plugin = Path(workspace) / NAME
            version = assemble(args.source.resolve(strict=True), plugin, runtimes, args.windows_launcher)
            # Use the same case-sensitive member order on Windows and Unix.
            files = sorted(
                (path for path in plugin.rglob("*") if path.is_file()), key=Path.as_posix
            )
            for target in sorted(runtimes):
                entries = []
                mcp = Path(workspace) / "mcp.json"
                if target in WINDOWS:
                    write_mcp(mcp, f"./runtime/{target}/telegram-local.exe")
                else:
                    write_mcp(mcp, "sh", "${PLUGIN_ROOT}/scripts/codex-launch.sh")
                    entries.append((f"{NAME}/scripts/codex-launch.sh", plugin / "runtime/launch"))
                for path in files:
                    relative = path.relative_to(plugin)
                    if relative.parts[0] != "runtime" or relative.parts[1] == target:
                        src = mcp if relative.as_posix() == "mcp.json" else path
                        entries.append((f"{NAME}/{relative.as_posix()}", src))
                archive, checksum = write_archive(
                    args.output / f"{NAME}-codex-{version}-{target}.zip", entries
                )
                print(archive)
                print(checksum)
            if args.stage:
                shutil.copytree(plugin, args.stage)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"Codex release error: {error}\n")


if __name__ == "__main__":
    main()
