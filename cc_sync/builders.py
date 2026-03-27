"""Construct session files in each tool's native format.

Each builder takes a list of conversation dicts and produces JSONL lines
ready to write to disk.
"""

from __future__ import annotations

import json
import uuid

from cc_sync.constants import IMPORT_ORIGINATOR, IMPORT_VERSION


def build_claude_session(
    conversation: list[dict],
    new_session_id: str,
    source_session_id: str,
    cwd: str,
) -> list[str]:
    """Build Claude Code JSONL from a conversation.

    Each line is either a type=user or type=assistant entry. The `sourceId`
    field on every entry stores the original Codex session ID for dedup.
    """
    lines = []
    prev_uuid = None

    for item in _merge_consecutive_assistant_msgs(conversation):
        msg_uuid = str(uuid.uuid4())
        role, text, ts = item["role"], item["text"], item.get("ts", "")

        common = {
            "parentUuid": prev_uuid,
            "isSidechain": False,
            "userType": "external",
            "cwd": cwd,
            "sessionId": new_session_id,
            "version": IMPORT_VERSION,
            "sourceId": source_session_id,
            "gitBranch": "HEAD",
            "uuid": msg_uuid,
            "timestamp": ts,
        }

        if role == "user":
            entry = {
                **common,
                "type": "user",
                "message": {"role": "user", "content": text},
                "todos": [],
                "permissionMode": "default",
            }
        else:
            entry = {
                **common,
                "type": "assistant",
                "slug": "cc-sync-import",
                "message": {
                    "model": "cc-sync-import",
                    "id": f"cc_sync_{msg_uuid[:8]}",
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "text", "text": text}],
                    "stop_reason": "end_turn",
                    "stop_sequence": None,
                    "usage": {
                        "input_tokens": 0,
                        "cache_creation_input_tokens": 0,
                        "cache_read_input_tokens": 0,
                        "output_tokens": 0,
                    },
                },
                "requestId": f"cc_sync_{new_session_id}_{msg_uuid[:8]}",
            }

        lines.append(_compact_json(entry))
        prev_uuid = msg_uuid

    return lines


def build_codex_session(
    conversation: list[dict],
    new_session_id: str,
    source_session_id: str,
    cwd: str,
    first_ts: str,
) -> list[str]:
    """Build Codex CLI JSONL from a conversation.

    Produces the session_meta header, then per-turn blocks of:
    task_started -> turn_context -> user message -> assistant response -> task_complete.

    The `source_session_id` in session_meta stores the original Claude Code
    session ID for dedup.
    """
    lines = [_compact_json({
        "timestamp": first_ts,
        "type": "session_meta",
        "payload": {
            "id": new_session_id,
            "timestamp": first_ts,
            "cwd": cwd,
            "originator": IMPORT_ORIGINATOR,
            "source_session_id": source_session_id,
            "cli_version": "0.0.0",
            "source": "cli",
            "model_provider": "openai",
            "base_instructions": {"text": "[Imported from Claude Code]"},
        },
    })]

    i = 0
    while i < len(conversation):
        if conversation[i]["role"] != "user":
            i += 1
            continue

        user_text = conversation[i]["text"]
        user_ts = conversation[i].get("ts", first_ts)
        turn_id = str(uuid.uuid4())

        lines.append(_task_started(user_ts, turn_id))
        lines.append(_turn_context(user_ts, turn_id, cwd))
        lines.append(_user_response_item(user_ts, user_text))
        lines.append(_user_event(user_ts, user_text))

        i += 1
        assistant_texts, assistant_ts = _collect_assistant_texts(conversation, i)
        i += len(assistant_texts)

        if assistant_texts:
            combined = "\n\n".join(assistant_texts)
            lines.append(_assistant_event(assistant_ts or user_ts, combined))
            lines.append(_assistant_response_item(assistant_ts or user_ts, combined))

        lines.append(_task_complete(assistant_ts or user_ts, turn_id, assistant_texts))

    return lines


