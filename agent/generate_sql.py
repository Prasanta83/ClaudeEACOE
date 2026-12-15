"""Generate SQL for a plain-English question using the semantic catalog.

Usage:  python agent/generate_sql.py "which assignment groups breached SLA most last month?"
        python agent/generate_sql.py --show-context "..."     # also print the catalog slice sent

Steps: (1) retrieve the relevant slice of the semantic catalog (meta_* tables in
db/itsm.db), (2) ask the LLM, via agent/llm_client.py, for exactly three fields:
sql, rationale, tables_used.

NOT done here (Day 3): validating the SQL, enforcing SELECT-only/LIMIT/PII rules,
or executing anything. The returned SQL is untrusted text.
"""
import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

import openai
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from agent.llm_client import LLMConfigError, LLMValidationError, chat_json  # noqa: E402

DB_PATH = ROOT / "db" / "itsm.db"


class GeneratedSQL(BaseModel):
    """What the LLM must return: exactly these three fields."""
    model_config = ConfigDict(extra="forbid")

    sql: str = Field(description="One SQLite SELECT statement that answers the question.")
    rationale: str = Field(description="Plain-English explanation of how the query answers "
                                       "the question, naming any glossary term or metric used.")
    tables_used: list[str] = Field(description="Names of the tables the SQL reads from.")


# ------------------------------------------------------------------ retrieval
_STOPWORDS = set("""a an and are as at be by did do does for from had has have how i in is it
    its me my of on or our show tell that the their them there these this those to us was
    we were what when where which who whom whose why will with you your list give get
    many most much each per all any""".split())


def _stems(text: str) -> set[str]:
    """Crude word stems so 'breached'/'breach'/'breaches' and 'groups'/'group' meet."""
    out = set()
    for w in re.findall(r"[a-z]+", text.lower()):
        if w in _STOPWORDS or len(w) < 3:
            continue
        for suffix in ("ing", "ed", "es", "s"):
            if w.endswith(suffix) and len(w) - len(suffix) >= 3:
                w = w[: -len(suffix)]
                break
        out.add(w.removesuffix("e"))
    return out


def _phrase_in(question: str, phrase: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(phrase)}(?:e?s)?(?!\w)", question, re.IGNORECASE) is not None


def retrieve_context(question: str, conn: sqlite3.Connection) -> dict:
    """Pick the slice of the semantic catalog relevant to `question`.

    - glossary: a term or any synonym appears in the question
    - metrics: a distinctive word of the metric name appears, or the question shares
      3+ content words with its description
    - tables: the question shares words with the table name/description or column names,
      plus tables named by matched glossary/metric entries, plus the tables any selected
      table points at by foreign key (needed to turn ids into names).
      If nothing matches, every table is included.
    - joins: those whose two ends are both selected.
    Columns are included in full for each selected table.
    """
    conn.row_factory = sqlite3.Row
    q_stems = _stems(question)
    all_tables = {r["table_name"]: dict(r) for r in conn.execute("SELECT * FROM meta_tables")}
    columns = [dict(r) for r in conn.execute("SELECT * FROM meta_columns ORDER BY rowid")]

    glossary = []
    for r in conn.execute("SELECT * FROM meta_glossary"):
        names = [r["term"], *json.loads(r["synonyms"] or "[]")]
        # exact phrase ("Sev-1", "agents"), or, for multi-word names only, every content
        # word appears ("open incident" matches "...incidents are still open")
        if any(_phrase_in(question, n) or (len(_stems(n)) >= 2 and _stems(n) <= q_stems)
               for n in names):
            glossary.append(dict(r))

    metrics = []
    for r in conn.execute("SELECT * FROM meta_metrics"):
        name_words = _stems(r["metric_name"].replace("_", " ")) - {"rat", "hour"}
        desc_words = _stems(r["description"] + " " + r["example_question"])
        if (q_stems & name_words) or len(q_stems & desc_words) >= 3:
            metrics.append(dict(r))

    selected = set()
    for t, info in all_tables.items():
        words = _stems(t.replace("_", " ") + " " + info["description"])
        for c in columns:  # column NAMES and allowed values only: descriptions cross-refer
            if c["table_name"] == t:  # to other tables and would match everything
                words |= _stems(c["column_name"].replace("_", " "))
                words |= _stems(" ".join(json.loads(c["allowed_values"] or "[]")))
        if q_stems & words:
            selected.add(t)
    for g in glossary:
        selected |= {t for t in re.findall(r"\b([a-z_]+)\.[a-z_]+", g["maps_to_sql"]) if t in all_tables}
    for m in metrics:
        selected |= {t for t in re.findall(r"\b(?:FROM|JOIN)\s+(\w+)", m["example_sql"]) if t in all_tables}
    selected |= {c["references_table"] for c in columns
                 if c["table_name"] in selected and c["references_table"]}
    if not selected:
        selected = set(all_tables)

    joins = [dict(r) for r in conn.execute("SELECT * FROM meta_joins")
             if r["left_table"] in selected and r["right_table"] in selected]
    return {
        "tables": [{**all_tables[t], "columns": [c for c in columns if c["table_name"] == t]}
                   for t in all_tables if t in selected],
        "glossary": glossary, "metrics": metrics, "joins": joins,
    }


