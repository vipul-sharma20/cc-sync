"""Resolve data directories for both tools."""

from __future__ import annotations

import os
from pathlib import Path


def default_codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))


def default_claude_home() -> Path:
    return Path(os.environ.get("CLAUDE_HOME", Path.home() / ".claude"))


def claude_project_dir(cwd: str, claude_root: Path) -> Path:
    """Map a working directory to Claude Code's project path.

    Claude Code encodes the cwd by replacing '/' with '-':
        /Users/foo       -> -Users-foo
        /Users/foo/bar   -> -Users-foo-bar
    """
    return claude_root / "projects" / cwd.replace("/", "-")
