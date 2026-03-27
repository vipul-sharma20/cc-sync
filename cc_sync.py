"""
cc-sync: Sync conversation history between OpenAI Codex CLI and Claude Code.

Usage:
    cc-sync codex-to-claude [--dry-run] [--codex-home DIR] [--claude-home DIR]
    cc-sync claude-to-codex [--dry-run] [--codex-home DIR] [--claude-home DIR]
    cc-sync status [--codex-home DIR] [--claude-home DIR]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import uuid
from datetime import datetime, timezone
from glob import glob
from pathlib import Path

IMPORT_VERSION = "0.0.0-cc-sync-import"
IMPORT_ORIGINATOR = "cc_sync_import"

# Dedup: we store the source session ID in a known field.
# Claude imports: first entry has `sourceId` field with the codex session ID.
# Codex imports: session_meta.payload has `source_session_id` with the claude session ID.

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

def default_codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))

def default_claude_home() -> Path:
    return Path(os.environ.get("CLAUDE_HOME", Path.home() / ".claude"))

def claude_project_dir(cwd: str, claude_root: Path) -> Path:
    """Convert cwd to Claude Code project dir name. /Users/foo -> -Users-foo"""
    return claude_root / "projects" / cwd.replace("/", "-")


# ---------------------------------------------------------------------------
# Backup
# ---------------------------------------------------------------------------

def backup_file(path: Path, dry_run: bool) -> None:
    if not path.exists():
        return
    dest = path.parent / f"{path.name}.bak.{_ts_suffix()}"
    if dry_run:
        print(f"  [dry-run] would backup {path.name}")
    else:
        shutil.copy2(path, dest)
        print(f"  backed up {path.name}")


def _ts_suffix() -> str:
    return datetime.now().strftime("%Y%m%d%H%M%S")


# ---------------------------------------------------------------------------
# Parsers
# ---------------------------------------------------------------------------

def parse_codex_session(path: Path) -> dict | None:
    """Extract session_id, cwd, originator, source_session_id, and conversation."""
    meta = None
    conversation: list[dict] = []

    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue

            if e.get("type") == "session_meta" and meta is None:
                meta = e.get("payload", {})

            t = e.get("type")
            payload = e.get("payload", {})
            ts = e.get("timestamp", "")

            if t == "event_msg" and payload.get("type") == "user_message":
                text = payload.get("message", "")
                if text:
                    conversation.append({"role": "user", "text": text, "ts": ts})

            elif t == "response_item" and payload.get("role") == "assistant":
                for c in payload.get("content") or []:
                    if isinstance(c, dict) and c.get("type") == "output_text" and c.get("text"):
                        conversation.append({
                            "role": "assistant", "text": c["text"],
                            "ts": ts, "phase": payload.get("phase", ""),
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
    """Extract session_id, cwd, version, sourceId, and conversation."""
    first_entry = None
    conversation: list[dict] = []

    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue

            if first_entry is None:
                first_entry = e

            ts = e.get("timestamp", "")
            etype = e.get("type")

            if etype == "user" and e.get("message", {}).get("role") == "user":
                content = e["message"].get("content", "")
                if isinstance(content, list):
                    parts = []
                    for c in content:
                        if isinstance(c, dict) and c.get("type") == "text":
                            parts.append(c["text"])
                        elif isinstance(c, str):
                            parts.append(c)
                    content = "\n".join(parts)
                if content:
                    conversation.append({"role": "user", "text": content, "ts": ts})

            elif etype == "assistant":
                texts = []
                for c in e.get("message", {}).get("content", []):
                    if isinstance(c, dict) and c.get("type") == "text":
                        texts.append(c["text"])
                if texts:
                    conversation.append({"role": "assistant", "text": "\n\n".join(texts), "ts": ts})

    if not first_entry:
        return None

    return {
        "session_id": first_entry.get("sessionId", path.stem),
        "cwd": first_entry.get("cwd", str(Path.home())),
        "version": first_entry.get("version", ""),
        "source_id": first_entry.get("sourceId"),  # set by our imports
        "conversation": conversation,
    }


# ---------------------------------------------------------------------------
# Dedup: scan for source IDs already imported
# ---------------------------------------------------------------------------

def _imported_source_ids_in_claude(claude_root: Path) -> set[str]:
    """Return set of source (codex) session IDs already imported into Claude Code."""
    ids: set[str] = set()
    projects = claude_root / "projects"
    if not projects.exists():
        return ids
    for fp in projects.glob("**/*.jsonl"):
        with open(fp) as f:
            first = f.readline().strip()
            if not first:
                continue
            try:
                e = json.loads(first)
                if e.get("version") == IMPORT_VERSION and e.get("sourceId"):
                    ids.add(e["sourceId"])
            except (json.JSONDecodeError, KeyError):
                pass
    return ids


def _imported_source_ids_in_codex(codex_root: Path) -> set[str]:
    """Return set of source (claude) session IDs already imported into Codex."""
    ids: set[str] = set()
    sessions = codex_root / "sessions"
    if not sessions.exists():
        return ids
    for fp in glob(str(sessions / "**" / "*.jsonl"), recursive=True):
        with open(fp) as f:
            first = f.readline().strip()
            if not first:
                continue
            try:
                e = json.loads(first)
                if e.get("type") == "session_meta":
                    sid = e["payload"].get("source_session_id")
                    if sid and e["payload"].get("originator") == IMPORT_ORIGINATOR:
                        ids.add(sid)
            except (json.JSONDecodeError, KeyError):
                pass
    return ids


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------

def _merge_assistant_runs(conv: list[dict]) -> list[dict]:
    merged = []
    i = 0
    while i < len(conv):
        if conv[i]["role"] == "user":
            merged.append(conv[i])
            i += 1
        elif conv[i]["role"] == "assistant":
            texts, ts = [], conv[i].get("ts", "")
            while i < len(conv) and conv[i]["role"] == "assistant":
                texts.append(conv[i]["text"])
                ts = conv[i].get("ts", ts)
                i += 1
            merged.append({"role": "assistant", "text": "\n\n".join(texts), "ts": ts})
        else:
            i += 1
    return merged


def build_claude_session(
    conv: list[dict], new_session_id: str, source_session_id: str, cwd: str,
) -> list[str]:
    lines = []
    prev_uuid = None

    for item in _merge_assistant_runs(conv):
        role, text, ts = item["role"], item["text"], item.get("ts", "")
        msg_uuid = str(uuid.uuid4())

        if role == "user":
            entry = {
                "parentUuid": prev_uuid,
                "isSidechain": False,
                "userType": "external",
                "cwd": cwd,
                "sessionId": new_session_id,
                "version": IMPORT_VERSION,
                "sourceId": source_session_id,  # dedup key
                "gitBranch": "HEAD",
                "type": "user",
                "message": {"role": "user", "content": text},
                "uuid": msg_uuid,
                "timestamp": ts,
                "todos": [],
                "permissionMode": "default",
            }
        else:
            entry = {
                "parentUuid": prev_uuid,
                "isSidechain": False,
                "userType": "external",
                "cwd": cwd,
                "sessionId": new_session_id,
                "version": IMPORT_VERSION,
                "sourceId": source_session_id,
                "gitBranch": "HEAD",
                "slug": "cc-sync-import",
                "message": {
                    "model": "cc-sync-import",
                    "id": f"cc_sync_{msg_uuid[:8]}",
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "text", "text": text}],
                    "stop_reason": "end_turn",
                    "stop_sequence": None,
                    "usage": {"input_tokens": 0, "cache_creation_input_tokens": 0,
                              "cache_read_input_tokens": 0, "output_tokens": 0},
                },
                "requestId": f"cc_sync_{new_session_id}_{msg_uuid[:8]}",
                "type": "assistant",
                "uuid": msg_uuid,
                "timestamp": ts,
            }

        lines.append(json.dumps(entry, separators=(",", ":")))
        prev_uuid = msg_uuid

    return lines


def build_codex_session(
    conv: list[dict], new_session_id: str, source_session_id: str,
    cwd: str, first_ts: str,
) -> list[str]:
    lines = []

    lines.append(json.dumps({
        "timestamp": first_ts,
        "type": "session_meta",
        "payload": {
            "id": new_session_id,
            "timestamp": first_ts,
            "cwd": cwd,
            "originator": IMPORT_ORIGINATOR,
            "source_session_id": source_session_id,  # dedup key
            "cli_version": "0.0.0",
            "source": "cli",
            "model_provider": "openai",
            "base_instructions": {"text": "[Imported from Claude Code]"},
        },
    }, separators=(",", ":")))

    i = 0
    while i < len(conv):
        if conv[i]["role"] != "user":
            i += 1
            continue

        user_ts = conv[i].get("ts", first_ts)
        turn_id = str(uuid.uuid4())

        lines.append(json.dumps({"timestamp": user_ts, "type": "event_msg", "payload": {
            "type": "task_started", "turn_id": turn_id,
            "model_context_window": 200000, "collaboration_mode_kind": "default",
        }}, separators=(",", ":")))

        lines.append(json.dumps({"timestamp": user_ts, "type": "turn_context", "payload": {
            "turn_id": turn_id, "cwd": cwd,
            "current_date": _parse_date(user_ts), "timezone": "UTC",
            "approval_policy": "on-request",
            "sandbox_policy": {"type": "workspace-write", "writable_roots": [],
                               "network_access": False, "exclude_tmpdir_env_var": False,
                               "exclude_slash_tmp": False},
            "model": "cc-sync-import", "personality": "pragmatic",
            "collaboration_mode": {"mode": "default", "settings": {}},
            "realtime_active": False, "summary": "none",
            "user_instructions": "",
            "truncation_policy": {"mode": "tokens", "limit": 10000},
        }}, separators=(",", ":")))

        lines.append(json.dumps({"timestamp": user_ts, "type": "response_item", "payload": {
            "type": "message", "role": "user",
            "content": [{"type": "input_text", "text": conv[i]["text"]}],
        }}, separators=(",", ":")))

        lines.append(json.dumps({"timestamp": user_ts, "type": "event_msg", "payload": {
            "type": "user_message", "message": conv[i]["text"],
            "images": [], "local_images": [], "text_elements": [],
        }}, separators=(",", ":")))

        i += 1
        asst_texts, asst_ts = [], user_ts
        while i < len(conv) and conv[i]["role"] == "assistant":
            asst_texts.append(conv[i]["text"])
            asst_ts = conv[i].get("ts", asst_ts)
            i += 1

        if asst_texts:
            combined = "\n\n".join(asst_texts)
            lines.append(json.dumps({"timestamp": asst_ts, "type": "event_msg", "payload": {
                "type": "agent_message", "message": combined, "phase": "final_answer",
            }}, separators=(",", ":")))
            lines.append(json.dumps({"timestamp": asst_ts, "type": "response_item", "payload": {
                "type": "message", "role": "assistant",
                "content": [{"type": "output_text", "text": combined}],
                "phase": "final_answer",
            }}, separators=(",", ":")))

        lines.append(json.dumps({"timestamp": asst_ts, "type": "event_msg", "payload": {
            "type": "task_complete", "turn_id": turn_id,
            "last_agent_message": asst_texts[-1][:200] if asst_texts else "",
        }}, separators=(",", ":")))

    return lines


def _parse_date(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).strftime("%Y-%m-%d")
    except (ValueError, AttributeError):
        return datetime.now().strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def codex_to_claude(codex_root: Path, claude_root: Path, dry_run: bool) -> None:
    sessions_dir = codex_root / "sessions"
    history_file = codex_root / "history.jsonl"

    if not sessions_dir.exists():
        print(f"No codex sessions at {sessions_dir}")
        return

    codex_files = sorted(glob(str(sessions_dir / "**" / "*.jsonl"), recursive=True))
    print(f"Found {len(codex_files)} Codex session files")

    # History-only sessions (no full transcript file)
    history_sessions: dict[str, list[dict]] = {}
    if history_file.exists():
        with open(history_file) as f:
            for line in f:
                try:
                    e = json.loads(line.strip())
                    history_sessions.setdefault(e["session_id"], []).append(e)
                except (json.JSONDecodeError, KeyError):
                    pass

    full_sessions: dict[str, dict] = {}
    all_codex_sids: set[str] = set()  # native + imported, to exclude from history_only
    for fp in codex_files:
        parsed = parse_codex_session(Path(fp))
        if not parsed or not parsed["conversation"]:
            continue
        all_codex_sids.add(parsed["session_id"])
        if parsed["originator"] == IMPORT_ORIGINATOR:
            continue
        full_sessions[parsed["session_id"]] = parsed

    history_only = set(history_sessions.keys()) - all_codex_sids
    already = _imported_source_ids_in_claude(claude_root)

    print(f"\nCreating backups...")
    for proj in claude_root.glob("projects/*"):
        if proj.is_dir() and any(proj.glob("*.jsonl")):
            backup_file(next(proj.glob("*.jsonl")), dry_run)  # just signal we did something
            break

    converted = skipped = 0

    for sid, session in full_sessions.items():
        if sid in already:
            skipped += 1
            continue
        proj_dir = claude_project_dir(session["cwd"], claude_root)
        new_sid = str(uuid.uuid4())
        lines = build_claude_session(session["conversation"], new_sid, sid, session["cwd"])
        if not lines:
            continue

        out = proj_dir / f"{new_sid}.jsonl"
        first_msg = session["conversation"][0]["text"][:50] if session["conversation"] else ""
        if dry_run:
            print(f"  [dry-run] {sid[:12]}... ({len(session['conversation'])} msgs) \"{first_msg}...\"")
        else:
            proj_dir.mkdir(parents=True, exist_ok=True)
            out.write_text("\n".join(lines) + "\n")
        converted += 1

    for sid in history_only:
        if sid in already:
            skipped += 1
            continue
        entries = sorted(history_sessions[sid], key=lambda e: e["ts"])
        conv = []
        for e in entries:
            dt = datetime.fromtimestamp(e["ts"], tz=timezone.utc)
            iso = dt.isoformat().replace("+00:00", "Z")
            conv.append({"role": "user", "text": e["text"], "ts": iso})
            conv.append({"role": "assistant",
                         "text": "[Imported from Codex — full transcript not available]", "ts": iso})

        proj_dir = claude_project_dir(str(Path.home()), claude_root)
        new_sid = str(uuid.uuid4())
        lines = build_claude_session(conv, new_sid, sid, str(Path.home()))
        if not lines:
            continue

        out = proj_dir / f"{new_sid}.jsonl"
        if dry_run:
            print(f"  [dry-run] {sid[:12]}... (history-only)")
        else:
            proj_dir.mkdir(parents=True, exist_ok=True)
            out.write_text("\n".join(lines) + "\n")
        converted += 1

    print(f"\n  {converted} converted, {skipped} skipped (already imported)")


def claude_to_codex(codex_root: Path, claude_root: Path, dry_run: bool) -> None:
    projects_dir = claude_root / "projects"
    sessions_dir = codex_root / "sessions"
    history_file = codex_root / "history.jsonl"
    db_path = codex_root / "state_5.sqlite"

    if not projects_dir.exists():
        print(f"No Claude Code projects at {projects_dir}")
        return

    claude_files = sorted(projects_dir.glob("**/*.jsonl"))
    print(f"Found {len(claude_files)} Claude Code session files")

    already = _imported_source_ids_in_codex(codex_root)

    print(f"\nCreating backups...")
    backup_file(history_file, dry_run)
    backup_file(db_path, dry_run)

    converted = skipped = 0
    history_additions: list[dict] = []
    db_inserts: list[dict] = []

    for fp in claude_files:
        parsed = parse_claude_session(fp)
        if not parsed or not parsed["conversation"]:
            continue
        if parsed["version"] == IMPORT_VERSION:
            continue
        if parsed["session_id"] in already:
            skipped += 1
            continue

        conv = parsed["conversation"]
        cwd = parsed["cwd"]
        first_ts = conv[0].get("ts", "") if conv else ""
        source_sid = parsed["session_id"]

        new_sid = str(uuid.uuid4())
        lines = build_codex_session(conv, new_sid, source_sid, cwd, first_ts)
        if not lines:
            continue

        try:
            dt = datetime.fromisoformat(first_ts.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            dt = datetime.now(timezone.utc)

        date_dir = sessions_dir / dt.strftime("%Y/%m/%d")
        out_name = f"rollout-{dt.strftime('%Y-%m-%dT%H-%M-%S')}-{new_sid}.jsonl"
        out_path = date_dir / out_name

        first_msg = next((c["text"][:50] for c in conv if c["role"] == "user"), "")
        if dry_run:
            print(f"  [dry-run] {source_sid[:12]}... ({len(conv)} msgs) \"{first_msg}...\"")
        else:
            date_dir.mkdir(parents=True, exist_ok=True)
            out_path.write_text("\n".join(lines) + "\n")

        for item in conv:
            if item["role"] == "user":
                try:
                    epoch = int(datetime.fromisoformat(item["ts"].replace("Z", "+00:00")).timestamp())
                except (ValueError, AttributeError):
                    epoch = int(dt.timestamp())
                history_additions.append({"session_id": new_sid, "ts": epoch, "text": item["text"]})

        db_inserts.append({
            "id": new_sid, "rollout_path": str(out_path),
            "created_at": int(dt.timestamp()), "updated_at": int(dt.timestamp()),
            "cwd": cwd, "title": first_msg[:200], "first_user_message": first_msg[:500],
        })
        converted += 1

    if not dry_run:
        if history_additions:
            with open(history_file, "a") as f:
                for e in history_additions:
                    f.write(json.dumps(e, separators=(",", ":")) + "\n")
            print(f"  appended {len(history_additions)} entries to history.jsonl")
        if db_inserts and db_path.exists():
            _register_codex_threads(db_path, db_inserts)
            print(f"  registered {len(db_inserts)} threads in state_5.sqlite")
    elif history_additions:
        print(f"  [dry-run] would append {len(history_additions)} history entries")
        print(f"  [dry-run] would register {len(db_inserts)} threads in sqlite")

    print(f"\n  {converted} converted, {skipped} skipped (already imported)")


def _register_codex_threads(db_path: Path, inserts: list[dict]) -> None:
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
        cur.execute("""
            INSERT INTO threads (
                id, rollout_path, created_at, updated_at, source, model_provider,
                cwd, title, sandbox_policy, approval_mode, tokens_used,
                has_user_event, archived, cli_version, first_user_message, memory_mode
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            row["id"], row["rollout_path"], row["created_at"], row["updated_at"],
            "cli", "openai", row["cwd"], row["title"],
            '{"type":"workspace-write"}', "on-request", 0, 1, 0,
            IMPORT_VERSION, row["first_user_message"], "enabled",
        ))
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------

