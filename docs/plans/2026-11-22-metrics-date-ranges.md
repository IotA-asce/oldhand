# Metrics Date Ranges Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Report retrieval activity and daily snapshot coverage over an explicit date range.

**Architecture:** Scan the retrieval log once for available-log totals and the requested window. Derive snapshot coverage from canonical daily history and extend the schema-2 bundle with report fields.

**Tech Stack:** Python, SQLite, unittest, and the native wheel smoke test.

---

1. Add CLI regressions in `tests/test_e2e.py` for inclusive boundaries, invalid ranges, empty history and mixed schema history. Run `PYTHONPATH=src python3 -B -m unittest discover -s tests -p test_e2e.py` and check that the new cases fail before implementation.
2. Add paired `--since` and `--until` arguments in `src/oldhand/cli.py`. Validate ISO dates and increasing order before archive resolution. In `src/oldhand/analysis.py`, retain available-log totals in `latest` and add an optional `observation_window` and an always-present `snapshot_coverage` at bundle level. An explicit window selects history rows. Without a window, coverage spans the first and last saved days, if available. Represent gaps as date intervals.
3. Keep older snapshot fields and the daily recording schedule. The window assigns valid events by recorded calendar date. Malformed and blank counts remain available-log provenance. Test mixed-version re-export, missing logs, duplicate days and content exclusion. Smoke-test a synthetic export produced by a prior release and a clean installed wheel.
4. Update `docs/METRICS.md`, `docs/CLI_SPEC.md` and `CHANGELOG.md`. Run `python3 -B tools/verify.py`, `python3 -B tools/run_synthetic_benchmark.py --verify`, `uv build`, `python3 -B tools/check_distribution.py` and `git diff --check`. Commit, verify native branch CI, then fast-forward and push main.
