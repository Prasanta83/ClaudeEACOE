"""PreToolUse hook logic: keep the db-reader subagent read-only.

Called by validate-readonly-query.sh with the standard hook payload (JSON) on stdin.

  * agent_type == "db-reader" or ending in ":db-reader" (plugin subagents report a namespaced
    type such as "nl2sql-toolkit:db-reader")  ->  the Bash command is inspected.
  * any other agent_type, the main session, or no agent_type at all  ->  exit 0, silently, no log.

When it enforces (db-reader):
  * the command contains INSERT/UPDATE/DELETE/DROP/ALTER/CREATE/TRUNCATE as a whole word
    (case-insensitive)  ->  BLOCK: message on stderr, exit 2.
  * otherwise  ->  ALLOW: one JSON object on stdout, exit 0.
  * either way one line is appended to ${CLAUDE_PLUGIN_DATA}/hook_fired.log.

This is a SECURITY boundary, so it fails CLOSED: an unreadable/invalid payload exits 2.
(Only the audit-log write is best effort; a logging failure never changes the decision.)
"""
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

LOG_NAME = "hook_fired.log"
SUBAGENT = "db-reader"
FORBIDDEN = re.compile(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE)\b", re.IGNORECASE)


def block(message: str) -> None:
    print(f"BLOCKED by nl2sql-toolkit read-only guard: {message}", file=sys.stderr)
    sys.exit(2)


def log_dir() -> Path:
    data = os.environ.get("CLAUDE_PLUGIN_DATA")
    if data:
        return Path(data)
    return Path(__file__).resolve().parent.parent / ".data"   # same fallback as the other hooks


def audit(agent_type: str, command: str, decision: str) -> None:
    """Append one line to hook_fired.log. Best effort: never raises, never changes the decision."""
    try:
        folder = log_dir()
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        one_line = " ".join(command.split())          # keep the log one line per event
        with open(folder / "hook_fired.log", "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} validate_readonly_query agent_type={agent_type} "
                     f"command={one_line!r} -> {decision}\n")
    except Exception:  # noqa: BLE001
        pass


def main() -> None:
    try:
        raw = sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("payload is not a JSON object")
    except Exception as exc:  # noqa: BLE001
        block(f"could not read the hook payload ({type(exc).__name__}); refusing to let the call through.")

    agent_type = payload.get("agent_type")
    if not isinstance(agent_type, str) or not (agent_type == SUBAGENT or agent_type.endswith(f":{SUBAGENT}")):
        return                                         # not db-reader: untouched, not logged

    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        audit(agent_type, "<missing command>", "BLOCK")
        block("the Bash command text is missing or not a string, so it cannot be checked.")

    hit = FORBIDDEN.search(command)
    if hit:
        audit(agent_type, command, "BLOCK")
        block(f"the db-reader subagent is read-only, but the command contains the keyword "
              f"'{hit.group(1).upper()}'. Use SELECT queries only.")

    audit(agent_type, command, "ALLOW")
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "additionalContext": "read-only check: ALLOW (no write keywords in the db-reader command)",
        }
    }))


if __name__ == "__main__":
    main()
    sys.exit(0)
