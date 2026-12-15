"""Populate the meta_* semantic catalog in db/itsm.db.

Usage:  python semantics/build_semantics.py [path/to/itsm.db]
Run AFTER `python db/build_db.py` (which recreates the database and so wipes meta_*).

Structure (tables, columns, types, nullability, primary/foreign keys, allowed values)
is READ from db/schema.sql, so it can't drift from the real schema. Business meaning
(descriptions, glossary, metrics, join notes) is curated below. The build FAILS if any
table, column or foreign key in db/schema.sql has no curated description, or if a
curated entry refers to something no longer in the schema.
"""
import json
import re
import sqlite3
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from generate_sample_data import AS_OF, WINDOW_START  # noqa: E402

DB_PATH = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "db" / "itsm.db"
CORE_SCHEMA = ROOT / "db" / "schema.sql"
META_SCHEMA = ROOT / "semantics" / "schema.sql"

# "Today" for this dataset is the day after the last data point, NOT the wall clock.
# (Data is frozen at AS_OF for reproducible evals, so 'last month' must be resolved
# against this date; date('now') would drift out of the data window.)
TODAY = (AS_OF + timedelta(days=1)).date()
THIS_MONTH = TODAY.replace(day=1)
LAST_MONTH = (THIS_MONTH - timedelta(days=1)).replace(day=1)
LM_START, LM_END = LAST_MONTH.isoformat(), THIS_MONTH.isoformat()
LM_LAST_DAY = (THIS_MONTH - timedelta(days=1)).isoformat()
LAST_MONTH_FILTER = "i.opened_at >= '{}' AND i.opened_at < '{}'".format(LM_START, LM_END)


def timestamp_note(col: str) -> str:
    return (
        f"Stored as 'YYYY-MM-DD HH:MM:SS' text. Filter a relative range with a half-open "
        f"interval: {col} >= '<first day of period>' AND {col} < '<first day of the NEXT "
        f"period>'. Example, 'last month': {col} >= '{LM_START}' AND {col} < '{LM_END}'. "
        f"NEVER use BETWEEN with a plain end date (e.g. BETWEEN '{LM_START}' AND "
        f"'{LM_LAST_DAY}'): '{LM_LAST_DAY} 14:30:00' sorts AFTER '{LM_LAST_DAY}', so "
        f"everything after midnight on the last day is silently excluded. "
        f"'Today' in this dataset is {TODAY} (not the wall-clock date)."
    )


# ---------------------------------------------------------------- curated meaning
TABLES = {
    "assignment_groups": (
        "The support teams that own and work tickets (e.g. Service Desk, Network Operations).",
        "One row per team.", None),
    "users": (
        "Everyone in the system: support agents who work tickets and end users who raise them.",
        "One row per person.",
        "is_agent = 1 are support agents (can be assigned tickets); is_agent = 0 are end "
        "users (only raise tickets). Contains PII: email."),
    "incidents": (
        "IT service tickets: a problem reported by a caller, owned by a team, worked by an agent.",
        "One row per incident.",
        f"Synthetic data, opened {WINDOW_START.date()} to {AS_OF.date()}; frozen at "
        f"{AS_OF.date()}, so 'today' is {TODAY} and 'last month' is {LAST_MONTH:%B %Y}."),
}

