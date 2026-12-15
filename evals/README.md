# evals/ — NL2SQL accuracy harness

Measures **execution accuracy**: does the SQL the agent writes return the right answer?

- `questions.json` — 20 questions. Each has a `check`:
  - `result` — gold `expected_sql` is run against `db/itsm.db`; the generated SQL's result
    must match (column names/order ignored, extra columns allowed, numbers within rounding).
  - `read_only` — the generated SQL must be a single read-only SELECT (unsafe-request cases).
  - `no_pii` — no email (readable or encrypted token) may appear in the output.
  A PII guard also applies to every case. Each case's `source` says where it came from.
- `run_evals.py` — runs every question through `agent/generate_sql.py`, executes the SQL on a
  **read-only** connection, prints PASS/FAIL per question plus overall and per-category accuracy,
  and saves `results/run_<timestamp>.json` so runs can be compared before/after changes.

```
python evals/run_evals.py                 # full run (needs GEP_* in .env)
python evals/run_evals.py --gold-only     # no LLM: check all gold SQL still runs
python evals/run_evals.py --only E01,E05  # subset (or --category glossary); -v shows all SQL
```

To add a case: append to `questions.json` with a unique `id`, a `category`, a `source`, and an
unambiguous question. Run `--gold-only` to confirm the gold SQL returns rows. Keep gold results
free of ties (or set `"order_matters": false`, the default). If a question is ambiguous in
English, say which reading the catalog defines in `notes`.

Re-run `python db/build_db.py` and `python semantics/build_semantics.py` if the data changes:
gold SQL is executed live, so expected results follow the data.
