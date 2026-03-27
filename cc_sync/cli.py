"""CLI entry point."""

from __future__ import annotations

import argparse
from pathlib import Path

from cc_sync.commands import claude_to_codex, codex_to_claude, show_status
from cc_sync.paths import default_claude_home, default_codex_home


def main():
    parser = argparse.ArgumentParser(
        prog="cc-sync",
        description="Sync conversation history between Codex CLI and Claude Code",
    )

    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--codex-home", type=Path, default=None, help="Codex data dir (default: ~/.codex)")
    shared.add_argument("--claude-home", type=Path, default=None, help="Claude Code data dir (default: ~/.claude)")
    shared.add_argument("--dry-run", action="store_true", help="Preview without writing")

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("codex-to-claude", parents=[shared], help="Import Codex sessions into Claude Code")
    sub.add_parser("claude-to-codex", parents=[shared], help="Import Claude Code sessions into Codex")
    sub.add_parser("status", parents=[shared], help="Show current session counts")

    args = parser.parse_args()
    cx = args.codex_home or default_codex_home()
    cl = args.claude_home or default_claude_home()

    if args.command == "codex-to-claude":
        print(f"Codex -> Claude Code  ({cx} -> {cl})\n")
        codex_to_claude(cx, cl, args.dry_run)
    elif args.command == "claude-to-codex":
        print(f"Claude Code -> Codex  ({cl} -> {cx})\n")
        claude_to_codex(cx, cl, args.dry_run)
    elif args.command == "status":
        show_status(cx, cl)