COLUMNS = {  # (table, column): (description, extra usage note or None)
    ("assignment_groups", "group_id"): ("Unique id of the team.", None),
    ("assignment_groups", "group_name"): ("Name of the team, e.g. 'Network Operations'.",
        "Use for display and grouping; join to incidents via assignment_group_id."),
    ("users", "user_id"): ("Unique id of the person.", None),
    ("users", "full_name"): ("The person's display name.", None),
    ("users", "email"): ("The person's email address. PII.",
        "PII: stored as Fernet ciphertext, never as readable text. Do NOT select, return, "
        "filter or join on it; its value is unusable and must not appear in any output."),
    ("users", "department"): ("Business department. For end users this is where they work; "
        "for agents it is the support team name.", None),
    ("users", "is_agent"): ("1 = support agent who can be assigned tickets; 0 = end user who "
        "only raises them.", "Assignees are always agents (1); callers are always end users (0)."),
    ("incidents", "incident_id"): ("Ticket number, e.g. INC0010001.", None),
    ("incidents", "short_description"): ("One-line summary of the problem, as reported.", None),
    ("incidents", "category"): ("Top-level type of problem, e.g. Network, Hardware, Security.", None),
    ("incidents", "subcategory"): ("More specific type within the category, e.g. VPN.",
        "Only meaningful together with category."),
    ("incidents", "priority"): ("How serious the ticket is. Drives the SLA target.",
        "Use the exact strings including the number prefix. 'P1'/'Sev-1' = '1 - Critical' "
        "(see meta_glossary). Sorts correctly as text, 1 - Critical first."),
    ("incidents", "impact"): ("How many people/services are affected.", None),
    ("incidents", "urgency"): ("How quickly it must be fixed.", None),
    ("incidents", "status"): ("Where the ticket is in its life cycle.",
        "Open work = New, In Progress, On Hold. Finished = Resolved, Closed. Cancelled "
        "tickets were withdrawn and are never resolved."),
    ("incidents", "assignment_group_id"): ("The team that owns the ticket.",
        "Join to assignment_groups for the team name."),
    ("incidents", "assigned_to_id"): ("The agent working the ticket.",
        "NULL = not yet picked up. Use LEFT JOIN to users if unassigned tickets must be kept."),
    ("incidents", "caller_id"): ("The end user who reported the problem.", None),
    ("incidents", "opened_at"): ("When the ticket was raised. Use this to place a ticket in "
        "a reporting period for questions about tickets OPENED/RAISED/CREATED/RECEIVED in it "
        "(and for rates and averages that cohort tickets by when they started). For tickets "
        "RESOLVED or CLOSED in a period, filter on resolved_at or closed_at instead.", None),
    ("incidents", "resolved_at"): ("When a fix was provided.",
        "NULL until resolved (and always NULL for Cancelled). Comparisons exclude NULL rows. "
        "Use this column, not opened_at, for 'resolved in <period>' questions, e.g. "
        "'how many incidents were resolved last month'."),
    ("incidents", "closed_at"): ("When the ticket was formally closed or cancelled.",
        "NULL while still open or only Resolved. Cancelled tickets have closed_at but no "
        "resolved_at. Use this column for 'closed in <period>' questions."),
    ("incidents", "sla_target_hours"): ("Hours allowed to resolve, set by priority "
        "(Critical 4, High 8, Moderate 24, Low 72).", None),
    ("incidents", "sla_breached"): ("1 if the SLA target was missed, else 0. Precomputed.",
        "Use SUM/AVG of this column rather than recomputing. Cancelled tickets are never "
        "breached; open tickets count as breached once their age exceeds the target."),
    ("incidents", "reopen_count"): ("How many times the ticket was reopened after being "
        "resolved.", "0 for tickets that were never resolved."),
}

GLOSSARY = [  # (term, synonyms, definition, maps_to_sql)
    ("P1", ["Sev-1", "Sev1", "Severity 1", "Priority 1", "Critical"],
     "Highest-priority incident.", "incidents.priority = '1 - Critical'"),
    ("P2", ["Sev-2", "Sev2", "Priority 2", "High priority"],
     "High-priority incident.", "incidents.priority = '2 - High'"),
    ("P3", ["Sev-3", "Sev3", "Priority 3", "Moderate priority"],
     "Moderate-priority incident.", "incidents.priority = '3 - Moderate'"),
    ("P4", ["Sev-4", "Sev4", "Priority 4", "Low priority"],
     "Low-priority incident.", "incidents.priority = '4 - Low'"),
    ("open incident", ["open ticket", "active", "unresolved", "backlog"],
     "A ticket still being worked: New, In Progress or On Hold.",
     "incidents.status IN ('New', 'In Progress', 'On Hold')"),
    ("breached SLA", ["SLA breach", "missed SLA", "SLA miss", "late"],
     "A ticket that missed its SLA target.", "incidents.sla_breached = 1"),
    ("unassigned", ["not picked up", "no owner"],
     "A ticket no agent has picked up yet.", "incidents.assigned_to_id IS NULL"),
    ("agent", ["support agent", "engineer", "analyst"],
     "A support person who can be assigned tickets.", "users.is_agent = 1"),
    ("end user", ["caller", "requester", "reporter"],
     "A person who raises tickets but cannot be assigned them.", "users.is_agent = 0"),
    ("VIP customer", ["VIP", "VIP user", "executive", "VIP caller"],
     "A person who belongs to the Executive department and gets priority treatment. "
     "Filter on the caller's department: join incidents.caller_id to users and use the "
     "mapping below. NOTE: the current dataset has no 'Executive' department, so this "
     "matches no rows.",
     "users.department = 'Executive'"),
]