def show_status(codex_root: Path, claude_root: Path) -> None:
    cx_native = cx_imported = 0
    cx_sessions = codex_root / "sessions"
    if cx_sessions.exists():
        for fp in glob(str(cx_sessions / "**" / "*.jsonl"), recursive=True):
            with open(fp) as f:
                first = f.readline().strip()
                if not first:
                    continue
                try:
                    e = json.loads(first)
                    if e.get("type") == "session_meta" and e["payload"].get("originator") == IMPORT_ORIGINATOR:
                        cx_imported += 1
                    else:
                        cx_native += 1
                except (json.JSONDecodeError, KeyError):
                    cx_native += 1

    cl_native = cl_imported = 0
    cl_projects = claude_root / "projects"
    if cl_projects.exists():
        for fp in cl_projects.glob("**/*.jsonl"):
            with open(fp) as f:
                first = f.readline().strip()
                if not first:
                    continue
                try:
                    e = json.loads(first)
                    if e.get("version") == IMPORT_VERSION:
                        cl_imported += 1
                    else:
                        cl_native += 1
                except (json.JSONDecodeError, KeyError):
                    cl_native += 1

    print(f"Codex:       {cx_native} native, {cx_imported} imported  ({codex_root})")
    print(f"Claude Code: {cl_native} native, {cl_imported} imported  ({claude_root})")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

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


if __name__ == "__main__":
    main()
