"""Is this message a question about the ITSM data at all?  (a cheap gate before generate_sql)

Usage:  python agent/classify_intent.py "which groups breached SLA last month?"
        python agent/classify_intent.py --no-llm "hello"     # heuristic only: True / False / None

Two stages:
  1. heuristic_intent(): keyword overlap between the message and the semantic catalog's
     vocabulary (db/itsm.db meta_* tables). Returns
         True   clear domain match,
         False  obvious greeting / thanks / off-topic chit-chat (and no domain words),
         None   ambiguous.
     No network, no cost.
  2. classify_intent(): when the heuristic says None, ask the LLM through
     agent/llm_client.py (the shared client) for an IntentClassification.
     FAIL OPEN: if that call errors for any reason (config, network, gateway, or
     unparseable output), the message is treated as a valid question, so a gateway
     hiccup never blocks a real user. This is a convenience gate, not a security
     control: SQL safety is enforced elsewhere (Day 3).
"""
import argparse
import json
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from agent.generate_sql import _stems  # noqa: E402  (same stemming as catalog retrieval)
from agent.llm_client import chat_json  # noqa: E402

DB_PATH = ROOT / "db" / "itsm.db"


# ------------------------------------------------------------------ result types
class IntentClassification(BaseModel):
    """What the LLM must return: exactly these two fields."""
    model_config = ConfigDict(extra="forbid")

    is_valid_question: bool = Field(description="True if the message is a question or request "
                                                "that could be answered from the ITSM ticket data.")
    reason: str = Field(description="One short sentence explaining the decision.")


class IntentResult(IntentClassification):
    """The same two fields, plus which stage decided."""
    source: Literal["heuristic", "llm", "fail_open"]


# ------------------------------------------------------------------ vocabulary
@dataclass
class Vocabulary:
    strong: set[str] = field(default_factory=set)  # tables, glossary terms/synonyms, metric names
    weak: set[str] = field(default_factory=set)    # column names, allowed values, table descriptions
    tables: list[str] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)  # glossary terms, for the LLM prompt


def _tokens(text: str) -> set[str]:
    """Stems, plus 'p1' / 'sev-1' style tokens that _stems drops for being short."""
    text = text.lower()
    return _stems(text) | {m.replace("-", "") for m in re.findall(r"\b(?:p[1-4]|sev-?[1-4])\b", text)}


def load_vocabulary(conn: sqlite3.Connection) -> Vocabulary:
    v = Vocabulary()
    for name, desc in conn.execute("SELECT table_name, description FROM meta_tables"):
        v.tables.append(name)
        v.strong |= _tokens(name.replace("_", " "))
        v.weak |= _tokens(desc or "")
    for col, allowed in conn.execute("SELECT column_name, allowed_values FROM meta_columns"):
        v.weak |= _tokens(col.replace("_", " "))
        v.weak |= _tokens(" ".join(json.loads(allowed or "[]")))
    for term, synonyms in conn.execute("SELECT term, synonyms FROM meta_glossary"):
        v.terms.append(term)
        v.strong |= _tokens(" ".join([term, *json.loads(synonyms or "[]")]))
    for (name,) in conn.execute("SELECT metric_name FROM meta_metrics"):
        v.strong |= _tokens(name.replace("_", " "))
    v.weak -= v.strong
    return v


# ------------------------------------------------------------------ heuristic
_GREETING = re.compile(
    r"^(?:hi|hii|hello|hey|yo|howdy|greetings|good\s+(?:morning|afternoon|evening|day)|"
    r"thanks|thank\s+you|thx|cheers|ok|okay|cool|great|nice|bye|goodbye|see\s+you|lol)"
    r"(?:\s+(?:there|everyone|all|team|bot|assistant|again|so\s+much|a\s+lot))*"
    r"(?:\s+(?:how\s+are\s+you|how\s+is\s+it\s+going|how'?s\s+it\s+going|what'?s\s+up))?$")
_OFF_TOPIC = re.compile(
    r"\b(?:weather|forecast|joke|poem|song|lyrics|recipe|horoscope|movie|film|"
    r"football|cricket|soccer|basketball|bitcoin|crypto|lottery|capital\s+of|"
    r"meaning\s+of\s+life|write\s+(?:me\s+)?(?:a|an)\s+(?:poem|story|essay|song)|"
    r"tell\s+me\s+a\s+(?:joke|story))\b")