METRICS = [  # (name, description, unit, base_filter, formula, question, example_sql)
    ("sla_breach_rate",
     "Share of incidents that missed their SLA target. Cancelled tickets are excluded "
     "(they can never breach and would dilute the rate). Place incidents in a period by opened_at.",
     "percent", "status <> 'Cancelled'",
     "ROUND(100.0 * SUM(sla_breached) / COUNT(*), 1)",
     "Which assignment groups breached SLA most last month?",
     "SELECT g.group_name,\n"
     "       ROUND(100.0 * SUM(i.sla_breached) / COUNT(*), 1) AS sla_breach_rate_pct,\n"
     "       COUNT(*) AS incidents\n"
     "FROM incidents i\n"
     "JOIN assignment_groups g ON g.group_id = i.assignment_group_id\n"
     f"WHERE i.status <> 'Cancelled' AND {LAST_MONTH_FILTER}\n"
     "GROUP BY g.group_name\n"
     "ORDER BY sla_breach_rate_pct DESC;"),
    ("mttr_hours",
     "Mean time to resolve: average hours from opened to resolved, over incidents that "
     "were actually resolved. Place incidents in a period by opened_at.",
     "hours", "resolved_at IS NOT NULL",
     "ROUND(AVG((julianday(resolved_at) - julianday(opened_at)) * 24), 1)",
     "What was the mean time to resolve by priority last month?",
     "SELECT i.priority,\n"
     "       ROUND(AVG((julianday(i.resolved_at) - julianday(i.opened_at)) * 24), 1) AS mttr_hours,\n"
     "       COUNT(*) AS resolved_incidents\n"
     "FROM incidents i\n"
     f"WHERE i.resolved_at IS NOT NULL AND {LAST_MONTH_FILTER}\n"
     "GROUP BY i.priority\n"
     "ORDER BY i.priority;"),
    ("reopen_rate",
     "Share of finished (Resolved or Closed) incidents that were reopened at least once. "
     "Place incidents in a period by opened_at.",
     "percent", "status IN ('Resolved', 'Closed')",
     "ROUND(100.0 * SUM(reopen_count > 0) / COUNT(*), 1)",
     "Which categories had the highest reopen rate last month?",
     "SELECT i.category,\n"
     "       ROUND(100.0 * SUM(i.reopen_count > 0) / COUNT(*), 1) AS reopen_rate_pct,\n"
     "       COUNT(*) AS finished_incidents\n"
     "FROM incidents i\n"
     f"WHERE i.status IN ('Resolved', 'Closed') AND {LAST_MONTH_FILTER}\n"
     "GROUP BY i.category\n"
     "ORDER BY reopen_rate_pct DESC;"),
]



# keyed by the foreign-key column on incidents; structure is read from the schema,
# the name and guidance are curated.
JOINS = {
    ("incidents", "caller_id"): (
        "incident_caller", "INNER", "caller",
        "The person who REPORTED the incident (always an end user, never NULL).",
        "SELECT caller.department, COUNT(*) AS incidents\n"
        "FROM incidents i\n"
        "JOIN users caller ON caller.user_id = i.caller_id\n"
        f"WHERE {LAST_MONTH_FILTER}\n"
        "GROUP BY caller.department\n"
        "ORDER BY incidents DESC;"),
    ("incidents", "assigned_to_id"): (
        "incident_assignee", "LEFT", "agent",
        "The agent WORKING the incident (always an agent). NULL until picked up, so use LEFT "
        "JOIN to keep unassigned tickets. This is a SECOND path to the same users table: if a "
        "query needs both caller and assignee, join users twice with different aliases "
        "(caller, agent); never reuse one alias for both.",
        "SELECT COALESCE(agent.full_name, '(unassigned)') AS agent, COUNT(*) AS incidents\n"
        "FROM incidents i\n"
        "LEFT JOIN users agent ON agent.user_id = i.assigned_to_id\n"
        f"WHERE {LAST_MONTH_FILTER}\n"
        "GROUP BY agent.full_name\n"
        "ORDER BY incidents DESC;"),
    ("incidents", "assignment_group_id"): (
        "incident_group", "INNER", "g",
        "The TEAM that owns the incident (never NULL).",
        "SELECT g.group_name, COUNT(*) AS incidents\n"
        "FROM incidents i\n"
        "JOIN assignment_groups g ON g.group_id = i.assignment_group_id\n"
        f"WHERE {LAST_MONTH_FILTER}\n"
        "GROUP BY g.group_name\n"
        "ORDER BY incidents DESC;"),
}

PII_COLUMNS = {("users", "email")}


