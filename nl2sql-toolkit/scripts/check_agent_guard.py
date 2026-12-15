"""PostToolUse hook: run the SQL-guard tests after a file under agent/ is edited.

Reads the standard hook payload (JSON) from stdin. ONLY when the edited file is under this
project's agent/ folder it runs `pytest agent/tests/test_guard.py` and prints one JSON object
to stdout whose additionalContext is either:
  PASS
  FAIL: <pytest summary line>      e.g. "FAIL: 1 failed, 4 passed in 0.52s"

It only reports: it never blocks the edit. It ALWAYS exits 0, even on bad input.
"""
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

TEST_FILE = Path("agent") / "tests" / "test_guard.py"
TIMEOUT_S = 60


def is_under(path: str, folder: Path) -> bool:
    try:
        a = os.path.normcase(os.path.abspath(path))
        b = os.path.normcase(os.path.abspath(folder))
        return os.path.commonpath([a, b]) == b and a != b
    except ValueError:  # e.g. different drives on Windows
        return False


def log_firing(tool: str, file_path: str, result: str) -> None:
    """Append one line to hook_fired.log (same file remind_rebuild.py uses). Never raises."""
    try:
        data = os.environ.get("CLAUDE_PLUGIN_DATA")
        folder = Path(data) if data else Path(__file__).resolve().parent.parent / ".data"
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        with open(folder / "hook_fired.log", "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} check_agent_guard {tool} {file_path} -> {result}\n")
    except OSError:
        pass


def summary_line(output: str) -> str:
    """Last non-empty line of `pytest -q` output (e.g. '1 failed, 4 passed in 0.52s')."""
    lines = [ln.strip().strip("=").strip() for ln in output.splitlines() if ln.strip()]
    return lines[-1] if lines else "no pytest output"


def run_tests(project: Path) -> str:
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", str(TEST_FILE), "-q", "--no-header", "-p", "no:cacheprovider"],
            cwd=project, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return f"FAIL: pytest timed out after {TIMEOUT_S}s"
    except OSError as exc:
        return f"FAIL: could not run pytest ({exc})"
    if proc.returncode == 0:
        return "PASS"
    return f"FAIL: {summary_line(proc.stdout or proc.stderr)}"


def main() -> None:
    raw = sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")  # tolerate a BOM
    payload = json.loads(raw or "{}")
    file_path = (payload.get("tool_input") or {}).get("file_path")
    if not file_path or not isinstance(file_path, str):
        return

    project = Path(os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or os.getcwd())
    if not os.path.isabs(file_path):
        file_path = os.path.join(payload.get("cwd") or project, file_path)
    if not is_under(os.path.normpath(file_path), project / "agent"):
        return

    result = run_tests(project)
    log_firing(payload.get("tool_name", "?"), os.path.normpath(file_path), result)
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": result,
        }
    }))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # bad input or anything else: a reporting hook must never fail the edit
        pass
    sys.exit(0)
