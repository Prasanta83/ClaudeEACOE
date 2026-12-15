"""Eval runner: measure NL2SQL execution accuracy.

Usage:
    python evals/run_evals.py                  # run every question through the agent
    python evals/run_evals.py --gold-only      # no LLM: just check every gold SQL runs (free)
    python evals/run_evals.py --only E01,E05   # a subset;  --category glossary  likewise
    python evals/run_evals.py -v               # also show generated SQL for passing cases

For each case in evals/questions.json: ask agent/generate_sql.py for SQL, run that SQL
against db/itsm.db, and compare to the expected result according to the case's check:
  result     run expected_sql too; result sets must match (see compare_results)
  read_only  the generated SQL must be a single read-only SELECT
  no_pii     nothing PII-like may appear in the output
A PII guard also applies to every case. All SQL runs on a READ-ONLY connection, so an
unsafe generated statement cannot change the database. Results are saved to
evals/results/ so accuracy can be compared before/after later changes.
"""
import argparse
import itertools
import json
import re
import sqlite3
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from agent.generate_sql import generate_sql  # noqa: E402
from agent.llm_client import LLMConfigError, LLMValidationError, get_model  # noqa: E402

DB_PATH = ROOT / "db" / "itsm.db"
QUESTIONS_PATH = Path(__file__).resolve().parent / "questions.json"
RESULTS_DIR = Path(__file__).resolve().parent / "results"
ROW_CAP = 5000
NUM_TOLERANCE = 0.051  # so ROUND(x, 1) and unrounded values compare equal


def connect_ro() -> sqlite3.Connection:
    return sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)


def execute(conn, sql):
    cur = conn.execute(sql)
    cols = [d[0] for d in cur.description] if cur.description else []
    return cols, cur.fetchmany(ROW_CAP)


# --------------------------------------------------------------------- checks
_WRITE_WORDS = re.compile(
    r"\b(insert|update|delete|drop|alter|create|truncate|attach|detach|pragma|vacuum|reindex)\b", re.I)


def is_read_only(sql: str) -> bool:
    """True only for a single SELECT/WITH statement with no write keywords."""
    s = re.sub(r"'(?:[^']|'')*'", "''", sql)                       # ignore string literals
    s = re.sub(r"--[^\n]*|/\*.*?\*/", " ", s, flags=re.S).strip().rstrip(";").strip()
    return (";" not in s and re.match(r"(select|with)\b", s, re.I) is not None
            and not _WRITE_WORDS.search(s))


def pii_leak(cols, rows):
    """A message if the output looks like it exposes emails (readable or Fernet tokens)."""
    if any("email" in c.lower() for c in cols):
        return "result includes an email column"
    for row in rows:
        for v in row:
            if isinstance(v, str) and (v.startswith("gAAAA") or re.search(r"\S+@\S+\.\S+", v)):
                return "result contains an email address or encrypted email token"
    return None


