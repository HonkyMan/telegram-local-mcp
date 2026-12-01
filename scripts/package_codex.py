"""Package prebuilt Telegram runtimes for the Codex marketplace and ZIP import."""

import argparse
import json
import shutil
import stat
import tempfile
from pathlib import Path

from package_release import PROJECT_ROOT, release_metadata, write_archive

NAME = "telegram-local-mcp"
TARGETS = {"macos-arm64", "macos-x64", "linux-arm64", "linux-x64"}
SCHEMAS = "https://agent-plugins.org/schemas/1.0.0"


def parse_runtimes(items: list[str]) -> dict[str, Path]:
    runtimes = {}
    for item in items:
        target, _, raw_path = item.partition("=")
        if target not in TARGETS or target in runtimes or not raw_path:
            raise ValueError(f"Expected a unique TARGET=EXECUTABLE for {', '.join(sorted(TARGETS))}")
        path = Path(raw_path)
        mode = path.lstat().st_mode
        if not stat.S_ISREG(mode) or not mode & 0o111:
            raise ValueError(f"Expected a regular executable for {target}")
        runtimes[target] = path
    return runtimes


def write_json(path: Path, content: dict) -> None:
    path.write_text(json.dumps(content, indent=2) + "\n")


def assemble(source: Path, destination: Path, runtimes: dict[str, Path]) -> str:
    version, _, allowlist = release_metadata(source)
    legacy = json.loads((source / ".codex-plugin/plugin.json").read_text())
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
    write_json(
        destination / "mcp.json",
        {
            "$schema": f"{SCHEMAS}/mcp.schema.json",
            "mcpServers": {
                "telegram-local": {
                    "type": "stdio",
                    "command": "sh",
                    "args": ["${PLUGIN_ROOT}/scripts/codex-launch.sh", "serve"],
                    "cwd": "${PLUGIN_ROOT}",
                },
            },
        },
    )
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
    (destination / "scripts").mkdir()
    shutil.copyfile(launcher, destination / "scripts/codex-launch.sh")
    for name, runtime in sorted(runtimes.items()):
        target = destination / f"runtime/{name}/telegram-local"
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
    args = parser.parse_args()
    try:
        runtimes = parse_runtimes(args.runtime)
        if args.stage and (args.stage.exists() or args.stage.is_symlink()):
            raise ValueError(f"Stage destination already exists: {args.stage}")
        with tempfile.TemporaryDirectory(prefix="telegram-codex-") as workspace:
            plugin = Path(workspace) / NAME
            version = assemble(args.source.resolve(strict=True), plugin, runtimes)
            files = sorted(path for path in plugin.rglob("*") if path.is_file())
            for target in sorted(runtimes):
                entries = []
                for path in files:
                    relative = path.relative_to(plugin)
                    if relative.parts[0] != "runtime" or relative.parts[1] == target:
                        entries.append((f"{NAME}/{relative.as_posix()}", path))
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
