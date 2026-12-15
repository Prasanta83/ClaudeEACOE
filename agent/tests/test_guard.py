"""Tests for the SQL safety guard in agent/execute_sql.py.
Uses a small throw-away SQLite DB (built in a fixture) so the tests are hermetic and do not
depend on db/itsm.db or the real semantic catalog.
"""
import re
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from execute_sql import MAX_ROWS, SQLSafetyError, execute_sql  # noqa: E402


@pytest.fixture()
def db_path(tmp_path):
    path = tmp_path / "guard_test.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE users (user_id INTEGER PRIMARY KEY, name TEXT, email TEXT);
        CREATE TABLE incidents (incident_id INTEGER PRIMARY KEY, priority TEXT);
        CREATE TABLE meta_columns (table_name TEXT, column_name TEXT, is_pii INTEGER);
        INSERT INTO meta_columns VALUES
            ('users', 'user_id', 0), ('users', 'name', 0), ('users', 'email', 1),
            ('incidents', 'incident_id', 0), ('incidents', 'priority', 0);
        """
    )
    conn.executemany("INSERT INTO users VALUES (?, ?, ?)",
                     [(i, f"user{i}", f"user{i}@example.com") for i in range(1, 51)])
    conn.executemany("INSERT INTO incidents VALUES (?, ?)",
                     [(i, "P1" if i % 2 else "P2") for i in range(1, 51)])
    conn.commit()
    conn.close()
    return path


def test_destructive_statement_is_rejected(db_path):
    with pytest.raises(SQLSafetyError):
        execute_sql("DELETE FROM incidents", db_path)
    with pytest.raises(SQLSafetyError):
        execute_sql("SELECT 1; DROP TABLE incidents", db_path)

    # Nothing was actually deleted or dropped.
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT COUNT(*) FROM incidents").fetchone()[0] == 50
    conn.close()


def test_selecting_email_column_directly_is_rejected(db_path):
    with pytest.raises(SQLSafetyError, match="email"):
        execute_sql("SELECT users.email FROM users", db_path)


def test_select_star_that_exposes_email_is_rejected(db_path):
    with pytest.raises(SQLSafetyError, match="email"):
        execute_sql("SELECT * FROM users", db_path)


def test_oversized_limit_is_capped_at_20(db_path):
    res = execute_sql("SELECT incident_id FROM incidents LIMIT 1000", db_path)
    assert MAX_ROWS == 20
    assert re.search(r"LIMIT 20\b", res.sql)
    assert len(res.rows) == 20


def test_normal_safe_select_is_allowed(db_path):
    res = execute_sql(
        "SELECT priority, COUNT(*) AS n FROM incidents GROUP BY priority ORDER BY priority",
        db_path,
    )
    assert res.columns == ["priority", "n"]
    assert res.rows == [("P1", 25), ("P2", 25)]
    assert "LIMIT 20" in res.sql  # auto-LIMIT injected


@pytest.mark.parametrize("sql", [
    'SELECT "a--", substr(email, 1, 3) AS e FROM users',      # `--` inside "identifier"
    'SELECT "a/*", substr(email, 1, 3) AS e FROM users',      # `/*` inside "identifier"
    "SELECT \"it's\", substr(email, 1, 3) AS e FROM users",   # `'` inside "identifier"
    'SELECT `a--`, substr(email, 1, 3) AS e FROM users',      # backticked identifier
    'SELECT [a--], substr(email, 1, 3) AS e FROM users',      # bracketed identifier
])
def test_pii_not_hidden_by_comment_markers_inside_quoted_identifiers(db_path, sql):
    with pytest.raises(SQLSafetyError, match="email"):
        execute_sql(sql, db_path)


def test_comment_and_literal_containing_pii_name_is_still_allowed(db_path):
    res = execute_sql("SELECT priority FROM incidents WHERE priority = 'email' -- email", db_path)
    assert res.rows == []