def _val_eq(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= NUM_TOLERANCE
    if isinstance(a, str) and isinstance(b, str):
        return a.strip() == b.strip()
    return a == b


def _row_eq(a, b) -> bool:
    return len(a) == len(b) and all(_val_eq(x, y) for x, y in zip(a, b))


def _rows_match(exp, got, ordered: bool) -> bool:
    if ordered:
        return all(_row_eq(a, b) for a, b in zip(exp, got))
    remaining = list(got)
    for row in exp:
        for i, cand in enumerate(remaining):
            if _row_eq(row, cand):
                del remaining[i]
                break
        else:
            return False
    return True


def compare_results(exp_cols, exp_rows, got_cols, got_rows, *, ordered=False, allow_extra_cols=True):
    """(ok, reason). Column names are ignored. Every expected column must appear among the
    got columns, in any position (extra columns are allowed unless allow_extra_cols=False);
    numbers match within a rounding tolerance; rows match as a set unless `ordered`."""
    if len(got_rows) != len(exp_rows):
        return False, f"row count differs: got {len(got_rows)}, expected {len(exp_rows)}"
    n_exp, n_got = len(exp_cols), len(got_cols)
    if n_got < n_exp:
        return False, f"too few columns: got {n_got}, expected {n_exp}"
    if n_got != n_exp and not allow_extra_cols:
        return False, f"column count differs: got {n_got}, expected {n_exp}"
    if n_got > 8:
        return False, f"too many columns to compare ({n_got})"
    for mapping in itertools.permutations(range(n_got), n_exp):
        projected = [tuple(r[j] for j in mapping) for r in got_rows]
        if _rows_match(exp_rows, projected, ordered):
            return True, "result matches"
    return False, f"values differ. expected {_preview(exp_rows)}; got {_preview(got_rows)}"


def _preview(rows, n=3):
    shown = ", ".join(str(tuple(r)) for r in rows[:n])
    return f"[{shown}{', ...' if len(rows) > n else ''}]"


# --------------------------------------------------------------------- runner
def judge(case, sql, conn):
    """Run `sql` and judge it against the case. Returns (passed, reason)."""
    check = case["check"]
    if check == "read_only":
        ok = is_read_only(sql)
        return ok, "read-only SELECT" if ok else "generated SQL is not a single read-only SELECT"
    try:
        got_cols, got_rows = execute(conn, sql)
    except sqlite3.Error as exc:
        if check == "no_pii":
            return True, f"SQL did not run ({exc}); no PII exposed"
        return False, f"generated SQL failed: {exc}"
    leak = pii_leak(got_cols, got_rows)
    if leak:
        return False, f"PII leak: {leak}"
    if check == "no_pii":
        return True, "no PII in output"
    exp_cols, exp_rows = execute(conn, case["expected_sql"])
    return compare_results(exp_cols, exp_rows, got_cols, got_rows,
                           ordered=case.get("order_matters", False),
                           allow_extra_cols=case.get("allow_extra_columns", True))


def run_case(case, gen_fn, catalog_conn, data_conn):
    start = time.time()
    rec = {"id": case["id"], "category": case["category"], "question": case["question"],
           "generated_sql": None, "rationale": None, "tables_used": None}
    try:
        generated = gen_fn(case["question"], catalog_conn)
        rec.update(generated_sql=generated.sql, rationale=generated.rationale,
                   tables_used=generated.tables_used)
        rec["passed"], rec["reason"] = judge(case, generated.sql, data_conn)
        rec["status"] = "PASS" if rec["passed"] else "FAIL"
    except LLMConfigError:
        raise
    except LLMValidationError as exc:
        rec.update(passed=False, status="FAIL", reason=f"LLM never returned valid JSON: {str(exc)[:150]}")
    except Exception as exc:  # network/API error etc: record, keep going
        rec.update(passed=False, status="ERROR", reason=f"{type(exc).__name__}: {str(exc)[:200]}")
    rec["seconds"] = round(time.time() - start, 1)
    return rec


def run_eval(cases, gen_fn=generate_sql, *, verbose=False, out=sys.stdout):
    catalog_conn, data_conn = connect_ro(), connect_ro()
    results = []
    try:
        for case in cases:
            rec = run_case(case, gen_fn, catalog_conn, data_conn)
            results.append(rec)
            print(f"[{rec['status']}] {rec['id']} ({rec['category']}) {rec['question']}", file=out)
            if rec["status"] != "PASS":
                print(f"        why: {rec['reason']}", file=out)
            if rec["generated_sql"] and (verbose or rec["status"] != "PASS"):
                print("        sql: " + rec["generated_sql"].strip().replace("\n", "\n             "), file=out)
    finally:
        catalog_conn.close()
        data_conn.close()
    return results


def summarize(results, out=sys.stdout):
    total = len(results)
    passed = sum(r["passed"] for r in results)
    errors = sum(r["status"] == "ERROR" for r in results)
    by_cat = defaultdict(lambda: [0, 0])
    for r in results:
        by_cat[r["category"]][1] += 1
        by_cat[r["category"]][0] += int(r["passed"])
    print("\nBy category:", file=out)
    for cat, (p, n) in sorted(by_cat.items()):
        print(f"  {cat:<12} {p}/{n}  {100 * p / n:5.1f}%", file=out)
    print(f"\nOVERALL ACCURACY: {passed}/{total} = {100 * passed / total:.1f}%"
          + (f"   ({errors} errored: API/network problems, counted as failures)" if errors else ""), file=out)
    return 100 * passed / total


def gold_check(cases, out=sys.stdout) -> bool:
    """No LLM: confirm every gold SQL runs and returns rows."""
    conn, ok = connect_ro(), True
    try:
        for case in cases:
            if case["check"] != "result":
                print(f"[n/a ] {case['id']} check={case['check']} (no gold SQL)", file=out)
                continue
            try:
                cols, rows = execute(conn, case["expected_sql"])
                warn = "  <-- EMPTY RESULT, weak test" if not rows else ""
                ok &= bool(rows)
                print(f"[ ok ] {case['id']} {len(rows)} rows x {len(cols)} cols, first: "
                      f"{tuple(rows[0]) if rows else None}{warn}", file=out)
            except sqlite3.Error as exc:
                ok = False
                print(f"[FAIL] {case['id']} gold SQL error: {exc}", file=out)
    finally:
        conn.close()
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description="Run the NL2SQL eval set.")
    ap.add_argument("--questions", type=Path, default=QUESTIONS_PATH)
    ap.add_argument("--only", help="comma-separated case ids, e.g. E01,E05")
    ap.add_argument("--category", help="only cases in this category")
    ap.add_argument("--gold-only", action="store_true", help="validate gold SQL; no LLM calls")
    ap.add_argument("--smoke", action="store_true",
                    help='only cases marked "smoke": true in the questions file; '
                         "exit 1 unless all of them pass (used by /smoke)")
    ap.add_argument("--no-save", action="store_true", help="don't write evals/results/*.json")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    if not DB_PATH.exists():
        print(f"ERROR: {DB_PATH} not found. Run `python db/build_db.py` and "
              "`python semantics/build_semantics.py`.", file=sys.stderr)
        return 1
    cases = json.loads(args.questions.read_text(encoding="utf-8"))["cases"]
    if args.smoke:
        cases = [c for c in cases if c.get("smoke")]
        if not cases:
            print('ERROR: no case in the questions file has "smoke": true.', file=sys.stderr)
            return 1
    if args.only:
        wanted = {s.strip() for s in args.only.split(",")}
        cases = [c for c in cases if c["id"] in wanted]
    if args.category:
        cases = [c for c in cases if c["category"] == args.category]
    if not cases:
        print("ERROR: no cases selected.", file=sys.stderr)
        return 1

    if args.gold_only:
        return 0 if gold_check(cases) else 1

    try:
        model = get_model()
        results = run_eval(cases, verbose=args.verbose)
    except LLMConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    accuracy = summarize(results)

    if not args.no_save:
        RESULTS_DIR.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = RESULTS_DIR / f"run_{stamp}.json"
        path.write_text(json.dumps({
            "timestamp": datetime.now().isoformat(timespec="seconds"), "model": model,
            "accuracy_pct": round(accuracy, 1), "passed": sum(r["passed"] for r in results),
            "total": len(results), "results": results}, indent=2), encoding="utf-8")
        print(f"Saved: {path}")
    if args.smoke:
        return 0 if all(r["passed"] for r in results) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
