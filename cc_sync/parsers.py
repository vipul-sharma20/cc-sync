"""Read and extract conversations from Codex and Claude Code session files.

Both tools store sessions as JSONL (one JSON object per line). The formats
differ significantly, so each parser knows its own tool's schema and returns
a unified dict:

    {
        "session_id": str,
        "cwd": str,
        "conversation": [{"role": "user"|"assistant", "text": str, "ts": str}, ...],
        ...tool-specific metadata for dedup/filtering...
    }
"""

from __future__ import annotations

import json
from pathlib import Path


def parse_codex_session(path: Path) -> dict | None:
    """Parse a Codex CLI session rollout file.

    Codex sessions start with a `session_meta` entry, then interleave
    `event_msg` (user_message) and `response_item` (assistant output_text).
    """
    meta = None
    conversation: list[dict] = []

    for entry in _iter_jsonl(path):
        if entry.get("type") == "session_meta" and meta is None:
            meta = entry.get("payload", {})

        payload = entry.get("payload", {})
        ts = entry.get("timestamp", "")

        if entry.get("type") == "event_msg" and payload.get("type") == "user_message":
            text = payload.get("message", "")
            if text:
                conversation.append({"role": "user", "text": text, "ts": ts})

        elif entry.get("type") == "response_item" and payload.get("role") == "assistant":
            for block in payload.get("content") or []:
                if isinstance(block, dict) and block.get("type") == "output_text" and block.get("text"):
                    conversation.append({
                        "role": "assistant",
                        "text": block["text"],
                        "ts": ts,
                        "phase": payload.get("phase", ""),
                    })

    if not meta:
        return None

    return {
        "session_id": meta.get("id", ""),
        "cwd": meta.get("cwd", str(Path.home())),
        "originator": meta.get("originator", ""),
        "source_session_id": meta.get("source_session_id"),
        "conversation": conversation,
    }


def parse_claude_session(path: Path) -> dict | None:
    """Parse a Claude Code session JSONL file.

    Claude Code sessions don't have a dedicated meta line. Every entry carries
    `sessionId`, `version`, and `cwd`. Messages have `type: "user"` or
    `type: "assistant"` with content blocks.
    """
    first_entry = None
    conversation: list[dict] = []

    for entry in _iter_jsonl(path):
        if first_entry is None:
            first_entry = entry

        ts = entry.get("timestamp", "")
        etype = entry.get("type")

        if etype == "user" and entry.get("message", {}).get("role") == "user":
            content = _extract_claude_user_text(entry["message"])
            if content:
                conversation.append({"role": "user", "text": content, "ts": ts})

        elif etype == "assistant":
            texts = [
                block["text"]
                for block in entry.get("message", {}).get("content", [])
                if isinstance(block, dict) and block.get("type") == "text"
            ]
            if texts:
                conversation.append({"role": "assistant", "text": "\n\n".join(texts), "ts": ts})

    if not first_entry:
        return None

    return {
        "session_id": first_entry.get("sessionId", path.stem),
        "cwd": first_entry.get("cwd", str(Path.home())),
        "version": first_entry.get("version", ""),
        "source_id": first_entry.get("sourceId"),
        "conversation": conversation,
    }


def _extract_claude_user_text(message: dict) -> str:
    """Pull plain text from a Claude Code user message.

    Content is either a plain string or a list of typed blocks.
    """
    content = message.get("content", "")
    if isinstance(content, str):
        return content

    parts = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(block["text"])
        elif isinstance(block, str):
            parts.append(block)
    return "\n".join(parts)


def _iter_jsonl(path: Path):
    """Yield parsed JSON objects from a JSONL file, skipping bad lines."""
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue
