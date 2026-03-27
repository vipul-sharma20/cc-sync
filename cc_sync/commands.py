"""The three user-facing commands: codex-to-claude, claude-to-codex, status."""

from __future__ import annotations

import json
import shutil
import uuid
from datetime import datetime, timezone
from glob import glob
from pathlib import Path

from cc_sync.builders import build_claude_session, build_codex_session
from cc_sync.codex_db import register_threads
from cc_sync.constants import IMPORT_ORIGINATOR, IMPORT_VERSION
from cc_sync.dedup import imported_source_ids_in_claude, imported_source_ids_in_codex
from cc_sync.parsers import parse_claude_session, parse_codex_session
from cc_sync.paths import claude_project_dir


def codex_to_claude(codex_root: Path, claude_root: Path, dry_run: bool) -> None:
    sessions_dir = codex_root / "sessions"
    history_file = codex_root / "history.jsonl"

    if not sessions_dir.exists():
        print(f"No codex sessions at {sessions_dir}")
        return

    codex_files = sorted(glob(str(sessions_dir / "**" / "*.jsonl"), recursive=True))
    print(f"Found {len(codex_files)} Codex session files")

    history_sessions = _load_history(history_file)
    full_sessions, all_codex_sids = _load_codex_sessions(codex_files)
    history_only = set(history_sessions.keys()) - all_codex_sids
    already = imported_source_ids_in_claude(claude_root)

    print("\nCreating backups...")
    _backup_one_claude_file(claude_root, dry_run)

    converted = skipped = 0

    for sid, session in full_sessions.items():
        if sid in already:
            skipped += 1
            continue

        new_sid = str(uuid.uuid4())
        lines = build_claude_session(session["conversation"], new_sid, sid, session["cwd"])
        if not lines:
            continue

        proj_dir = claude_project_dir(session["cwd"], claude_root)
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

        conv = _history_to_conversation(history_sessions[sid])
        new_sid = str(uuid.uuid4())
        home = str(Path.home())
        lines = build_claude_session(conv, new_sid, sid, home)
        if not lines:
            continue

        proj_dir = claude_project_dir(home, claude_root)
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
    already = imported_source_ids_in_codex(codex_root)

    print("\nCreating backups...")
    _backup_file(history_file, dry_run)
    _backup_file(db_path, dry_run)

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

        dt = _parse_ts(first_ts)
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
                epoch = int(_parse_ts(item.get("ts", "")).timestamp())
                history_additions.append({"session_id": new_sid, "ts": epoch, "text": item["text"]})

        db_inserts.append({
            "id": new_sid,
            "rollout_path": str(out_path),
            "created_at": int(dt.timestamp()),
            "updated_at": int(dt.timestamp()),
            "cwd": cwd,
            "title": first_msg[:200],
            "first_user_message": first_msg[:500],
        })
        converted += 1

    if not dry_run:
        if history_additions:
            with open(history_file, "a") as f:
                for e in history_additions:
                    f.write(json.dumps(e, separators=(",", ":")) + "\n")
            print(f"  appended {len(history_additions)} entries to history.jsonl")
        if db_inserts and db_path.exists():
            register_threads(db_path, db_inserts)
            print(f"  registered {len(db_inserts)} threads in state_5.sqlite")
    elif history_additions:
        print(f"  [dry-run] would append {len(history_additions)} history entries")
        print(f"  [dry-run] would register {len(db_inserts)} threads in sqlite")

    print(f"\n  {converted} converted, {skipped} skipped (already imported)")


def show_status(codex_root: Path, claude_root: Path) -> None:
    cx_native = cx_imported = 0
    cx_sessions = codex_root / "sessions"
    if cx_sessions.exists():
        for fp in glob(str(cx_sessions / "**" / "*.jsonl"), recursive=True):
            first = _read_first_json(Path(fp))
            if not first:
                continue
            if first.get("type") == "session_meta" and first.get("payload", {}).get("originator") == IMPORT_ORIGINATOR:
                cx_imported += 1
            else:
                cx_native += 1

    cl_native = cl_imported = 0
    cl_projects = claude_root / "projects"
    if cl_projects.exists():
        for fp in cl_projects.glob("**/*.jsonl"):
            first = _read_first_json(fp)
            if not first:
                continue
            if first.get("version") == IMPORT_VERSION:
                cl_imported += 1
            else:
                cl_native += 1

    print(f"Codex:       {cx_native} native, {cx_imported} imported  ({codex_root})")
    print(f"Claude Code: {cl_native} native, {cl_imported} imported  ({claude_root})")


# Helpers

def _load_history(path: Path) -> dict[str, list[dict]]:
    sessions: dict[str, list[dict]] = {}
    if not path.exists():
        return sessions
    with open(path) as f:
        for line in f:
            try:
                e = json.loads(line.strip())
                sessions.setdefault(e["session_id"], []).append(e)
            except (json.JSONDecodeError, KeyError):
                pass
    return sessions


def _load_codex_sessions(codex_files: list[str]) -> tuple[dict[str, dict], set[str]]:
    """Returns (native sessions dict, all session IDs including imports)."""
    full_sessions: dict[str, dict] = {}
    all_sids: set[str] = set()

    for fp in codex_files:
        parsed = parse_codex_session(Path(fp))
        if not parsed or not parsed["conversation"]:
            continue
        all_sids.add(parsed["session_id"])
        if parsed["originator"] != IMPORT_ORIGINATOR:
            full_sessions[parsed["session_id"]] = parsed

    return full_sessions, all_sids


def _history_to_conversation(entries: list[dict]) -> list[dict]:
    conv = []
    for e in sorted(entries, key=lambda x: x["ts"]):
        dt = datetime.fromtimestamp(e["ts"], tz=timezone.utc)
        iso = dt.isoformat().replace("+00:00", "Z")
        conv.append({"role": "user", "text": e["text"], "ts": iso})
        conv.append({"role": "assistant", "text": "[Imported from Codex — full transcript not available]", "ts": iso})
    return conv


def _parse_ts(ts: str) -> datetime:
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return datetime.now(timezone.utc)


def _backup_file(path: Path, dry_run: bool) -> None:
    if not path.exists():
        return
    suffix = datetime.now().strftime("%Y%m%d%H%M%S")
    dest = path.parent / f"{path.name}.bak.{suffix}"
    if dry_run:
        print(f"  [dry-run] would backup {path.name}")
    else:
        shutil.copy2(path, dest)
        print(f"  backed up {path.name}")


def _backup_one_claude_file(claude_root: Path, dry_run: bool) -> None:
    """Back up a single file from the first claude project dir as a safety signal."""
    for proj in claude_root.glob("projects/*"):
        if proj.is_dir():
            for fp in proj.glob("*.jsonl"):
                _backup_file(fp, dry_run)
                return


def _read_first_json(path: Path) -> dict | None:
    with open(path) as f:
        line = f.readline().strip()
        if not line:
            return None
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            return None
