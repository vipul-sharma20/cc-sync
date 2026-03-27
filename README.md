# cc-sync

Sync conversation history between [OpenAI Codex CLI](https://github.com/openai/codex) and [Claude Code](https://github.com/anthropics/claude-code).

## Install

```bash
pipx install .
# or
pip install -e .
# or just run directly
python cc_sync.py status
```

## Usage

```bash
# Check what you have
cc-sync status

# Preview what would be imported
cc-sync codex-to-claude --dry-run
cc-sync claude-to-codex --dry-run

# Run it
cc-sync codex-to-claude
cc-sync claude-to-codex
```

Backups are created automatically before any writes.

## What gets synced

- User messages and assistant text responses
- Session metadata (cwd, timestamps)
- Sessions are registered in Codex's sqlite index so they appear in `/resume`

What doesn't transfer: tool calls, file diffs, reasoning tokens, usage stats. These are tool-specific and wouldn't be actionable in the other tool anyway.

## Dedup

Re-running is safe. Imported sessions are tagged (`version: 0.0.0-cc-sync-import` in Claude Code, `originator: cc_sync_import` in Codex) and skipped on subsequent runs.

## Custom data dirs

```bash
cc-sync --codex-home /path/to/.codex --claude-home /path/to/.claude status
```

Or set `CODEX_HOME` / `CLAUDE_HOME` env vars.
