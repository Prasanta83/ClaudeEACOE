"""Build db/itsm.db: create schema, generate synthetic data, encrypt emails, insert.

Usage:  python db/build_db.py
Requires PII_ENCRYPTION_KEY in the environment or .env
(create one with: python scripts/generate_encryption_key.py).
Safe to re-run: the existing database is deleted and rebuilt from scratch.
"""
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from crypto_utils import EncryptionKeyError, encrypt_email, get_fernet  # noqa: E402
from generate_sample_data import generate  # noqa: E402

DB_PATH = ROOT / "db" / "itsm.db"
SCHEMA_PATH = ROOT / "db" / "schema.sql"


def main() -> int:
    try:
        fernet = get_fernet()  # fail fast, before touching any existing database
    except EncryptionKeyError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    groups, users, incidents = generate()
    users = [(uid, name, encrypt_email(email, fernet), dept, is_agent)
             for uid, name, email, dept, is_agent in users]

    DB_PATH.unlink(missing_ok=True)
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        with conn:  # single transaction
            conn.executemany("INSERT INTO assignment_groups VALUES (?, ?)", groups)
            conn.executemany("INSERT INTO users VALUES (?, ?, ?, ?, ?)", users)
            conn.executemany(
                "INSERT INTO incidents VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", incidents)

        print(f"Built {DB_PATH}\n")
        for table in ("assignment_groups", "users", "incidents"):
            n = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            print(f"  {table:<18} {n:>6} rows")
        print("\nIncidents by priority:")
        for pri, n in conn.execute(
                "SELECT priority, COUNT(*) FROM incidents GROUP BY priority ORDER BY priority"):
            print(f"  {pri:<14} {n:>6}")
        print("\nIncidents by status:")
        for st, n in conn.execute(
                "SELECT status, COUNT(*) FROM incidents GROUP BY status ORDER BY COUNT(*) DESC"):
            print(f"  {st:<14} {n:>6}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
