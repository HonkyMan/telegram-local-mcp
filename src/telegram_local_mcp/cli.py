"""Local CLI for profile management and human draft approval."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import unicodedata
from functools import partial

from .adapter import TelegramAdapter, account_binding
from .auth import AuthError, logout, require_local_tty
from .outbox import Outbox, OutboxError
from .paths import PathError
from .profile_flow import browser_setup, terminal_enroll
from .profiles import ProfileError, Profiles
from .vault import VaultError


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes unrecognized options, potentially including secrets.
        self.exit(2, "invalid_arguments; run telegram-local --help\n")


def display(value):
    rendered = json.dumps(value, ensure_ascii=False)
    return "".join(
        f"\\u{ord(c):04x}" if unicodedata.category(c).startswith("C") else c for c in rendered
    )


async def approve(draft_id):
    require_local_tty()
    profiles = Profiles()
    with profiles.lease() as active:
        credentials = active.vault.load()
        if credentials is None:
            raise OutboxError("not_initialized")
        binding = account_binding(credentials)
        root = active.root
        box = Outbox(root / "outbox", active.vault.local_key())
        draft = box.peek(draft_id)
        if draft["binding"] != binding:
            raise OutboxError("account_mismatch")
    print("Recipient:", display(draft["title"]), "chat_id:", display(draft["chat_id"]))
    print("Reply to:", draft["reply_to_id"])
    print("Exact message (JSON quoted; escapes are literal display of control characters):")
    print(display(draft["text"]))
    expected = "SEND " + draft_id[-8:]
    if input("Type " + expected + " to send once, anything else cancels: ").strip() != expected:
        print("Cancelled. Draft remains until expiry or discard.")
        return
    with profiles.lease() as active:
        credentials = active.vault.load()
        if credentials is None or active.root != root or account_binding(credentials) != binding:
            raise OutboxError("account_mismatch")
        claimed = box.claim(draft_id, binding)
        if claimed != draft:
            raise OutboxError("draft_changed_create_new_draft")
        try:
            async with asyncio.timeout(45):
                message_id = await TelegramAdapter(credentials).send_approved(claimed)
        except (Exception, asyncio.CancelledError, KeyboardInterrupt):  # noqa: BLE001 -- Never echo request errors.
            # The request may have reached Telegram. Never restore the draft or retry.
            raise OutboxError("send_outcome_unknown_check_telegram_before_new_draft") from None
    print(json.dumps({"sent": True, "message_id": message_id}))


def main(argv=None):
    from .browser_setup import BrowserSetupError

    logging.disable(logging.CRITICAL)
    parser = Parser(
        prog="telegram-local",
        description=(
            "Local Telegram Core API connector. Enter secrets in your local browser setup page "
            "or your own terminal."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True, parser_class=Parser)
    for name, help_text in [
        ("serve", "Start MCP over stdio; no network listener"),
        ("check-attachments", "Verify local attachment processing on generated data, offline"),
        ("status", "Show local setup status without secrets"),
        ("setup", "Open local browser setup for the first profile"),
        ("profiles", "List profile names and the current selection"),
        ("login", "Initialize the default profile from your own terminal"),
        ("profile-add", "Add a Telegram profile in the terminal or browser"),
        ("profile-switch", "Choose the active Telegram profile"),
        ("logout", "Revoke and remove the active profile"),
        ("forget-local", "Remove the active profile locally after remote revocation"),
        ("maintenance", "Apply bounded local personalization"),
        ("insights", "Show validated aggregate usage and preferences; no message content"),
        ("repair-learning", "Rebuild fixed guidance from validated preferences"),
        ("clear-outbox", "Delete all pending encrypted drafts"),
    ]:
        command = sub.add_parser(name, help=help_text)
        if name == "status":
            command.add_argument(
                "--verify-credentials", action="store_true",
                help="Check the native credential store with a timeout. May prompt for access.",
            )
        if name in ("profile-add", "profile-switch"):
            command.add_argument("name", nargs="?", help="Local profile name")
            command.add_argument("--browser", action="store_true", help="Open the local browser")
        if name in ("login", "profile-add"):
            command.add_argument(
                "--qr",
                action="store_true",
                help="Display a local QR for phone approval; no service-chat code required",
            )
    sub.add_parser("approve", help="Review and send a draft in your own terminal").add_argument(
        "draft_id"
    )
    sub.add_parser("discard", help="Delete one pending draft").add_argument("draft_id")
    args = parser.parse_args(argv)
    if args.command in ("profile-add", "profile-switch") and (
        args.browser == (args.name is not None) or (args.browser and getattr(args, "qr", False))
    ):
        parser.error("Provide a name or choose --browser")
    try:
        if args.command == "serve":
            from .server import serve

            serve()
        elif args.command=="check-attachments":
            from .preview import check_runtime

            print(json.dumps(check_runtime()))
        elif args.command == "status":
            from .service import Service
            from .worker import run_worker

            profiles = Profiles()

            with profiles.lease() as active:
                service = Service(None, None, active.root)
                verify = partial(run_worker, profiles, "verify") if args.verify_credentials else None
                status = asyncio.run(service.status(registered=active.registered, verify=verify))
                status["active_profile"] = active.name if status["initialized"] else None
            # A Windows pipe may use an ANSI code page that cannot encode local_cli.
            print(json.dumps(status, ensure_ascii=not sys.stdout.isatty()))
        elif args.command == "profiles":
            profiles = Profiles()
            with profiles.lease() as active:
                names = profiles.names()
                selected = active.name if active.name in names else None
            print(json.dumps({"profiles": names, "active_profile": selected}))
        elif args.command == "setup" or (
            args.command in ("profile-add", "profile-switch") and args.browser
        ):
            action = args.command.removeprefix("profile-")
            asyncio.run(browser_setup(Profiles(), action))
        elif args.command in ("login", "profile-add"):
            require_local_tty()
            name = args.name if args.command == "profile-add" else "default"
            asyncio.run(terminal_enroll(Profiles(), name, "qr" if args.qr else "code"))
            print(f"Profile saved: {name}. Run telegram-local profiles to see the active profile.")
        elif args.command == "profile-switch":
            require_local_tty()
            Profiles().select(args.name)
            print(f"Active profile: {args.name}")
        elif args.command == "logout":
            require_local_tty()
            with Profiles().lease(exclusive=True) as active:
                asyncio.run(logout(active.vault))
            print("Telegram session revoked and local profile removed.")
        elif args.command == "approve":
            asyncio.run(approve(args.draft_id))
        elif args.command == "forget-local":
            require_local_tty()
            print(
                "This deletes local credentials only. It DOES NOT revoke a live Telegram session."
            )
            print(
                "First revoke this session in Telegram Settings > Devices if it may still be active."
            )
            if (
                input(
                    "Type FORGET LOCAL to erase local credentials, anything else cancels: "
                ).strip()
                == "FORGET LOCAL"
            ):
                with Profiles().lease(exclusive=True) as active:
                    active.vault.delete()
                print("Local profile removed.")
            else:
                print("Cancelled.")
        elif args.command in ("maintenance", "insights", "repair-learning"):
            from .learning import Learning

            operations = {
                "maintenance": "maintain",
                "insights": "summary",
                "repair-learning": "repair",
            }
            with Profiles().lease() as active:
                result = getattr(Learning(active.root), operations[args.command])()
            print(json.dumps(result, ensure_ascii=not sys.stdout.isatty()))
        elif args.command in ("discard", "clear-outbox"):
            with Profiles().lease() as active:
                box = Outbox(active.root / "outbox", active.vault.local_key())
                if args.command == "discard":
                    box.discard(args.draft_id)
                else:
                    box.clear()
            print('{"ok": true}')
    except (AuthError, VaultError, PathError, OutboxError, ProfileError, BrowserSetupError) as exc:
        print(json.dumps({"ok": False, "error": exc.code}), file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print('{"ok": false, "error": "cancelled"}', file=sys.stderr)
        return 1
    except Exception:  # noqa: BLE001 -- CLI must not expose raw exception text or tracebacks.
        print('{"ok": false, "error": "operation_failed"}', file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
