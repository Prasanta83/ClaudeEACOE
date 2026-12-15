"""Streamlit chat front end for the NL2SQL agent.

Run (from the project root):  streamlit run ui/app.py

Calls the agent modules directly (no HTTP API):
  classify_intent -> generate_sql -> execute_sql
and shows the SQL, rationale, tables used and paginated rows, or a warning when the question
is off-topic or the query was blocked by a safety check.
"""
import sqlite3
import sys
from pathlib import Path

import openai
import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from agent.classify_intent import classify_intent  # noqa: E402
from agent.execute_sql import SQLExecutionError, SQLSafetyError, execute_sql  # noqa: E402
from agent.generate_sql import generate_sql  # noqa: E402
from agent.llm_client import LLMConfigError, LLMValidationError  # noqa: E402

PAGE_SIZE = 5
EXAMPLES = [
    "Which assignment groups breached SLA most last month?",
    "What was the mean time to resolve by priority last month?",
    "How many open incidents are unassigned?",
]

st.set_page_config(page_title="ITSM NL2SQL", page_icon="💬", layout="wide")


# ------------------------------------------------------------------ pipeline
def answer(question: str) -> dict:
    """Run one question through the agent. Always returns a dict with a 'kind' key:
    ok | off_topic | blocked | error."""
    try:
        intent = classify_intent(question)
        if not intent.is_valid_question:
            return {"kind": "off_topic", "message": f"This doesn't look like a question about the ITSM "
                    f"ticket data, so nothing was run. ({intent.reason}) Try asking about incidents, "
                    "assignment groups, SLAs or users."}
        generated = generate_sql(question)
        try:
            result = execute_sql(generated.sql)
        except SQLSafetyError as exc:
            return {"kind": "blocked", "sql": generated.sql, "rationale": generated.rationale,
                    "tables_used": generated.tables_used,
                    "message": f"Query blocked by a safety check and NOT run: {exc}"}
        except SQLExecutionError as exc:
            return {"kind": "error", "sql": generated.sql, "message": f"The generated SQL failed to run: {exc}"}
        return {"kind": "ok", "sql": result.sql, "rationale": generated.rationale,
                "tables_used": generated.tables_used,
                "df": pd.DataFrame(result.rows, columns=result.columns)}
    except LLMConfigError as exc:
        return {"kind": "error", "message": f"LLM is not configured: {exc}"}
    except LLMValidationError as exc:
        return {"kind": "error", "message": f"The LLM returned an unusable answer: {exc}"}
    except openai.APIConnectionError:
        return {"kind": "error", "message": "Could not reach the LLM gateway. Check GEP_BASE_URL and your network/VPN."}
    except openai.APIStatusError as exc:
        return {"kind": "error", "message": f"The LLM gateway returned HTTP {exc.status_code}."}
    except (FileNotFoundError, RuntimeError, sqlite3.DatabaseError) as exc:
        return {"kind": "error", "message": f"Database or semantic catalog unavailable: {exc}"}


# ------------------------------------------------------------------ rendering
def render_rows(df: pd.DataFrame, key: str) -> None:
    total = len(df)
    if total == 0:
        st.info("The query ran but returned no rows.")
        return
    pages = max(1, -(-total // PAGE_SIZE))
    page_key = f"page_{key}"
    page = min(max(st.session_state.get(page_key, 1), 1), pages)
    start = (page - 1) * PAGE_SIZE
    st.dataframe(df.iloc[start:start + PAGE_SIZE], use_container_width=True, hide_index=True)
    if pages > 1:
        prev_col, label_col, next_col = st.columns([1, 3, 1])
        if prev_col.button("◀ Prev", key=f"prev_{key}", disabled=page <= 1):
            st.session_state[page_key] = page - 1
            st.rerun()
        label_col.caption(f"Rows {start + 1}–{min(start + PAGE_SIZE, total)} of {total} "
                          f"(page {page}/{pages})")
        if next_col.button("Next ▶", key=f"next_{key}", disabled=page >= pages):
            st.session_state[page_key] = page + 1
            st.rerun()
    else:
        st.caption(f"{total} row(s)")


def render_assistant(msg: dict, key: str) -> None:
    kind = msg["kind"]
    if kind in ("off_topic", "error"):
        st.warning(msg["message"])
    if kind == "blocked":
        st.warning(msg["message"])
    if msg.get("sql"):
        label = "Rejected SQL" if kind in ("blocked", "error") else "Generated SQL"
        st.markdown(f"**{label}**")
        st.code(msg["sql"], language="sql")
    if msg.get("rationale"):
        st.markdown(f"**Rationale:** {msg['rationale']}")
    if msg.get("tables_used"):
        st.markdown("**Tables used:** " + ", ".join(f"`{t}`" for t in msg["tables_used"]))
    if kind == "ok":
        render_rows(msg["df"], key)


# ------------------------------------------------------------------ page
st.title("💬 ITSM question assistant")
st.caption("Ask a question about incidents, assignment groups, SLAs or users. "
           "Queries run read-only, results are capped at 20 rows, and personal data (e.g. emails) is never returned.")

if "messages" not in st.session_state:
    st.session_state.messages = []

with st.sidebar:
    st.header("Try an example")
    clicked = None
    for i, q in enumerate(EXAMPLES):
        if st.button(q, key=f"example_{i}", use_container_width=True):
            clicked = q
    st.divider()
    if st.button("Clear conversation", use_container_width=True):
        st.session_state.messages = []
        st.rerun()

# replay history
for i, m in enumerate(st.session_state.messages):
    with st.chat_message(m["role"]):
        if m["role"] == "user":
            st.markdown(m["content"])
        else:
            render_assistant(m, key=str(i))

question = st.chat_input("Ask a question about the ITSM data…") or clicked
if question:
    st.session_state.messages.append({"role": "user", "content": question})
    with st.chat_message("user"):
        st.markdown(question)
    with st.chat_message("assistant"):
        with st.spinner("Thinking…"):
            result = answer(question)
        msg = {"role": "assistant", **result}
        st.session_state.messages.append(msg)
        render_assistant(msg, key=str(len(st.session_state.messages) - 1))
