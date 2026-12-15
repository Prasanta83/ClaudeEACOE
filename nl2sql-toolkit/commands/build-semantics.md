---
description: Author or update the semantic catalog (semantics/), always showing the diff for review first
argument-hint: "[what to add or change, e.g. 'add a metric for mean time to acknowledge']"
allowed-tools: Read, Grep, Glob, Edit, Bash(python:*), Bash(git diff:*), Bash(git status:*), PowerShell(python:*), PowerShell(git diff:*), PowerShell(git status:*)
---

Author or update the semantic catalog for this project. Request: $ARGUMENTS

If no request was given, ask what should change (new glossary term, metric, join, column note) rather than guessing.

## Steps

1. **Orient.** Read `semantics/build_semantics.py` (the curated TABLES, COLUMNS, GLOSSARY, METRICS, JOINS) and `semantics/schema.sql`. `db/schema.sql` is the source of truth for tables and columns; the catalog must describe all of it and nothing that no longer exists.
2. **Propose, don't write yet.** Show the exact diff you intend to make to `semantics/build_semantics.py` (and `semantics/schema.sql` only if the catalog structure itself changes) as a unified diff in your reply. State in one line what each hunk is for. **Stop and wait for approval.** Never edit before the user says yes.
3. **Apply** only after approval, with the smallest edit that does the job.
4. **Show the diff again.** Run `git diff -- semantics/` and show it so the user reviews what actually landed. (If `git diff` shows nothing because the files are untracked, say so and show the changed hunks instead.)
5. **Rebuild the catalog.** `build_db.py` wipes the catalog, so the order is fixed:
   - run `python semantics/build_semantics.py` (add `python db/build_db.py` first only if `db/itsm.db` is missing);
   - report row counts per `meta_*` table and any coverage-check failure verbatim.
6. **Sanity-check the effect.** Run `python agent/generate_sql.py --show-context "<one question touching the change>"` (no LLM call) and confirm the new entry appears in the retrieved context. If it does not, say so and explain why (retrieval keywords), instead of declaring success.

## Rules to keep

- Every timestamp/date column carries the half-open interval note: `col >= first day of period AND col < first day of next period`, never `BETWEEN` with a plain end date.
- `users.email` stays flagged as PII; never add a metric or example that selects it.
- Metrics need example SQL that actually runs: execute it read-only against `db/itsm.db` before proposing it.
- Do not commit anything.
- A PostToolUse hook reminds you to rebuild after any edit under `semantics/`; that reminder is expected, and step 5 is the answer to it.