def _collect_assistant_texts(conversation: list[dict], start: int) -> tuple[list[str], str]:
    """Gather consecutive assistant messages starting at `start`."""
    texts = []
    ts = ""
    i = start
    while i < len(conversation) and conversation[i]["role"] == "assistant":
        texts.append(conversation[i]["text"])
        ts = conversation[i].get("ts", ts)
        i += 1
    return texts, ts


def _merge_consecutive_assistant_msgs(conversation: list[dict]) -> list[dict]:
    """Collapse runs of consecutive assistant messages into one."""
    merged = []
    i = 0
    while i < len(conversation):
        if conversation[i]["role"] == "user":
            merged.append(conversation[i])
            i += 1
        elif conversation[i]["role"] == "assistant":
            texts, ts = [], conversation[i].get("ts", "")
            while i < len(conversation) and conversation[i]["role"] == "assistant":
                texts.append(conversation[i]["text"])
                ts = conversation[i].get("ts", ts)
                i += 1
            merged.append({"role": "assistant", "text": "\n\n".join(texts), "ts": ts})
        else:
            i += 1
    return merged


def _compact_json(obj: dict) -> str:
    return json.dumps(obj, separators=(",", ":"))


def _parse_date(ts: str) -> str:
    from datetime import datetime
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).strftime("%Y-%m-%d")
    except (ValueError, AttributeError):
        return datetime.now().strftime("%Y-%m-%d")


# Codex turn-level event factories

def _task_started(ts: str, turn_id: str) -> str:
    return _compact_json({"timestamp": ts, "type": "event_msg", "payload": {
        "type": "task_started", "turn_id": turn_id,
        "model_context_window": 200000, "collaboration_mode_kind": "default",
    }})


def _turn_context(ts: str, turn_id: str, cwd: str) -> str:
    return _compact_json({"timestamp": ts, "type": "turn_context", "payload": {
        "turn_id": turn_id, "cwd": cwd,
        "current_date": _parse_date(ts), "timezone": "UTC",
        "approval_policy": "on-request",
        "sandbox_policy": {
            "type": "workspace-write", "writable_roots": [],
            "network_access": False, "exclude_tmpdir_env_var": False,
            "exclude_slash_tmp": False,
        },
        "model": "cc-sync-import", "personality": "pragmatic",
        "collaboration_mode": {"mode": "default", "settings": {}},
        "realtime_active": False, "summary": "none",
        "user_instructions": "",
        "truncation_policy": {"mode": "tokens", "limit": 10000},
    }})


def _user_response_item(ts: str, text: str) -> str:
    return _compact_json({"timestamp": ts, "type": "response_item", "payload": {
        "type": "message", "role": "user",
        "content": [{"type": "input_text", "text": text}],
    }})


def _user_event(ts: str, text: str) -> str:
    return _compact_json({"timestamp": ts, "type": "event_msg", "payload": {
        "type": "user_message", "message": text,
        "images": [], "local_images": [], "text_elements": [],
    }})


def _assistant_event(ts: str, text: str) -> str:
    return _compact_json({"timestamp": ts, "type": "event_msg", "payload": {
        "type": "agent_message", "message": text, "phase": "final_answer",
    }})


def _assistant_response_item(ts: str, text: str) -> str:
    return _compact_json({"timestamp": ts, "type": "response_item", "payload": {
        "type": "message", "role": "assistant",
        "content": [{"type": "output_text", "text": text}],
        "phase": "final_answer",
    }})


def _task_complete(ts: str, turn_id: str, assistant_texts: list[str]) -> str:
    return _compact_json({"timestamp": ts, "type": "event_msg", "payload": {
        "type": "task_complete", "turn_id": turn_id,
        "last_agent_message": assistant_texts[-1][:200] if assistant_texts else "",
    }})
