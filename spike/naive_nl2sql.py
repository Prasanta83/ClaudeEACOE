"""Day 1 naive NL2SQL spike. Deliberately minimal: the baseline the rest of the week improves.

Usage:  python spike/naive_nl2sql.py "how many incidents are there?"

Sends the raw schema + question to the LLM gateway, runs whatever SQL comes back
against db/itsm.db, and prints the rows. NO validation, NO safety checks, NO extra
context, and a normal read-write connection. The weaknesses are the point.

Env (via .env): GEP_BASE_URL, GEP_API_KEY, GEP_MODEL
"""
import os
import sqlite3
import sys
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

question = sys.argv[1]
schema = (ROOT / "db" / "schema.sql").read_text(encoding="utf-8")

client = OpenAI(base_url=os.environ["GEP_BASE_URL"], api_key=os.environ["GEP_API_KEY"])
response = client.chat.completions.create(
    model=os.environ["GEP_MODEL"],
    messages=[
        {"role": "system",
         "content": "You write SQLite queries. Reply with a single SQL query and nothing else."},
        {"role": "user", "content": f"{schema}\n\nQuestion: {question}"},
    ],
)
sql = response.choices[0].message.content.strip()
# Models often wrap SQL in ```sql fences despite instructions; strip them so it can run.
if sql.startswith("```"):
    sql = sql.strip("`").removeprefix("sql").strip()

print(f"SQL:\n{sql}\n")

conn = sqlite3.connect(ROOT / "db" / "itsm.db")
cursor = conn.execute(sql)
rows = cursor.fetchall()
conn.commit()

if cursor.description:
    headers = [d[0] for d in cursor.description]
    widths = [max(len(str(v)) for v in [h] + [r[i] for r in rows]) for i, h in enumerate(headers)]
    line = " | ".join(h.ljust(w) for h, w in zip(headers, widths))
    print(line)
    print("-+-".join("-" * w for w in widths))
    for row in rows:
        print(" | ".join(str(v).ljust(w) for v, w in zip(row, widths)))
    print(f"\n({len(rows)} rows)")
else:
    print(f"Statement executed. Rows affected: {cursor.rowcount}")
conn.close()
