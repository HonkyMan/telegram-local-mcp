#!/usr/bin/env python3
"""Create a deterministic, allowlisted plugin archive; never copy local state."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import tomllib
import zipfile
from pathlib import Path, PurePosixPath

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SETUP_VIEW_FILES = frozenset(
    f"src/telegram_local_mcp/setup_view/{filename}"
    for filename in ("index.html", "setup.css", "setup.js")
)
EXACT_FILES = (
    frozenset(
        {
            ".codex-plugin/plugin.json",
            ".agents/plugins/marketplace.json",
            "assets/telegram-local.png",
            ".mcp.json",
            ".gitignore",
            "README.md",
            "LICENSE",
            "SECURITY.md",
            "CHANGELOG.md",
            "pyproject.toml",
            "uv.lock",
            "requirements.lock",
            "scripts/install.sh",
            "scripts/run.sh",
            "scripts/package_release.py",
            "scripts/check_release.py",
        }
    )
    | SETUP_VIEW_FILES
)
REQUIRED_FILES = (
    frozenset(
        {
            ".codex-plugin/plugin.json",
            ".agents/plugins/marketplace.json",
            ".mcp.json",
            "README.md",
            "LICENSE",
            "pyproject.toml",
            "uv.lock",
            "scripts/install.sh",
            "scripts/run.sh",
            "scripts/package_release.py",
            "src/telegram_local_mcp/__init__.py",
        }
    )
    | SETUP_VIEW_FILES
)
FORBIDDEN_PARTS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        ".env",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        "node_modules",
        "dist",
        "build",
        "state",
        "sessions",
        "credentials",
    }
)


def _installation_path(value: Path) -> Path:
    path = value.expanduser()
    if ".." in path.parts:
        raise ValueError("Unsafe installation path: parent traversal")
    if not path.is_absolute():
        path = Path.cwd() / path
    # These two root-owned operating-system aliases are not user-selected links.
    # Normalize only after inspecting the alias, never arbitrary prefix symlinks.
    if sys.platform == "darwin" and len(path.parts) > 1:
        alias = Path("/") / path.parts[1]
        expected = {Path("/var"): "/private/var", Path("/tmp"): "/private/tmp"}.get(alias)
        if expected is not None:
            info = alias.lstat()
            if (
                stat.S_ISLNK(info.st_mode)
                and info.st_uid == 0
                and os.readlink(alias) in {expected, expected.lstrip("/")}
            ):
                path = Path(expected).joinpath(*path.parts[2:])
    if path == Path("/"):
        raise ValueError("Unsafe installation root")
    return path


def _trusted_directory(info: os.stat_result, *, private: bool = False) -> None:
    mode = stat.S_IMODE(info.st_mode)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid()):
        raise ValueError("Unsafe installation directory owner or type")
    if private:
        if info.st_uid != os.getuid() or mode != 0o700:
            raise ValueError("Installation directories must be owned by you with mode 0700")
    elif mode & 0o022 and not (info.st_uid == 0 and info.st_mode & stat.S_ISVTX):
        # Root-owned sticky /tmp is safe only as an ancestor of our private root.
        raise ValueError("Unsafe installation directory: writable by another user")


def _open_install_directory(path: Path, *, create: bool = False, private: bool = False) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open("/", flags)
    try:
        _trusted_directory(os.fstat(descriptor))
        for index, component in enumerate(path.parts[1:]):
            try:
                child = os.open(component, flags, dir_fd=descriptor)
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(component, 0o700, dir_fd=descriptor)
                child = os.open(component, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
            _trusted_directory(
                os.fstat(descriptor), private=private and index == len(path.parts) - 2
            )
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _trusted_interpreter(path: Path) -> None:
    """Resolve standard venv links while checking every link parent and target."""
    remaining = list(path.parts[1:])
    current = Path("/")
    descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    links = 0
    try:
        _trusted_directory(os.fstat(descriptor))
        while remaining:
            name = remaining.pop(0)
            info = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
            if info.st_uid not in (0, os.getuid()):
                raise ValueError("Unsafe virtual environment interpreter owner")
            if stat.S_ISLNK(info.st_mode):
                links += 1
                if links > 40:
                    raise ValueError("Unsafe virtual environment interpreter link loop")
                target = Path(os.readlink(name, dir_fd=descriptor))
                if ".." in target.parts:
                    raise ValueError("Unsafe virtual environment interpreter parent traversal")
                target = target if target.is_absolute() else current / target
                # The link and its parent have already passed ownership checks.
                remaining = list(target.parts[1:]) + remaining
                os.close(descriptor)
                descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                current = Path("/")
            elif remaining:
                child = os.open(
                    name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor
                )
                _trusted_directory(os.fstat(child))
                os.close(descriptor)
                descriptor = child
                current /= name
            elif not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o022:
                raise ValueError("Unsafe virtual environment interpreter permissions or type")
    finally:
        os.close(descriptor)


def _check_install_tree(descriptor: int, root: Path, relative: Path = Path()) -> None:
    private_directories = {"releases", "bin", ".agents", ".agents/plugins"}
    for name in os.listdir(descriptor):
        child_path = relative / name
        info = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
        if info.st_uid != os.getuid():
            raise ValueError(f"Installation content is not owned by you: {child_path}")
        if stat.S_ISLNK(info.st_mode):
            if child_path == Path("current"):
                target = Path(os.readlink(name, dir_fd=descriptor))
                if (
                    target.is_absolute()
                    or len(target.parts) != 2
                    or target.parts[0] != "releases"
                    or ".." in target.parts
                ):
                    raise ValueError("Unsafe current release link")
                target_fd = _open_install_directory(root / target, private=True)
                os.close(target_fd)
            elif (
                len(child_path.parts) == 5
                and child_path.parts[0] == "releases"
                and child_path.parts[2:4] == (".venv", "bin")
                and name in {"python", "python3", "python3.12"}
            ):
                _trusted_interpreter(root / child_path)
            elif (
                len(child_path.parts) == 4
                and child_path.parts[0] == "releases"
                and child_path.parts[2:] == (".venv", "lib64")
                and os.readlink(name, dir_fd=descriptor) == "lib"
            ):
                target_fd = _open_install_directory(root / relative / "lib")
                os.close(target_fd)
            else:
                raise ValueError(f"Unexpected symlink in installation: {child_path}")
        elif stat.S_ISDIR(info.st_mode):
            if stat.S_IMODE(info.st_mode) & 0o022:
                raise ValueError(f"Installation content is writable by another user: {child_path}")
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            try:
                _trusted_directory(
                    os.fstat(child), private=child_path.as_posix() in private_directories
                )
                _check_install_tree(child, root, child_path)
            finally:
                os.close(child)
        elif not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o022:
            raise ValueError(f"Unsafe installation file permissions or type: {child_path}")


def check_installation(value: Path, *, create: bool = False) -> Path:
    """Reject shared or redirected installation code before writing or running it."""
    root = _installation_path(value)
    descriptor = _open_install_directory(root, create=create, private=True)
    try:
        _check_install_tree(descriptor, root)
    finally:
        os.close(descriptor)
    if create:
        for child in ("releases", "bin", ".agents", ".agents/plugins"):
            descriptor = _open_install_directory(root / child, create=True, private=True)
            os.close(descriptor)
    return root


def secure_uv_lock(value: Path) -> None:
    """uv creates its own lock as 0666; secure only that newly generated file."""
    release = _installation_path(value)
    parent = _open_install_directory(release / ".venv")
    descriptor = None
    try:
        try:
            descriptor = os.open(
                ".lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent
            )
        except FileNotFoundError:
            return
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError("Unsafe generated uv lock")
        os.fchmod(descriptor, 0o600)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(parent)


def is_allowed(relative: PurePosixPath) -> bool:
    """All additions require a deliberate extension of this allowlist."""
    if relative.is_absolute() or ".." in relative.parts:
        return False
    if any(part in FORBIDDEN_PARTS for part in relative.parts):
        return False
    if relative.as_posix() in EXACT_FILES:
        return True
    parts = relative.parts
    if parts[:2] == ("src", "telegram_local_mcp"):
        return relative.suffix == ".py" and not any(part.startswith(".") for part in parts[2:])
    if parts[0:1] == ("docs",):
        return len(parts) == 2 and relative.suffix == ".md" and not parts[1].startswith(".")
    if parts[0:1] == ("skills",):
        if any(part.startswith(".") for part in parts[1:]):
            return False
        return (len(parts) == 3 and relative.name == "SKILL.md") or (
            len(parts) >= 4 and parts[2] == "references" and relative.suffix == ".md"
        )
    if parts[0:1] == ("tests",):
        return len(parts) == 2 and relative.name.startswith("test_") and relative.suffix == ".py"
    if parts[:2] == (".github", "workflows"):
        return len(parts) == 3 and relative.suffix in {".yml", ".yaml"}
    return False


def release_files(source: Path) -> list[Path]:
    source = source.resolve(strict=True)
    files: list[Path] = []
    # Do not follow directory symlinks: even an allowed name must stay in this release.
    for current, directories, filenames in os.walk(source, followlinks=False):
        current_path = Path(current)
        for name in list(directories):
            child = current_path / name
            if name in FORBIDDEN_PARTS:
                directories.remove(name)
                continue
            if child.is_symlink():
                relative = child.relative_to(source)
                if relative.parts[0] in {
                    "src",
                    "docs",
                    "skills",
                    "assets",
                    "tests",
                    "scripts",
                    ".codex-plugin",
                    ".agents",
                    ".github",
                }:
                    raise ValueError(f"Refusing symlink in release source: {relative}")
                directories.remove(name)
        for name in filenames:
            child = current_path / name
            relative = child.relative_to(source)
            if not is_allowed(PurePosixPath(relative.as_posix())):
                continue
            if child.is_symlink() or not child.is_file():
                raise ValueError(f"Refusing non-regular release file: {relative}")
            files.append(child)
    files.sort(key=lambda path: path.relative_to(source).as_posix())
    actual = {path.relative_to(source).as_posix() for path in files}
    missing = sorted(REQUIRED_FILES - actual)
    if missing:
        raise ValueError(f"Missing required release files: {', '.join(missing)}")
    return files


def release_metadata(source: Path) -> tuple[str, str, list[Path]]:
    source = source.resolve(strict=True)
    files = release_files(source)
    manifest = json.loads((source / ".codex-plugin/plugin.json").read_text())
    version = manifest.get("version", "")
    if manifest.get("name") != "telegram-local-mcp" or not re.fullmatch(
        r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?", version
    ):
        raise ValueError("Invalid telegram-local-mcp plugin identity or version")
    project = tomllib.loads((source / "pyproject.toml").read_text())["project"]
    if project["name"] != "telegram-local-mcp" or project["version"] != version:
        raise ValueError("Python project and plugin manifest identities must match")
    digest = hashlib.sha256()
    for path in files:
        relative = path.relative_to(source).as_posix()
        digest.update(relative.encode("utf-8") + b"\0")
        digest.update(b"x\0" if path.stat().st_mode & 0o111 else b"-\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return version, digest.hexdigest(), files


def stage_release(source: Path, destination: Path) -> Path:
    """Copy selected regular files to a new directory, with normalized modes."""
    source = source.resolve(strict=True)
    _, _, files = release_metadata(source)
    if destination.exists() or destination.is_symlink():
        raise ValueError(f"Stage destination already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{destination.name}-", dir=destination.parent))
    try:
        for path in files:
            target = temporary / path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            target.chmod(0o755 if path.stat().st_mode & 0o111 else 0o644)
        temporary.rename(destination)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return destination


def write_archive(archive: Path, files: list[tuple[str, Path]]) -> tuple[Path, Path]:
    archive.parent.mkdir(parents=True, exist_ok=True)
    # Explicit entries prevent runtime files from entering even if the tree changes.
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
        for name, path in files:
            entry = zipfile.ZipInfo(name)
            entry.date_time = (2020, 1, 1, 0, 0, 0)
            entry.create_system = 3
            mode = 0o755 if path.stat().st_mode & 0o111 else 0o644
            entry.external_attr = (stat.S_IFREG | mode) << 16
            entry.compress_type = zipfile.ZIP_DEFLATED
            bundle.writestr(entry, path.read_bytes())
    archive.write_bytes(buffer.getvalue())
    checksum = archive.with_suffix(".zip.sha256")
    checksum.write_text(f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n")
    return archive, checksum


def create_archive(source: Path, output: Path) -> tuple[Path, Path]:
    source = source.resolve(strict=True)
    version, _, files = release_metadata(source)
    stem = f"telegram-local-mcp-{version}"
    entries = [(f"{stem}/{path.relative_to(source).as_posix()}", path) for path in files]
    return write_archive(output / f"{stem}.zip", entries)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=PROJECT_ROOT)
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument(
        "--stage", type=Path, help="Copy an allowlisted release to a new directory"
    )
    operation.add_argument(
        "--release-id", action="store_true", help="Print VERSION-CONTENTHASH for installation"
    )
    operation.add_argument(
        "--prepare-install-root", type=Path, help="Create/check a private trusted installation root"
    )
    operation.add_argument(
        "--check-install-root",
        type=Path,
        help="Check existing installation ownership, paths, and permissions",
    )
    operation.add_argument(
        "--secure-uv-lock",
        type=Path,
        help="Secure uv's generated lock after syncing a trusted release",
    )
    parser.add_argument("--output", type=Path, default=PROJECT_ROOT / "dist")
    args = parser.parse_args()
    try:
        if args.secure_uv_lock:
            secure_uv_lock(args.secure_uv_lock)
        elif args.prepare_install_root:
            print(check_installation(args.prepare_install_root, create=True))
        elif args.check_install_root:
            print(check_installation(args.check_install_root))
        elif args.release_id:
            version, digest, _ = release_metadata(args.source)
            print(f"{version}-{digest[:16]}")
        elif args.stage:
            print(stage_release(args.source, args.stage))
        else:
            archive, checksum = create_archive(args.source, args.output)
            print(archive)
            print(checksum)
    except (ValueError, KeyError, OSError, json.JSONDecodeError, tomllib.TOMLDecodeError) as error:
        parser.exit(1, f"Release error: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
