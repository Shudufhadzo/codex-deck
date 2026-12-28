"""Codex Deck terminal entry point for Windows and macOS."""

import argparse
import asyncio
import subprocess
import sys
from pathlib import Path

# npm uses isolated mode, which removes both the project and site packages.
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "vendor"))
from deck import __version__, updates
from deck.app import LAYOUTS, MODES, VIEWS, Deck
from deck.library import chat_rows, import_chats
from deck.model import DEFAULT_EFFORT, ModelSpec
from deck.rpc import CodexError, Server, cli_version, sign_in_required, visible_models


async def check(models_only=False):
    server = Server(lambda _: None)
    try:
        await server.connect()
        print("DeepSeek", server.binary, flush=True)
        if await sign_in_required(server):
            raise CodexError("Set DEEPSEEK_API_KEY, then retry.")
        listing = await visible_models(server)
        print("Connected. Available models", len(listing))
        if models_only:
            for row in listing:
                name = row.get("model") or row["id"]
                levels = ", ".join(ModelSpec.from_row(row).levels) or "model default"
                print(f"  {name}    {row.get('displayName') or name}    {levels}")
            return
        rows = await server.recent(limit=4)
        print("Recent local chats (up to four)", len(rows["data"]))
        print("ChatGPT snapshots", len(chat_rows()))
    finally:
        await server.close()


def main():
    parser = argparse.ArgumentParser(
        prog="deepseek-deck",
        description="Parallel DeepSeek agent sessions in an adaptive terminal grid. Press F1 in the app for controls.",
        epilog="Account: export DEEPSEEK_API_KEY (or write ~/.deepseek-deck/config.json with {\"api_key\": ...}).",
    )
    parser.add_argument("project", type=Path, nargs="?", default=Path.cwd())
    parser.add_argument("--mode", choices=MODES, default="auto")
    parser.add_argument("--layout", choices=LAYOUTS)
    interface = parser.add_mutually_exclusive_group()
    interface.add_argument("--gui", action="store_true", help="open the native Windows or Mac app")
    interface.add_argument("--native-stdio", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--commands", choices=VIEWS)
    parser.add_argument("--model", default="")
    parser.add_argument(
        "--effort",
        default=DEFAULT_EFFORT,
        type=str.lower,
        help="preferred reasoning level for new panes (default high)",
    )
    parser.add_argument("--read-only", action="store_true", help="use Codex's read-only sandbox")
    parser.add_argument(
        "--latest", action="store_true", help="fill free panes from your recent Codex sessions"
    )
    parser.add_argument(
        "--session",
        action="append",
        default=[],
        help="load a local thread ID, repeat for more panes",
    )
    parser.add_argument(
        "--chats", action="store_true", help="fill free panes with recent ChatGPT copies"
    )
    parser.add_argument(
        "--import-chatgpt", type=Path, metavar="ZIP_OR_JSON", help="import ChatGPT export and exit"
    )
    setup = parser.add_mutually_exclusive_group()
    setup.add_argument(
        "--setup",
        action="store_true",
        help="check Deck and Python locally without starting a session",
    )
    setup.add_argument(
        "--connect-browser",
        action="store_true",
        help="register the optional local ChatGPT browser reader for this user",
    )
    setup.add_argument(
        "--disconnect-browser",
        action="store_true",
        help="remove this installation's browser registration",
    )
    parser.add_argument(
        "--check", action="store_true", help="verify the local connector without sending a prompt"
    )
    parser.add_argument(
        "--models", action="store_true", help="show the selected CLI and all models available in F7"
    )
    parser.add_argument("--version", action="version", version="Codex Deck " + __version__)
    parser.add_argument(
        "--check-update", action="store_true", help="check npm for a newer Deck version"
    )
    args = parser.parse_args()
    project = args.project.expanduser().resolve()
    if not project.is_dir():
        parser.error("Choose a valid project folder.")
    try:
        if args.check_update:
            updates.report()
        elif args.setup:
            print(f"Codex Deck {__version__} is ready with Python {sys.version.split()[0]}.")
            print("Sign in once with codex-deck login if needed. Run codex-deck --check to verify your connection.")
        elif args.connect_browser or args.disconnect_browser:
            from follow import register, unregister

            if args.connect_browser:
                register()
            else:
                unregister()
        elif args.import_chatgpt:
            print("Imported conversations", import_chats(args.import_chatgpt))
        elif args.check or args.models:
            asyncio.run(check(models_only=args.models))
        elif args.gui:
            from deck.native import launch
            launch(project, args)
        elif args.native_stdio:
            from deck.graphic import run
            try:
                asyncio.run(run(str(project), args))
            except KeyboardInterrupt:
                pass
        else:
            release = Deck(
                str(project),
                layout=args.layout,
                mode=args.mode,
                commands=args.commands,
                model=args.model,
                effort=args.effort,
                latest=args.latest,
                sessions=args.session,
                read_only=args.read_only,
                chats=args.chats,
            ).run()
            if isinstance(release, updates.Release):
                try:
                    updates.install(release)
                except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
                    parser.exit(1, f"Update failed. {exc}\nCheck with codex-deck --check-update.\n")
    except (RuntimeError, ValueError, OSError) as exc:
        parser.exit(1, f"Codex Deck: {exc}\n")


if __name__ == "__main__":
    main()
