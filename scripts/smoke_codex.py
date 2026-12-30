"""Verify a platform ZIP through its real launcher and MCP stdio transport."""

import argparse
import hashlib
import json
import os
import platform
import queue
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath


def unpack(archive: Path, destination: Path) -> Path:
    checksum = archive.with_suffix(".zip.sha256").read_text()
    expected = f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n"
    if checksum != expected:
        raise ValueError("ZIP checksum mismatch")
    with zipfile.ZipFile(archive) as bundle:
        for item in bundle.infolist():
            relative = PurePosixPath(item.filename)
            mode = item.external_attr >> 16
            if (not relative.parts or relative.parts[0] != "telegram-local-mcp"
                    or ".." in relative.parts or not stat.S_ISREG(mode)
                    or "\\" in item.filename or ":" in item.filename):
                raise ValueError(f"Unexpected ZIP entry: {item.filename}")
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(bundle.read(item))
            target.chmod(stat.S_IMODE(mode))
    return destination / "telegram-local-mcp"


def reader(proc):
    """Windows select() works with sockets only. Drain stdout even between calls."""
    replies = queue.Queue()

    def pump():
        try:
            for line in proc.stdout:
                replies.put(line)
        finally:
            replies.put(None)

    threading.Thread(target=pump, daemon=True).start()
    return replies


def request(proc, replies, method, params, request_id=None, *, mcp=True):
    message = {"method": method, "params": params}
    if mcp:
        message["jsonrpc"] = "2.0"
    if request_id is not None:
        message["id"] = request_id
    proc.stdin.write(json.dumps(message).encode() + b"\n")
    proc.stdin.flush()
    if request_id is None:
        return None
    deadline = time.monotonic() + 45
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            line = replies.get(timeout=remaining)
        except queue.Empty:
            break
        if not line:
            error = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
            raise RuntimeError(f"Process stopped during {method}: {error}")
        response = json.loads(line)
        if response.get("id") != request_id:
            continue
        if "result" not in response:
            raise ValueError(f"Unexpected response to {method}: {response}")
        return response["result"]
    raise TimeoutError(f"Process did not respond to {method}")


def native_target():
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        # Inspect the OS, even when running x64 Python on Windows on Arm.
        process = wintypes.USHORT()
        native = wintypes.USHORT()
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        if not kernel.IsWow64Process2(wintypes.HANDLE(-1), ctypes.byref(process),
                                     ctypes.byref(native)):
            raise ctypes.WinError(ctypes.get_last_error())
        return {0xAA64: "windows-arm64", 0x8664: "windows-x64"}[native.value]
    system = {"darwin": "macos", "linux": "linux"}[sys.platform]
    arch = {"aarch64": "arm64", "arm64": "arm64", "x86_64": "x64"}[platform.machine()]
    return f"{system}-{arch}"


def launch_command(root: Path, mcp: dict, target: str) -> tuple[list[str], Path]:
    windows = target.startswith("windows-")
    command, args = mcp["command"], mcp["args"]
    if mcp.get("cwd") != "${PLUGIN_ROOT}":
        raise ValueError("Unexpected working directory")
    filename = "telegram-local.exe" if windows else "telegram-local"
    expected = root / "runtime" / target / filename
    if command == "./runtime/launch" and args == ["serve"]:
        launcher = "launch.exe" if windows else "launch"
        return [str(root / "runtime" / launcher), "serve"], expected
    if windows and args == ["serve"]:
        for name in ("windows-arm64", "windows-x64"):
            direct = f"./runtime/{name}/{filename}"
            if command == direct:
                expected = root / direct
                return [str(expected), "serve"], expected
    if not windows and command == "sh" and args == ["${PLUGIN_ROOT}/scripts/codex-launch.sh", "serve"]:
        return ["sh", str(root / "scripts/codex-launch.sh"), "serve"], expected
    raise ValueError("Unexpected packaged launch command")


def install_test_selector(plugin: Path, launcher: Path, target: str) -> None:
    """Run the real selector on CI with only the native server available."""
    from package_codex import PROJECT_ROOT, WINDOWS, check_pe, write_mcp

    runtime = plugin / "runtime"
    if target not in WINDOWS or not (runtime / target / "telegram-local.exe").is_file():
        raise ValueError(f"No native Windows runtime for {target}")
    check_pe(launcher, "windows-x64")
    shutil.copyfile(launcher, runtime / "launch.exe")
    shutil.copyfile(PROJECT_ROOT / "scripts/codex-launch.sh", runtime / "launch")
    write_mcp(plugin / "mcp.json", "./runtime/launch")


def isolated_env(state: Path):
    env = {
        "PATH": "/usr/bin:/bin",
        "TG_LOCAL_STATE_DIR": str(state),
        "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
    }
    if sys.platform == "win32":
        for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "APPDATA",
                    "LOCALAPPDATA", "PATHEXT", "COMSPEC"):
            if key in os.environ:
                env[key] = os.environ[key]
        env["PATH"] = str(Path(env["SYSTEMROOT"]) / "System32")
    return env


