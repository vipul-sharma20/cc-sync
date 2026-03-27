"""Track which sessions have already been imported to avoid duplicates.

Each import embeds the source session ID:
  - Claude Code imports: `sourceId` field on every entry (first line is enough)
  - Codex imports: `source_session_id` in session_meta payload

These functions scan the target tool's data to collect already-imported source IDs.
"""

from __future__ import annotations

import json
from glob import glob
from pathlib import Path

from cc_sync.constants import IMPORT_ORIGINATOR, IMPORT_VERSION


def imported_source_ids_in_claude(claude_root: Path) -> set[str]:
    """Return codex session IDs that have already been imported into Claude Code."""
    ids: set[str] = set()
    projects = claude_root / "projects"
    if not projects.exists():
        return ids

    for fp in projects.glob("**/*.jsonl"):
        first = _read_first_line(fp)
        if not first:
            continue
        if first.get("version") == IMPORT_VERSION and first.get("sourceId"):
            ids.add(first["sourceId"])

    return ids


def imported_source_ids_in_codex(codex_root: Path) -> set[str]:
    """Return claude session IDs that have already been imported into Codex."""
    ids: set[str] = set()
    sessions = codex_root / "sessions"
    if not sessions.exists():
        return ids

    for fp in glob(str(sessions / "**" / "*.jsonl"), recursive=True):
        first = _read_first_line(Path(fp))
        if not first:
            continue
        if first.get("type") != "session_meta":
            continue
        payload = first.get("payload", {})
        if payload.get("originator") == IMPORT_ORIGINATOR and payload.get("source_session_id"):
            ids.add(payload["source_session_id"])

    return ids


def _read_first_line(path: Path) -> dict | None:
    with open(path) as f:
        line = f.readline().strip()
        if not line:
            return None
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            return None
