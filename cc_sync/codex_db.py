"""Register imported sessions in Codex's sqlite thread index.

Codex uses state_5.sqlite to track sessions for /resume. Without an entry
in the `threads` table, a session file on disk won't appear in the UI.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from cc_sync.constants import IMPORT_VERSION


def register_threads(db_path: Path, inserts: list[dict]) -> None:
    """Insert thread rows for imported sessions, skipping any that already exist."""
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()

    existing = set()
    try:
        existing = {r[0] for r in cur.execute("SELECT id FROM threads").fetchall()}
    except sqlite3.OperationalError:
        pass

    for row in inserts:
        if row["id"] in existing:
            continue
        cur.execute(
            """
            INSERT INTO threads (
                id, rollout_path, created_at, updated_at, source, model_provider,
                cwd, title, sandbox_policy, approval_mode, tokens_used,
                has_user_event, archived, cli_version, first_user_message, memory_mode
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["id"],
                row["rollout_path"],
                row["created_at"],
                row["updated_at"],
                "cli",
                "openai",  # codex filters by provider; must be "openai" to appear in /resume
                row["cwd"],
                row["title"],
                '{"type":"workspace-write"}',
                "on-request",
                0,      # tokens_used
                1,      # has_user_event
                0,      # archived
                IMPORT_VERSION,
                row["first_user_message"],
                "enabled",
            ),
        )

    conn.commit()
    conn.close()
