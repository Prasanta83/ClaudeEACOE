#!/usr/bin/env bash
# PreToolUse hook (matcher: Bash): keep the db-reader subagent read-only.
# The logic lives in validate_readonly_query.py (kept out of this file so there is no
# multi-line inline Python to quote). This wrapper only finds a working Python.
#
# FAILS CLOSED: this is a security boundary, so if no usable Python is found, or the helper
# crashes, the call is blocked (exit 2) with a message on stderr.

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
helper="$here/validate_readonly_query.py"

py=""
for cand in python3 python py; do
  # `-c` must actually run: on Windows, python/python3 can be Microsoft Store stubs that exist but fail
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c "import sys" >/dev/null 2>&1; then
    py="$cand"
    break
  fi
done

if [ -z "$py" ]; then
  echo "BLOCKED by nl2sql-toolkit read-only guard: no usable Python interpreter (tried python3, python, py), so the Bash command could not be checked. Install Python or fix PATH." >&2
  exit 2
fi

"$py" "$helper"
rc=$?
if [ "$rc" -eq 0 ] || [ "$rc" -eq 2 ]; then
  exit "$rc"
fi
echo "BLOCKED by nl2sql-toolkit read-only guard: the check itself failed (exit $rc), so the call was not allowed through." >&2
exit 2
