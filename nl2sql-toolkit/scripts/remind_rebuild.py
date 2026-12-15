"""PostToolUse hook: remind to rebuild the semantic catalog after semantics/ is edited.

Reads the standard hook payload (JSON) from stdin. ONLY when the edited file is under
this project's semantics/ folder it:
  1. appends one timestamped line to ${CLAUDE_PLUGIN_DATA}/hook_fired.log (an audit
     trail you can read directly, independent of anything shown in the conversation), and
  2. prints one JSON object to stdout whose additionalContext is the reminder, including
     the resolved path of that log file.

It only reminds: it never rebuilds anything and never blocks the edit. It ALWAYS exits 0,
even on bad input.
"""
import json
import os
import sys
from datetime import datetime
from pathlib import Path

LOG_NAME = "hook_fired.log"
REMINDER = "semantics/ changed — re-run python semantics/build_semantics.py for it to take effect."


def log_dir() -> Path:
    data = os.environ.get("CLAUDE_PLUGIN_DATA")
    if data:
        return Path(data)
    # Fallback if the variable is unset: stay inside the plugin folder.
    return Path(__file__).resolve().parent.parent / ".data"


def is_under(path: str, folder: Path) -> bool:
    try:
        a = os.path.normcase(os.path.abspath(path))
        b = os.path.normcase(os.path.abspath(folder))
        return os.path.commonpath([a, b]) == b and a != b
    except ValueError:  # e.g. different drives on Windows
        return False


def main() -> None:
    raw = sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")  # tolerate a BOM
    payload = json.loads(raw or "{}")
    tool_input = payload.get("tool_input") or {}
    file_path = tool_input.get("file_path")
    if not file_path or not isinstance(file_path, str):
        return

    project = os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or os.getcwd()
    if not os.path.isabs(file_path):
        file_path = os.path.join(payload.get("cwd") or project, file_path)
    file_path = os.path.normpath(file_path)
    if not is_under(file_path, Path(project) / "semantics"):
        return

    log_path = log_dir() / LOG_NAME
    note = ""
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {payload.get('tool_name', '?')} {file_path}\n")
    except OSError as exc:
        note = f" (could not write audit log: {exc})"

    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": f"{REMINDER} Audit log: {log_path}{note}",
        }
    }))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # bad input or anything else: a reminder hook must never fail the edit
        pass
    sys.exit(0)
