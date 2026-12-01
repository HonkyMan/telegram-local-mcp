"""Verify a platform ZIP through its real launcher and MCP stdio transport."""

import argparse
import hashlib
import json
import os
import select
import stat
import subprocess
import tempfile
import zipfile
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
            if relative.parts[0] != "telegram-local-mcp" or ".." in relative.parts or not stat.S_ISREG(mode):
                raise ValueError(f"Unexpected ZIP entry: {item.filename}")
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(bundle.read(item))
            target.chmod(stat.S_IMODE(mode))
    return destination / "telegram-local-mcp"


def request(proc, method, params, request_id=None, *, mcp=True):
    message = {"method": method, "params": params}
    if mcp:
        message["jsonrpc"] = "2.0"
    if request_id is not None:
        message["id"] = request_id
    proc.stdin.write(json.dumps(message).encode() + b"\n")
    proc.stdin.flush()
    if request_id is None:
        return None
    while select.select([proc.stdout], [], [], 35)[0]:
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError(f"Process stopped during {method}")
        response = json.loads(line)
        if response.get("id") != request_id:
            continue
        if "result" not in response:
            raise ValueError(f"Unexpected response to {method}: {response}")
        return response["result"]
    raise TimeoutError(f"Process did not respond to {method}")


def smoke(plugin: Path, state: Path) -> str:
    manifest = json.loads((plugin / "plugin.json").read_text())
    mcp = json.loads((plugin / "mcp.json").read_text())["mcpServers"]["telegram-local"]
    if mcp["command"] != "sh" or mcp["args"] != ["${PLUGIN_ROOT}/scripts/codex-launch.sh", "serve"]:
        raise ValueError("Unexpected packaged launch command")
    args = [item.replace("${PLUGIN_ROOT}", str(plugin)) for item in [mcp["command"], *mcp["args"]]]
    env = {
        "PATH": "/usr/bin:/bin",
        "TG_LOCAL_STATE_DIR": str(state),
        "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
    }
    with subprocess.Popen(
        args, cwd=plugin, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        bufsize=0,
    ) as proc:
        try:
            request(proc, "initialize", {
                "clientInfo": {"name": "telegram-release-smoke", "version": "1"},
                "capabilities": {},
                "protocolVersion": "2025-11-25",
            }, 1)
            request(proc, "notifications/initialized", {})
            tools = {tool["name"] for tool in request(proc, "tools/list", {}, 2)["tools"]}
            if not {"telegram_status", "telegram_open_setup", "telegram_prepare_reply"} <= tools:
                raise ValueError(f"Missing expected MCP tools: {sorted(tools)}")
            if {"approve", "send_message", "login", "execute"} & tools:
                raise ValueError("Unexpected privileged MCP tool")
            call = request(proc, "tools/call", {"name": "telegram_status", "arguments": {}}, 3)
            status = call.get("structuredContent") or json.loads(call["content"][0]["text"])
            if (
                call.get("isError") or status["initialized"] or status["network_checked"]
                or status["version"] != manifest["version"] or not status["browser_setup_available"]
                or not Path(status["local_cli"]).is_relative_to(plugin / "runtime")
            ):
                raise ValueError(f"Unexpected clean-install MCP status: {status}")
            proc.stdin.close()
            code = proc.wait(timeout=15)
            errors = proc.stderr.read().decode()
            if code or errors:
                raise ValueError(f"MCP did not close cleanly (exit {code}): {errors}")
            return f"Telegram Local {status['version']}: {len(tools)} tools, clean stdio shutdown"
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def smoke_host(codex: Path, root: Path) -> str:
    config = root / "codex-profile"
    config.mkdir()
    market = root / ".agents/plugins/marketplace.json"
    market.parent.mkdir(parents=True)
    market.write_text(json.dumps({
        "name": "telegram-local-smoke",
        "plugins": [{
            "name": "telegram-local-mcp",
            "source": {"source": "local", "path": "./telegram-local-mcp"},
            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
            "category": "Productivity",
        }],
    }))
    env = {**os.environ, "CODEX_HOME": str(config)}
    with subprocess.Popen(
        [codex, "app-server", "--stdio"], cwd=root, env=env,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        bufsize=0,
    ) as host:
        def call(method, params, request_id=None):
            return request(host, method, params, request_id, mcp=False)

        try:
            call("initialize", {
                "clientInfo": {"name": "telegram-release-smoke", "version": "1"},
                "capabilities": {"experimentalApi": True},
            }, 1)
            call("initialized", {})
            registration = call("marketplace/add", {"source": str(root)}, 2)
            if registration["marketplaceName"] != "telegram-local-smoke":
                raise ValueError("Codex did not register the test marketplace")
            selector = {"marketplacePath": str(market), "pluginName": "telegram-local-mcp"}
            call("plugin/install", selector, 3)
            detail = call("plugin/read", selector, 4)["plugin"]
            if detail["mcpServers"] != ["telegram-local"] or not detail["onboardingSkill"]:
                raise ValueError("Codex did not register both the bundled MCP and the setup skill")
            inventory = call("mcpServerStatus/list", {"serverName": "telegram-local"}, 5)["data"]
            server = next((item for item in inventory if item["pluginId"] == "telegram-local-mcp@telegram-local-smoke"), None)
            if not server or server["toolsError"] or not {"telegram_status", "telegram_open_setup"} <= server["tools"].keys():
                raise ValueError("Codex could not start the installed Telegram MCP and discover its tools")
            return f"Codex installed the archive payload and discovered {len(server['tools'])} tools and the onboarding skill"
        finally:
            host.terminate()
            host.wait(timeout=5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--codex", type=Path, help="Also check installation through this real Codex binary")
    arguments = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="telegram smoke ") as directory:
        root = Path(directory).resolve()
        print(smoke(unpack(arguments.archive, root), root / "isolated-state"))
        if arguments.codex:
            print(smoke_host(arguments.codex.resolve(strict=True), root))