def _heuristic(question: str, vocab: Vocabulary) -> tuple[bool | None, str]:
    stripped = question.strip()
    if not re.search(r"[A-Za-z0-9]", stripped):
        return False, "empty message or no words"

    tokens = _tokens(stripped)
    strong, weak = sorted(tokens & vocab.strong), sorted(tokens & vocab.weak)
    # domain words must back up any single hit: one stray word ("late", "group") is not enough
    if (len(strong) >= 2) or (strong and weak) or (len(strong) + len(weak) >= 3):
        return True, "matches catalog vocabulary: " + ", ".join(strong + weak)

    if not strong and not weak:
        plain = re.sub(r"[^a-z0-9' ]+", " ", stripped.lower())
        plain = " ".join(plain.split())
        if _GREETING.match(plain):
            return False, "greeting or thanks, no data question"
        if _OFF_TOPIC.search(plain):
            return False, "off-topic request, unrelated to ITSM tickets"
    return None, "ambiguous"


def heuristic_intent(question: str, conn: sqlite3.Connection | None = None) -> bool | None:
    """True = clear domain match, False = obvious greeting/off-topic, None = ambiguous."""
    return _with_vocab(conn, lambda v: _heuristic(question, v)[0])


def _with_vocab(conn, fn):
    if conn is not None:
        return fn(load_vocabulary(conn))
    if not DB_PATH.exists():
        raise FileNotFoundError(f"{DB_PATH} not found. Run `python db/build_db.py` then "
                                "`python semantics/build_semantics.py`.")
    own = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        return fn(load_vocabulary(own))
    except sqlite3.OperationalError as exc:
        raise RuntimeError("semantic catalog missing. Run `python semantics/build_semantics.py`.") from exc
    finally:
        own.close()


# ------------------------------------------------------------------ LLM fallback
SYSTEM_PROMPT = """You are a gatekeeper for an NL2SQL assistant. The assistant answers plain-English
questions about IT service management (ITSM) ticket data: incidents (priority, status, SLA,
assignment, open/resolved/closed times, reopen counts), assignment groups (support teams) and users
(agents and end users).

Decide whether the user's message is a question or request that could be answered from that
data. Greetings, thanks, small talk, general-knowledge questions and requests about anything else
are NOT valid. A request to change or delete tickets IS in-domain (it is about the data), so
mark it valid; other safeguards handle it. When truly unsure, prefer valid.

Domain vocabulary: tables {tables}; business terms {terms}."""


def _llm_classify(question: str, vocab: Vocabulary) -> IntentClassification:
    return chat_json(
        [{"role": "system", "content": SYSTEM_PROMPT.format(
            tables=", ".join(vocab.tables), terms=", ".join(vocab.terms))},
         {"role": "user", "content": question}],
        IntentClassification)


def classify_intent(question: str, conn: sqlite3.Connection | None = None,
                    *, use_llm: bool = True) -> IntentResult:
    """Heuristic first; the LLM only when the heuristic is ambiguous; fail open on LLM errors."""
    def run(vocab: Vocabulary) -> IntentResult:
        verdict, why = _heuristic(question, vocab)
        if verdict is not None:
            return IntentResult(is_valid_question=verdict, reason=why, source="heuristic")
        if not use_llm:
            return IntentResult(is_valid_question=True, source="fail_open",
                                reason="ambiguous and LLM disabled; treating as a valid question")
        try:
            out = _llm_classify(question, vocab)
            return IntentResult(**out.model_dump(), source="llm")
        except Exception as exc:  # noqa: BLE001 - any failure of the LLM call fails open
            return IntentResult(is_valid_question=True, source="fail_open",
                                reason=f"LLM classification unavailable ({type(exc).__name__}); "
                                       "treating as a valid question")
    return _with_vocab(conn, run)


# ------------------------------------------------------------------ CLI
def main() -> int:
    ap = argparse.ArgumentParser(description="Classify whether a message is a valid data question.")
    ap.add_argument("question")
    ap.add_argument("--no-llm", action="store_true",
                    help="heuristic only: print True, False or None (ambiguous); no network")
    args = ap.parse_args()
    try:
        if args.no_llm:
            print(heuristic_intent(args.question))
        else:
            r = classify_intent(args.question)
            print(f"is_valid_question: {r.is_valid_question}\nsource: {r.source}\nreason: {r.reason}")
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
