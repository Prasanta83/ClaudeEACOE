---
description: Fast end-to-end sanity check (DB, semantic layer, one real question through generate_sql); run before each lab session
allowed-tools: Read, Bash(python:*), PowerShell(python:*)
---

Run a quick smoke test and report PASS/FAIL per step in a short table. Stop at the first failing step and say what to fix. Never read `.env`; never print secrets.

## Steps

1. **Database present and non-empty.**
   - Run `python scripts/check_db.py`.
   - If it exits non-zero because `db/itsm.db` is missing OR any table is empty, run `python db/build_db.py` and then `python scripts/check_db.py` again. A present-but-empty file is a failure, not a pass.
   - If `build_db.py` complains about `PII_ENCRYPTION_KEY`, stop and tell the user to set it in `.env` (generate one with `python scripts/generate_encryption_key.py`; do not echo the key into chat).
2. **Semantic layer.** Always run `python semantics/build_semantics.py` (it is fast, and `build_db.py` wipes the catalog), then `python scripts/check_db.py --catalog` and confirm every `meta_*` table has rows.
3. **One real question through generate_sql.py.** Run `python evals/run_evals.py --smoke --no-save -v`. It picks the case(s) marked `"smoke": true` in `evals/questions.json`, sends the question through `agent/generate_sql.py`, runs the SQL read-only, and compares with that file's expected SQL result. The question and expected answer live only in `questions.json`; do not copy them into this command or restate them from memory. Show the question, the generated SQL and the verdict from the runner's output.
   - Exit code 0 = PASS.
   - A failure from a configuration or network error (`GEP_*` not set, DNS, HTTP 403/401) is a **FAIL of the environment, not of the model**: say so, and name the likely cause (e.g. a wrong `GEP_BASE_URL`).
   - A wrong-result failure is a real FAIL: show the runner's reason.

## Report

One line per step (DB / catalog / question), then `SMOKE: PASS` or `SMOKE: FAIL (step N: reason)`. No commentary beyond what the user needs to fix it. Do not commit anything.
