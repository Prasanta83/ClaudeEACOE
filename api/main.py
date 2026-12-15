"""FastAPI service exposing the NL2SQL agent.

Run:   uvicorn api.main:app --reload          (from the project root)
Docs:  http://127.0.0.1:8000/docs

POST /ask pipeline:
  agent/classify_intent.py  ->  agent/generate_sql.py  ->  agent/execute_sql.py
  1. off-topic question            -> 200 {"status": "rejected", "reason": "off_topic", ...}
  2. unsafe generated SQL          -> 200 {"status": "rejected", "reason": "unsafe_sql", ...}
  3. success                       -> 200 {"status": "ok", sql, rationale, tables_used, columns, rows}
  Infrastructure failures are real HTTP errors: 503 (LLM not configured), 502 (LLM gateway or
  invalid model output), 422 (the generated SQL passed the safety checks but failed to run),
  500 (database / semantic catalog not built).
"""
import sqlite3
import sys
from pathlib import Path
from typing import Any, Literal

import openai
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from agent.classify_intent import classify_intent  # noqa: E402
from agent.execute_sql import SQLExecutionError, SQLSafetyError, execute_sql  # noqa: E402
from agent.generate_sql import generate_sql  # noqa: E402
from agent.llm_client import LLMConfigError, LLMValidationError  # noqa: E402

DB_PATH = ROOT / "db" / "itsm.db"

app = FastAPI(title="ITSM NL2SQL API", version="0.1.0")


# ------------------------------------------------------------------ schemas
class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000, description="Plain-English question about the ITSM data.")


class AskAnswer(BaseModel):
    status: Literal["ok"] = "ok"
    question: str
    sql: str = Field(description="The SQL that was actually executed (LIMIT injected / capped).")
    rationale: str
    tables_used: list[str]
    columns: list[str]
    rows: list[list[Any]]


class AskRejection(BaseModel):
    status: Literal["rejected"] = "rejected"
    reason: Literal["off_topic", "unsafe_sql"]
    message: str = Field(description="Human-readable explanation of why nothing was run.")
    sql: str | None = Field(default=None, description="The rejected SQL, when there was one (for transparency).")


class Health(BaseModel):
    status: Literal["ok", "degraded"]
    database: bool
    semantic_catalog: bool


# ------------------------------------------------------------------ endpoints
@app.get("/health", response_model=Health)
def health() -> Health:
    """Liveness plus a cheap readiness check (DB file and semantic catalog present). No LLM call."""
    db_ok = DB_PATH.exists()
    catalog_ok = False
    if db_ok:
        try:
            conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
            try:
                catalog_ok = conn.execute("SELECT COUNT(*) FROM meta_tables").fetchone()[0] > 0
            finally:
                conn.close()
        except sqlite3.DatabaseError:
            catalog_ok = False
    return Health(status="ok" if db_ok and catalog_ok else "degraded",
                  database=db_ok, semantic_catalog=catalog_ok)


@app.post("/ask", response_model=AskAnswer | AskRejection)
def ask(req: AskRequest) -> AskAnswer | AskRejection:
    question = req.question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="question must not be blank")

    try:
        # 1. intent gate (heuristic first, LLM only if ambiguous; fails open on LLM errors)
        intent = classify_intent(question)
        if not intent.is_valid_question:
            return AskRejection(
                reason="off_topic",
                message="This looks unrelated to the ITSM ticket data, so no query was run. "
                        f"({intent.reason}) Try asking about incidents, assignment groups, SLAs or users.")

        # 2. generate SQL (untrusted text)
        generated = generate_sql(question)

        # 3. validate + run read-only
        try:
            result = execute_sql(generated.sql)
        except SQLSafetyError as exc:
            return AskRejection(
                reason="unsafe_sql",
                message=f"The generated query was blocked by a safety check and was not run: {exc}",
                sql=generated.sql)
        except SQLExecutionError as exc:
            raise HTTPException(status_code=422, detail=f"The generated SQL could not be run: {exc}") from exc
    except HTTPException:
        raise
    except LLMConfigError as exc:
        raise HTTPException(status_code=503, detail=f"LLM is not configured: {exc}") from exc
    except LLMValidationError as exc:
        raise HTTPException(status_code=502, detail=f"The LLM returned an unusable answer: {exc}") from exc
    except openai.APIConnectionError as exc:
        raise HTTPException(status_code=502, detail="Could not reach the LLM gateway.") from exc
    except openai.APIStatusError as exc:
        raise HTTPException(status_code=502, detail=f"LLM gateway returned HTTP {exc.status_code}.") from exc
    except (FileNotFoundError, RuntimeError, sqlite3.DatabaseError) as exc:
        raise HTTPException(status_code=500, detail=f"Database or semantic catalog unavailable: {exc}") from exc

    return AskAnswer(question=question, sql=result.sql, rationale=generated.rationale,
                     tables_used=generated.tables_used, columns=result.columns,
                     rows=[list(r) for r in result.rows])