def smoke(plugin: Path, state: Path) -> str:
    manifest = json.loads((plugin / "plugin.json").read_text(encoding="utf-8"))
    mcp = json.loads((plugin / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]["telegram-local"]
    args, expected = launch_command(plugin, mcp, native_target())
    env = isolated_env(state)
    diagnostic = subprocess.run(
        [expected, "check-attachments"], cwd=plugin, env=env, capture_output=True, timeout=45, check=True
    )
    if diagnostic.stderr or not json.loads(diagnostic.stdout).get("encrypted_cache"):
        raise ValueError("Native attachment diagnostic failed")
    if sys.platform == "win32":
        # A redirected Windows console may default to a legacy code page.
        cli = subprocess.run([expected, "status"], cwd=plugin, env=env, capture_output=True,
                             timeout=45, check=True)
        if cli.stderr or Path(json.loads(cli.stdout)["local_cli"]) != expected:
            raise ValueError("The CLI did not preserve the installed Unicode path")
    with subprocess.Popen(
        args, cwd=plugin, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as proc:
        replies = reader(proc)
        try:
            request(proc, replies, "initialize", {
                "clientInfo": {"name": "telegram-release-smoke", "version": "1"},
                "capabilities": {},
                "protocolVersion": "2025-11-25",
            }, 1)
            request(proc, replies, "notifications/initialized", {})
            tools = {tool["name"] for tool in request(proc, replies, "tools/list", {}, 2)["tools"]}
            if not {
                "telegram_status", "telegram_open_setup", "telegram_prepare_reply",
                "telegram_get_attachment", "telegram_release_attachment", "telegram_cache_status",
                "telegram_cache_clear", "telegram_cache_configure",
            } <= tools:
                raise ValueError(f"Missing expected MCP tools: {sorted(tools)}")
            if {"approve", "send_message", "login", "execute"} & tools:
                raise ValueError("Unexpected privileged MCP tool")
            call = request(proc, replies, "tools/call", {"name": "telegram_status", "arguments": {}}, 3)
            status = call.get("structuredContent") or json.loads(call["content"][0]["text"])
            if (
                call.get("isError") or status["initialized"] is not None or status["network_checked"]
                or status["credential_check"] != "not_checked"
                or status["credential_store"] != "not_checked"
                or status["version"] != manifest["version"] or not status["browser_setup_available"]
                or Path(status["local_cli"]) != expected
            ):
                raise ValueError(f"Unexpected clean-install MCP status: {status}")
            probe = request(proc, replies, "tools/call", {
                "name": "telegram_status", "arguments": {"verify_credentials": True}
            }, 5)
            verified = probe.get("structuredContent") or json.loads(probe["content"][0]["text"])
            if (probe.get("isError") or verified["credential_check"] != "unavailable"
                    or verified["initialized"] is not None or verified["network_checked"]):
                raise ValueError("An unavailable store must not be reported as a missing session")
            auth_free = request(proc, replies, "tools/call",
                                {"name": "telegram_list_chats", "arguments": {"limit": 1}}, 4)
            if "credential_store_unavailable" not in json.dumps(auth_free):
                raise ValueError("Expected a clean failure with no credential backend")
            local = request(proc, replies, "tools/call",
                            {"name": "telegram_preferences", "arguments": {}}, 6)
            preferences = local.get("structuredContent") or json.loads(local["content"][0]["text"])
            if not preferences.get("ok"):
                raise ValueError("Local preferences failed after a credential error")
            cache = request(proc, replies, "tools/call", {"name": "telegram_cache_status", "arguments": {}}, 7)
            stats = cache.get("structuredContent") or json.loads(cache["content"][0]["text"])
            if not stats.get("ok") or stats["data"]["bytes"] or stats["data"]["policy"]["retention_days"] != 30:
                raise ValueError("Native attachment cache did not start with expected defaults")
            proc.stdin.close()
            code = proc.wait(timeout=15)
            errors = proc.stderr.read().decode()
            if code or errors:
                raise ValueError(f"MCP did not close cleanly (exit {code}): {errors}")
            return f"Telegram Local {status['version']}: {len(tools)} tools, {expected.parent.name}, clean stdio shutdown"
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def smoke_host(codex: Path, root: Path, *, check_call=False) -> str:
    config = root / "codex-profile"
    config.mkdir()
    market = root / ".agents/plugins/marketplace.json"
    market.parent.mkdir(parents=True)
    market.write_text(json.dumps({
        "name": "glimake-marketplace",
        "interface": {"displayName": "Glimake Marketplace"},
        "plugins": [{
            "name": "telegram-local-mcp",
            "source": {"source": "local", "path": "./telegram-local-mcp"},
            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
            "category": "Productivity",
        }],
    }))
    env = {**os.environ, **isolated_env(root / "codex-state"), "CODEX_HOME": str(config)}
    if sys.platform != "win32":
        # npm's Codex entry point uses /usr/bin/env node.
        env["PATH"] = os.environ["PATH"]
    with subprocess.Popen(
        [codex, "app-server", "--stdio"], cwd=root, env=env,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as host:
        replies = reader(host)

        def call(method, params, request_id=None):
            return request(host, replies, method, params, request_id, mcp=False)

        try:
            call("initialize", {
                "clientInfo": {"name": "telegram-release-smoke", "version": "1"},
                "capabilities": {"experimentalApi": True},
            }, 1)
            call("initialized", {})
            registration = call("marketplace/add", {"source": str(root)}, 2)
            if registration["marketplaceName"] != "glimake-marketplace":
                raise ValueError("Codex did not register the test marketplace")
            listing = call("plugin/list", {
                "cwds": [str(root)], "marketplaceKinds": ["local"], "forceRefetch": False,
            }, 8)
            plugin_id = "telegram-local-mcp@glimake-marketplace"
            cards = [item for catalog in listing["marketplaces"]
                     if catalog["name"] == "glimake-marketplace"
                     for item in catalog["plugins"] if item["id"] == plugin_id]
            if (listing.get("marketplaceLoadErrors") or len(cards) != 1
                    or cards[0]["installed"] or cards[0]["availability"] != "AVAILABLE"):
                raise ValueError("Expected one installable Telegram card in Glimake")
            selector = {"marketplacePath": str(market), "pluginName": "telegram-local-mcp"}
            call("plugin/install", selector, 3)
            detail = call("plugin/read", selector, 4)["plugin"]
            if detail["mcpServers"] != ["telegram-local"] or not detail["onboardingSkill"]:
                raise ValueError("Codex did not register both the bundled MCP and the setup skill")
            inventory = call("mcpServerStatus/list", {"serverName": "telegram-local"}, 5)["data"]
            matches = [item for item in inventory if item["pluginId"] == plugin_id]
            server = matches[0] if len(matches) == 1 else None
            if not server or server["toolsError"] or not {"telegram_status", "telegram_open_setup"} <= server["tools"].keys():
                reason = server.get("toolsError") if server else "missing server"
                raise ValueError(f"Codex could not discover the Telegram MCP tools: {reason}")
            summary = f"One Glimake card, Codex installed {len(server['tools'])} tools and the onboarding skill"
            if check_call:
                # Only on a disposable account. Host-forwarded MCP environment varies by version.
                session = call("thread/start", {"ephemeral": True, "cwd": str(root)}, 6)
                result = call("mcpServer/tool/call", {
                    "threadId": session["thread"]["id"], "server": server["name"],
                    "tool": "telegram_status", "arguments": {},
                }, 7)
                status = result.get("structuredContent") or json.loads(result["content"][0]["text"])
                installed = Path(status["local_cli"])
                plugin = root / "telegram-local-mcp"
                mcp = json.loads((plugin / "mcp.json").read_text(encoding="utf-8"))
                _, expected = launch_command(plugin, mcp["mcpServers"]["telegram-local"], native_target())
                if (result.get("isError") or status["initialized"] or status["network_checked"]
                        or not installed.is_relative_to(config)
                        or installed.parts[-3:] != expected.parts[-3:]):
                    raise ValueError("Unexpected runtime or profile in Codex")
                summary += f", telegram_status from {installed.parent.name}"
            return summary
        finally:
            host.stdin.close()
            try:
                host.wait(timeout=10)
            except subprocess.TimeoutExpired:
                host.terminate()
                host.wait(timeout=5)


@contextmanager
def workspace():
    temporary = tempfile.TemporaryDirectory(prefix="telegram smoke ")
    try:
        yield Path(temporary.name).resolve()
    finally:
        # Windows locks executable images until Codex's last MCP child has exited.
        # Retry only temporary locks and fail the smoke check on a leaked child.
        deadline = time.monotonic() + 15
        while True:
            try:
                temporary.cleanup()
                break
            except PermissionError:
                if sys.platform != "win32" or time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="Platform ZIP or staged marketplace tree")
    parser.add_argument("--codex", type=Path, help="Also check installation through this real Codex binary")
    parser.add_argument("--check-host-call", action="store_true",
                        help="Call telegram_status through Codex on a disposable test account")
    parser.add_argument("--windows-launcher", type=Path,
                        help="Also test this selector with a single native Windows ZIP on CI")
    arguments = parser.parse_args()
    if arguments.check_host_call and not arguments.codex:
        parser.error("--check-host-call requires --codex")
    with workspace() as root:
        if sys.platform == "win32":
            root /= "Проверка с пробелами"
            root.mkdir()
        if arguments.archive.is_dir():
            plugin = Path(shutil.copytree(arguments.archive, root / "telegram-local-mcp"))
        else:
            plugin = unpack(arguments.archive, root)
        print(smoke(plugin, root / "isolated-state"), flush=True)
        if arguments.windows_launcher:
            install_test_selector(plugin, arguments.windows_launcher, native_target())
            print(smoke(plugin, root / "selector-state"), flush=True)
        if arguments.codex:
            print(smoke_host(arguments.codex.resolve(strict=True), root,
                             check_call=arguments.check_host_call))