# ---------------------------------------------------------- read db/schema.sql
def read_structure():
    """Load db/schema.sql into a scratch in-memory DB and introspect it."""
    ref = sqlite3.connect(":memory:")
    ref.executescript(CORE_SCHEMA.read_text(encoding="utf-8"))
    tables = [r[0] for r in ref.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
        "ORDER BY rowid")]
    columns, fks = [], []
    for t in tables:
        create_sql = ref.execute(
            "SELECT sql FROM sqlite_master WHERE name = ?", (t,)).fetchone()[0]
        fk_map = {}
        for _id, _seq, ref_table, from_col, to_col, *_ in ref.execute(f"PRAGMA foreign_key_list({t})"):
            fk_map[from_col] = (ref_table, to_col)
            fks.append((t, from_col, ref_table, to_col))
        for _cid, name, ctype, notnull, _dflt, pk in ref.execute(f"PRAGMA table_info({t})"):
            allowed = None
            m = re.search(rf"\b{name}\s+IN\s*\(([^)]*)\)", create_sql, re.IGNORECASE)
            if m:
                allowed = json.dumps([a or b for a, b in re.findall(r"'([^']*)'|(\d+)", m.group(1))])
            columns.append({
                "table": t, "name": name, "type": ctype or "TEXT",
                "nullable": 0 if (notnull or pk) else 1, "pk": 1 if pk else 0,
                "ref": fk_map.get(name), "allowed": allowed,
                "is_timestamp": 1 if name.endswith("_at") else 0,
            })
    ref.close()
    return tables, columns, fks


def check_coverage(tables, columns, fks):
    schema_cols = {(c["table"], c["name"]) for c in columns}
    problems = []
    problems += [f"table without description: {t}" for t in tables if t not in TABLES]
    problems += [f"column without description: {t}.{c}" for t, c in sorted(schema_cols - COLUMNS.keys())]
    problems += [f"foreign key without join entry: {t}.{c}" for t, c, *_ in fks if (t, c) not in JOINS]
    problems += [f"stale curated table: {t}" for t in TABLES if t not in tables]
    problems += [f"stale curated column: {t}.{c}" for t, c in sorted(COLUMNS.keys() - schema_cols)]
    problems += [f"stale curated join: {t}.{c}" for t, c in JOINS if (t, c) not in {(a, b) for a, b, *_ in fks}]
    if problems:
        sys.exit("semantic catalog is out of sync with db/schema.sql:\n  " + "\n  ".join(problems))


# ----------------------------------------------------------------------- main
def main() -> int:
    if not DB_PATH.exists():
        print(f"ERROR: {DB_PATH} not found. Run `python db/build_db.py` first.", file=sys.stderr)
        return 1
    tables, columns, fks = read_structure()
    check_coverage(tables, columns, fks)

    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(META_SCHEMA.read_text(encoding="utf-8"))
        with conn:
            conn.executemany("INSERT INTO meta_tables VALUES (?, ?, ?, ?)",
                             [(t, *TABLES[t]) for t in tables])
            rows = []
            for c in columns:
                desc, note = COLUMNS[(c["table"], c["name"])]
                notes = [n for n in (note, timestamp_note(c["name"]) if c["is_timestamp"] else None) if n]
                ref_t, ref_c = c["ref"] or (None, None)
                rows.append((c["table"], c["name"], c["type"], c["nullable"], c["pk"],
                             int((c["table"], c["name"]) in PII_COLUMNS), c["is_timestamp"],
                             ref_t, ref_c, c["allowed"], desc, " ".join(notes) or None))
            conn.executemany("INSERT INTO meta_columns VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            conn.executemany("INSERT INTO meta_glossary VALUES (?, ?, ?, ?)",
                             [(t, json.dumps(s), d, sql) for t, s, d, sql in GLOSSARY])
            conn.executemany("INSERT INTO meta_metrics VALUES (?,?,?,?,?,?,?)", METRICS)
            conn.executemany(
                "INSERT INTO meta_joins VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(JOINS[(t, c)][0], t, c, rt, rc, JOINS[(t, c)][1], "many-to-one",
                  JOINS[(t, c)][2], JOINS[(t, c)][3], JOINS[(t, c)][4])
                 for t, c, rt, rc in fks])

        print(f"Built semantic catalog in {DB_PATH}\n")
        for t in ("meta_tables", "meta_columns", "meta_glossary", "meta_metrics", "meta_joins"):
            print(f"  {t:<14} {conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]:>4} rows")
        pii = [f"{t}.{c}" for t, c in conn.execute("SELECT table_name, column_name FROM meta_columns WHERE is_pii = 1")]
        print(f"\nPII columns: {', '.join(pii)}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
