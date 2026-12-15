"""Validate and run ONE generated SQL statement against db/itsm.db, safely.

Usage:  python agent/execute_sql.py "SELECT incident_id, priority FROM incidents"

The SQL is untrusted text (it comes from an LLM). Defence in depth:
  1. Shape:     exactly one statement, starting with SELECT or WITH, no write/DDL keywords.
  2. LIMIT:     a top-level LIMIT is injected if missing and capped at MAX_ROWS (20).
  3. PII (a):   BEFORE running, the SQL text (string literals/comments stripped) is scanned for
                every column flagged is_pii = 1 in meta_columns.
  4. Read-only: the connection is opened with SQLite `mode=ro`, so the file cannot change.
  5. PII (b):   AFTER preparing the query, the result's column names are checked against the
                same list - this catches `SELECT *`, which names no column in the text.
Any failed check raises SQLSafetyError and NOTHING is returned (no partial results).

Exit codes (CLI): 0 ok, 1 SQL/database error, 2 rejected by a safety check.
"""
import argparse
import re
import sqlite3
import sys
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "db" / "itsm.db"

MAX_ROWS = 20
TIMEOUT_S = 5.0

# Whole-word keywords that must never appear outside a string literal / comment.
FORBIDDEN_KEYWORDS = {
    "insert", "update", "delete", "drop", "alter", "create",
    "attach", "detach", "pragma", "vacuum", "reindex", "truncate", "merge",
}
ALLOWED_FIRST_WORDS = {"select", "with"}


class SQLSafetyError(Exception):
    """The statement was rejected by a safety check. Nothing was returned."""


class SQLExecutionError(Exception):
    """The statement passed the safety checks but failed in SQLite (bad column, timeout...)."""


@dataclass
class QueryResult:
    sql: str                # the SQL actually executed (LIMIT injected / capped)
    columns: list[str]
    rows: list[tuple]