def format_context(ctx: dict) -> str:
    lines = ["## Tables and columns"]
    seen_rules: dict[str, str] = {}
    for t in ctx["tables"]:
        lines.append(f"\n### {t['table_name']}: {t['description']} ({t['row_grain']})")
        if t["notes"]:
            lines.append(f"Notes: {t['notes']}")
        for c in t["columns"]:
            flags = ["PK"] * c["is_primary_key"] + ["nullable"] * c["is_nullable"]
            line = f"- {c['column_name']} {c['data_type']} [{', '.join(flags)}] {c['description']}"
            if c["references_table"]:
                line += f" (FK -> {c['references_table']}.{c['references_column']})"
            if c["allowed_values"]:
                line += f" Allowed: {c['allowed_values']}."
            if c["is_pii"]:
                line += " ** PII: NEVER select, filter or return this column. **"
            note = c["usage_note"]
            if note:
                # The long date-range rule is identical for every timestamp column (only the
                # column name differs): spell it out once, then refer back to it.
                marker = "Stored as 'YYYY-MM-DD HH:MM:SS' text."
                if marker in note:
                    head, rule = note.split(marker, 1)
                    key = rule.replace(c["column_name"], "{col}")
                    if key in seen_rules:
                        note = f"{head}Date-range rule: same as {seen_rules[key]}, using {c['column_name']}."
                    else:
                        seen_rules[key] = c["column_name"]
                line += f" Note: {note}"
            lines.append(line)
    if ctx["glossary"]:
        lines.append("\n## Business glossary (use these mappings exactly)")
        lines += [f"- {g['term']} ({', '.join(json.loads(g['synonyms'] or '[]'))}): "
                  f"{g['definition']} => {g['maps_to_sql']}" for g in ctx["glossary"]]
    if ctx["metrics"]:
        lines.append("\n## Metric definitions (use these formulas exactly)")
        for m in ctx["metrics"]:
            lines.append(f"- {m['metric_name']} ({m['unit']}): {m['description']}\n"
                         f"  population: {m['base_filter']}\n  formula: {m['formula_sql']}\n"
                         f"  example for \"{m['example_question']}\":\n"
                         + "\n".join("    " + s for s in m["example_sql"].splitlines()))
    if ctx["joins"]:
        lines.append("\n## How to join")
        for j in ctx["joins"]:
            lines.append(f"- {j['join_name']}: {j['join_type']} JOIN {j['right_table']} "
                         f"{j['alias_hint']} ON {j['alias_hint']}.{j['right_column']} = "
                         f"{j['left_table']}.{j['left_column']}. {j['description']}")
    return "\n".join(lines)


SYSTEM_PROMPT = """You are an expert SQLite analyst for an IT Service Management (ITSM) ticket database.
Write ONE SQLite SELECT statement that answers the user's question, using only the tables and
columns in the catalog below.

Rules:
- Apply the glossary mappings and metric formulas exactly as given.
- Follow each column's notes, especially for date ranges (half-open intervals, never BETWEEN)
  and for resolving "today" / "last month" against the dataset date given in the notes.
- Never select, filter or return any column marked PII.
- Join only along the documented joins; use distinct aliases when joining a table twice.
- Select only the columns needed to answer, with readable aliases.

{context}"""


def generate_sql(question: str, conn: sqlite3.Connection | None = None) -> GeneratedSQL:
    own = conn is None
    conn = conn or sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        context = format_context(retrieve_context(question, conn))
    finally:
        if own:
            conn.close()
    return chat_json(
        [{"role": "system", "content": SYSTEM_PROMPT.format(context=context)},
         {"role": "user", "content": question}],
        GeneratedSQL)


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate SQL for a question (no execution).")
    parser.add_argument("question")
    parser.add_argument("--show-context", action="store_true",
                        help="print the catalog slice that is sent to the model")
    args = parser.parse_args()

    if not DB_PATH.exists():
        print(f"ERROR: {DB_PATH} not found. Run `python db/build_db.py` then "
              "`python semantics/build_semantics.py`.", file=sys.stderr)
        return 1
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='meta_tables'").fetchone():
            print("ERROR: semantic catalog missing. Run `python semantics/build_semantics.py`.",
                  file=sys.stderr)
            return 1
        if args.show_context:
            print(format_context(retrieve_context(args.question, conn)))
            return 0
        result = generate_sql(args.question, conn)
    except (LLMConfigError, LLMValidationError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except openai.APIConnectionError as exc:
        cause = exc.__cause__
        print("ERROR: could not reach the LLM gateway "
              f"({type(cause).__name__ if cause else 'connection error'}). Check that "
              "GEP_BASE_URL is correct (host name, https://, no stray quotes or spaces) "
              "and that you are on the corporate network/VPN.", file=sys.stderr)
        return 1
    except openai.APIStatusError as exc:
        body = re.sub(r"<[^>]+>", " ", str(exc.message))
        body = " ".join(body.split())[:300]
        print(f"ERROR: gateway returned HTTP {exc.status_code}: {body}", file=sys.stderr)
        return 1
    finally:
        conn.close()

    print(f"SQL:\n{result.sql}\n\nRationale: {result.rationale}\n\nTables used: {', '.join(result.tables_used)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

    
