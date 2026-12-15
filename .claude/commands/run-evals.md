---
description: Run the NL2SQL eval harness, report accuracy with a per-question pass/fail breakdown, and compare with a prior run if a comparable one exists
argument-hint: "[--only E01,E05] [--category date_range] [--gold-only]"
allowed-tools: Read, Glob, Grep, Write, Bash(python:*), PowerShell(python:*)
---

Run the eval harness and report the result. Extra arguments for the runner: $ARGUMENTS

## 1. Find the baseline BEFORE running

Look for a prior result, in this order:
1. `docs/eval_results.md` (a written-up baseline), if it exists;
2. otherwise the newest `evals/results/run_*.json` (saved automatically by every non-`--no-save` run).

Do not assume there is none, and do not assume the one you find is usable. Read it and decide whether it is **comparable**. It is NOT meaningful to compare when any of these hold. Say which one, plainly:
- the question set differs (different case ids, or the question text / gold SQL of a shared id changed): compare only on the shared, unchanged ids and say how many that is, or skip if there are none;
- the baseline is mostly infrastructure failures: more than a third of its cases have `status` `ERROR` (e.g. gateway 403 / connection errors), because those measure the network, not the model;
- a different model (the `model` field) or a different catalog/prompt version is the thing being tested: still compare, but label it as a model/config change, not a regression of the same system;
- the run is a subset (`--only`, `--category`): compare only the cases both runs contain.

If no baseline exists at all, say "no prior result found" explicitly.

## 2. Run

- `--gold-only` in the arguments means no LLM: run `python evals/run_evals.py --gold-only` and report which gold queries run; skip the comparison, since this is not an accuracy run.
- Otherwise run `python evals/run_evals.py -v $ARGUMENTS`. It saves `evals/results/run_<timestamp>.json`.
- If it aborts on configuration (`GEP_*` not set) or every case is `ERROR`, report that as **"no valid accuracy measurement"** with the first error line, and do NOT present 0% as the model's accuracy. Never read `.env`.

## 3. Report

- Accuracy line: `passed/total = X%`, then the by-category breakdown from the runner.
- A table with one row per question: id, category, PASS / FAIL / ERROR, and for a FAIL a one-line reason (wrong rows, unsafe SQL, PII leak, ...) taken from the result's `reason`.
- **Comparison** (only if the baseline is comparable): list **regressions** (PASS before, not now), **improvements** (not before, PASS now), and unchanged counts, with the overall accuracy delta. State which baseline file you used.
- If you decided it is not comparable, say exactly why in one sentence.
- Offer to write the summary to `docs/eval_results.md` as the new baseline, but only write it if the user agrees, and only from a run with valid measurements. Do not commit.

Keep the whole report short enough to read in one screen.
