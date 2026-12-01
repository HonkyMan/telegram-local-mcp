"""Keep the MCP SDK's wrappers from owning the bootloader's stdio handles."""

import os
import sys

from telegram_local_mcp.cli import main


def run() -> None:
    if sys.argv[1:] != ["serve"]:
        main()
        return
    original_stdin, original_stdout = sys.stdin, sys.stdout
    with (
        os.fdopen(os.dup(original_stdin.fileno()), "r", encoding="utf-8") as stdin,
        os.fdopen(os.dup(original_stdout.fileno()), "w", encoding="utf-8") as stdout,
    ):
        try:
            sys.stdin, sys.stdout = stdin, stdout
            main()
        finally:
            sys.stdin, sys.stdout = original_stdin, original_stdout


if __name__ == "__main__":
    run()