# ---------------------------------------------------------------- text helpers
#   'string literal' | "quoted identifier" | `identifier` | [identifier] | -- comment | /* comment */
# Quoted identifiers are matched as units so that `--`, `/*` or `'` inside them is not mistaken
# for a comment / string start (which would hide real SQL from the checks).
_LITERAL_OR_COMMENT = re.compile(
    r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|`(?:[^`]|``)*`|\[[^\]]*\]|--[^\n]*|/\*.*?\*/", re.S)
_IDENT_QUOTES = ('"', "`", "[")


def mask_literals(sql: str) -> str:
    """Blank out string literals and comments, keeping the length so positions still line up.

    Double-quoted / bracketed / backticked text is left visible on purpose: those are
    identifiers in SQLite, and hiding them would let `"email"` slip past the PII scan.
    """
    return _LITERAL_OR_COMMENT.sub(
        lambda m: m.group(0) if m.group(0)[0] in _IDENT_QUOTES else " " * len(m.group(0)), sql)


def _keep_literals(sql: str) -> str:
    """Copy of `sql` where only comments are blanked (literals and identifiers untouched)."""
    return _LITERAL_OR_COMMENT.sub(
        lambda m: m.group(0) if m.group(0)[0] in ("'", *_IDENT_QUOTES) else " " * len(m.group(0)), sql)


def _tokens(masked: str) -> list[str]:
    return [t.lower() for t in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", masked)]


# ---------------------------------------------------------------- check 1: shape
def check_shape(sql: str) -> tuple[str, str]:
    """Return (sql_without_trailing_semicolon, masked_version). Raise SQLSafetyError if unsafe."""
    masked = mask_literals(sql)
    # Trim trailing whitespace, comments and ';'. Literals must stay visible here, otherwise a
    # statement ending in 'text' would look empty at the end and get cut short.
    end = len(_keep_literals(sql).rstrip().rstrip(";").rstrip())
    body, mbody = sql[:end], masked[:end]
    if not mbody.strip():
        raise SQLSafetyError("empty statement")
    if ";" in mbody:
        raise SQLSafetyError("stacked statements are not allowed (found ';' inside the query)")
    toks = _tokens(mbody)
    if toks[0] not in ALLOWED_FIRST_WORDS:
        raise SQLSafetyError(f"only SELECT queries are allowed (statement starts with {toks[0].upper()})")
    bad = sorted(set(toks) & FORBIDDEN_KEYWORDS)
    if bad:
        raise SQLSafetyError(f"forbidden keyword(s) in query: {', '.join(k.upper() for k in bad)}")
    return body, mbody


# ---------------------------------------------------------------- check 2: LIMIT
_LIMIT = re.compile(r"\bLIMIT\b\s*(.*)$", re.I | re.S)


def enforce_limit(body: str, masked: str, cap: int = MAX_ROWS) -> str:
    """Inject `LIMIT cap` if there is no top-level LIMIT; otherwise cap an existing one."""
    depth, top = 0, []                      # masked text with everything inside (...) blanked
    for ch in masked:
        if ch == "(":
            depth += 1
        top.append(ch if depth == 0 else " ")
        if ch == ")":
            depth -= 1
    top = "".join(top)
    m = None
    for m in re.finditer(r"\bLIMIT\b", top, re.I):   # the LAST top-level LIMIT governs the result
        pass
    if m is None:
        return f"{body.rstrip()} LIMIT {cap}"
    tail = top[m.end():]
    lit = re.fullmatch(r"\s*(\d+)\s*(?:(?:,|\bOFFSET\b)\s*(\d+)\s*)?", tail, re.I)
    if not lit:
        raise SQLSafetyError("LIMIT must be a plain integer literal (optionally with OFFSET)")
    first, second = lit.group(1), lit.group(2)
    sep = re.search(r",|\bOFFSET\b", tail, re.I)
    if second is None:                                   # LIMIT n
        new = f"LIMIT {min(int(first), cap)}"
    elif sep.group(0) == ",":                            # LIMIT offset, count
        new = f"LIMIT {first}, {min(int(second), cap)}"
    else:                                                # LIMIT n OFFSET m
        new = f"LIMIT {min(int(first), cap)} OFFSET {second}"
    return f"{body[:m.start()]}{new}"


# ---------------------------------------------------------------- PII checks
def load_pii_columns(conn: sqlite3.Connection) -> set[str]:
    """Lower-cased names of every column flagged is_pii = 1. Fails closed if unavailable."""
    try:
        rows = conn.execute("SELECT column_name FROM meta_columns WHERE is_pii = 1").fetchall()
        total = conn.execute("SELECT COUNT(*) FROM meta_columns").fetchone()[0]
    except sqlite3.DatabaseError as exc:
        raise SQLSafetyError(f"cannot verify PII policy (meta_columns unreadable: {exc}). "
                             "Run `python semantics/build_semantics.py`.") from exc
    if total == 0:
        raise SQLSafetyError("cannot verify PII policy: meta_columns is empty. "
                             "Run `python semantics/build_semantics.py`.")
    return {r[0].lower() for r in rows}


def check_pii_in_text(masked: str, pii: set[str]) -> None:
    """Check A (pre-execution): no PII column name appears anywhere in the SQL text."""
    hit = sorted(set(_tokens(masked)) & pii)
    if hit:
        raise SQLSafetyError(f"query references PII column(s): {', '.join(hit)}")


def check_pii_in_columns(columns: list[str], pii: set[str]) -> None:
    """Check B (post-execution): no returned column is PII (catches SELECT *)."""
    hit = sorted({c for c in columns if c.lower() in pii})
    if hit:
        raise SQLSafetyError(f"result would include PII column(s): {', '.join(hit)} "
                             "(name the columns you need instead of SELECT *)")


# ---------------------------------------------------------------- execution
def execute_sql(sql: str, db_path: Path = DB_PATH) -> QueryResult:
    """Validate and run `sql` read-only. Raises SQLSafetyError or SQLExecutionError."""
    body, masked = check_shape(sql)
    final_sql = enforce_limit(body, masked)

    if not db_path.exists():
        raise SQLExecutionError(f"{db_path} not found. Run `python db/build_db.py` first.")
    conn = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)
    try:
        pii = load_pii_columns(conn)
        check_pii_in_text(masked, pii)                       # check A: before running

        deadline = time.monotonic() + TIMEOUT_S
        conn.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)
        try:
            cur = conn.execute(final_sql)
            columns = [d[0] for d in cur.description] if cur.description else []
            check_pii_in_columns(columns, pii)               # check B: before reading any row
            rows = cur.fetchmany(MAX_ROWS)                   # hard backstop on top of LIMIT
        except sqlite3.Warning as exc:                       # e.g. "one statement at a time"
            raise SQLSafetyError(str(exc)) from exc
        except sqlite3.DatabaseError as exc:
            if "interrupted" in str(exc).lower():
                raise SQLExecutionError(f"query stopped after {TIMEOUT_S:g}s timeout") from exc
            raise SQLExecutionError(str(exc)) from exc
    finally:
        conn.close()
    return QueryResult(final_sql, columns, rows)


# ---------------------------------------------------------------- CLI
def format_table(res: QueryResult, width: int = 48) -> str:
    def cell(v):
        s = "NULL" if v is None else str(v)
        return s if len(s) <= width else s[: width - 3] + "..."
    grid = [list(res.columns)] + [[cell(v) for v in r] for r in res.rows]
    w = [max(len(row[i]) for row in grid) for i in range(len(res.columns))]
    line = lambda row: " | ".join(c.ljust(n) for c, n in zip(row, w)).rstrip()  # noqa: E731
    return "\n".join([line(grid[0]), "-+-".join("-" * n for n in w), *map(line, grid[1:])])


def main() -> int:
    ap = argparse.ArgumentParser(description="Run one SELECT against db/itsm.db, read-only.")
    ap.add_argument("sql", help="the SQL statement to validate and run")
    args = ap.parse_args()
    try:
        res = execute_sql(args.sql)
    except SQLSafetyError as exc:
        print(f"REJECTED: {exc}", file=sys.stderr)
        return 2
    except SQLExecutionError as exc:
        print(f"SQL ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"SQL: {res.sql}\n")
    if res.columns:
        print(format_table(res))
    print(f"\n{len(res.rows)} row(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
