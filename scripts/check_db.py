"""Sanity check for db/itsm.db: is it present AND actually populated?

Exit 0 only if every data table has rows. With --catalog, the semantic catalog
(meta_* tables) must be populated too. Read-only; prints one line per table.
"""
import argparse
import sqlite3
import sys
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "db" / "itsm.db"
DATA_TABLES = ["assignment_groups", "users", "incidents"]
META_TABLES = ["meta_tables", "meta_columns", "meta_glossary", "meta_metrics", "meta_joins"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--catalog", action="store_true", help="also require the meta_* tables to have rows")
    args = ap.parse_args()

    if not DB_PATH.exists():
        print(f"MISSING: {DB_PATH}")
        return 1
    tables = DATA_TABLES + (META_TABLES if args.catalog else [])
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    ok = True
    try:
        for t in tables:
            try:
                n = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            except sqlite3.Error as exc:
                n, ok = f"ERROR ({exc})", False
            else:
                ok &= n > 0
            print(f"{t:<18} {n}{'  <-- EMPTY' if n == 0 else ''}")
    finally:
        conn.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
