"""Collect dependency notices for a built runtime using its bundle environment."""

import argparse
import re
import ssl
import sys
from importlib.metadata import distributions
from pathlib import Path
from urllib.request import urlopen

from cryptography.hazmat.backends.openssl import backend

NOTICE_NAME = re.compile(r"^(authors|copying|copyright|licen[cs]e|notice)([._-]|$)", re.IGNORECASE)


def upstream_notice(name: str, url: str, offline: Path | None) -> str:
    if offline:
        license_text = (offline / (name.replace(" ", "-") + ".txt")).read_text(
            encoding="utf-8"
        ).strip()
        if not license_text:
            raise ValueError(f"Missing notice for {name}")
    else:
        with urlopen(url, timeout=30) as response:
            license_text = response.read().decode("utf-8").strip()
    return f"{name} ({url})\n\n{license_text}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--offline", type=Path, help="Local CPython-VERSION.txt and OpenSSL-VERSION.txt")
    args = parser.parse_args()
    python_version = ".".join(map(str, sys.version_info[:3]))
    notices = [
        "Third-party notices from the Python environment used to build this runtime.",
        upstream_notice(
            f"CPython {python_version}",
            f"https://raw.githubusercontent.com/python/cpython/v{python_version}/LICENSE", args.offline,
        ),
    ]
    openssl_versions = {ssl.OPENSSL_VERSION, backend.openssl_version_text()}
    for version_text in sorted(openssl_versions):
        version = version_text.split()[1]
        notices.append(upstream_notice(
            f"OpenSSL {version}",
            f"https://raw.githubusercontent.com/openssl/openssl/openssl-{version}/LICENSE.txt", args.offline,
        ))
    for distribution in sorted(distributions(), key=lambda item: item.name.lower()):
        if distribution.name == "telegram-local-mcp":
            continue
        for path in sorted(distribution.files or ()):
            if NOTICE_NAME.match(path.name) or "licenses" in path.parts:
                content = path.locate().read_text(encoding="utf-8", errors="replace").strip()
                notices.append(f"{distribution.name} {distribution.version} / {path}\n\n{content}")
    args.output.write_text("\n\n".join(notices) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
