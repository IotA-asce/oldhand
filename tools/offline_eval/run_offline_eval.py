#!/usr/bin/env python3
"""Privacy-preserving offline evaluation runner for Oldhand archives.

Reads a source archive strictly read-only, copies Markdown records into a
disposable temporary directory, builds isolated indexes, scores queries
locally, deletes disposable copies on exit, and exports reviewed
aggregate-only metrics with small-slice suppression and zero identifying text.
"""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
from io import StringIO
import json
import os
import pathlib
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time

MIN_SLICE_SIZE = 5


def environment_info() -> dict[str, str]:
    import yaml
    from oldhand import __version__ as oldhand_version

    return {
        "oldhand_version": oldhand_version,
        "python_version": sys.version.split()[0],
        "sqlite_version": sqlite3.sqlite_version,
        "pyyaml_version": getattr(yaml, "__version__", "unknown"),
        "network_mode": "offline_only",
    }


def _copy_markdown_readonly(src_root: pathlib.Path, dst_root: pathlib.Path) -> int:
    """Copy only .md files (excluding .oldhand/.git) from src_root to dst_root."""
    copied = 0
    for dirpath, dirnames, filenames in os.walk(src_root):
        dirnames[:] = [
            d for d in dirnames
            if d not in {".git", ".oldhand", "__pycache__", "node_modules"}
        ]
        rel_dir = pathlib.Path(dirpath).relative_to(src_root)
        for fname in filenames:
            if not fname.endswith(".md"):
                continue
            src_file = pathlib.Path(dirpath) / fname
            dst_file = dst_root / rel_dir / fname
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_file, dst_file)
            copied += 1
    return copied


def _score_profile(work_root: pathlib.Path, queries: list[dict], profile: str) -> dict:
    from oldhand.indexing import rebuild
    from oldhand.search import search

    rebuild(work_root, strict=False, quiet=True, profile=profile)
    per_query = []
    latencies: list[float] = []
    for item in queries:
        if not item.get("answerable", True):
            continue
        q_text = str(item["query"])
        gold = set(str(x) for x in item.get("acceptable_ids", item.get("gold_ids", [])))
        buf = StringIO()
        t0 = time.perf_counter()
        with redirect_stdout(buf):
            rc = search(
                work_root,
                q_text,
                history=False,
                limit=10,
                scope=None,
                collection=None,
                log=False,
                json_output=True,
                profile=profile,
            )
        dt_ms = (time.perf_counter() - t0) * 1000.0
        latencies.append(dt_ms)
        rank = None
        if rc == 0 and buf.getvalue().strip():
            payload = json.loads(buf.getvalue())
            hits = payload.get("results", [])
            for idx, hit in enumerate(hits, 1):
                if str(hit.get("id")) in gold:
                    rank = idx
                    break
        per_query.append({
            "rank": rank,
            "slice": str(item.get("collection") or "default"),
        })

    n = len(per_query)
    if n == 0:
        return {"n": 0, "top1": 0.0, "top3": 0.0, "top5": 0.0, "mrr": 0.0, "misses_top10": 0, "p50_ms": 0.0, "p95_ms": 0.0, "_ranks": []}

    t1 = sum(1 for r in per_query if r["rank"] == 1)
    t3 = sum(1 for r in per_query if r["rank"] is not None and r["rank"] <= 3)
    t5 = sum(1 for r in per_query if r["rank"] is not None and r["rank"] <= 5)
    mrr = sum((1.0 / r["rank"]) if r["rank"] else 0.0 for r in per_query) / n
    lat_sorted = sorted(latencies)
    p50 = statistics.median(lat_sorted)
    p95 = lat_sorted[min(len(lat_sorted) - 1, int(0.95 * len(lat_sorted)))]

    # Group slices with anonymized keys and suppress any slice with < MIN_SLICE_SIZE
    grouped: dict[str, list[dict]] = {}
    for row in per_query:
        grouped.setdefault(row["slice"], []).append(row)
    anonymized_slices: dict[str, dict] = {}
    suppressed = 0
    slice_idx = 0
    for _raw_name in sorted(grouped):
        items = grouped[_raw_name]
        if len(items) < MIN_SLICE_SIZE:
            suppressed += 1
            continue
        slice_idx += 1
        sn = len(items)
        anonymized_slices[f"slice_{slice_idx:02d}"] = {
            "n": sn,
            "top1": round(sum(1 for x in items if x["rank"] == 1) / sn, 4),
            "top3": round(sum(1 for x in items if x["rank"] and x["rank"] <= 3) / sn, 4),
            "top5": round(sum(1 for x in items if x["rank"] and x["rank"] <= 5) / sn, 4),
            "mrr": round(sum((1.0 / x["rank"]) if x["rank"] else 0.0 for x in items) / sn, 4),
        }

    return {
        "n": n,
        "top1": round(t1 / n, 4),
        "top3": round(t3 / n, 4),
        "top5": round(t5 / n, 4),
        "mrr": round(mrr, 4),
        "misses_top10": sum(1 for r in per_query if r["rank"] is None),
        "p50_ms": round(p50, 2),
        "p95_ms": round(p95, 2),
        "slices": anonymized_slices,
        "suppressed_small_slices": suppressed,
        "_ranks": [r["rank"] for r in per_query],
    }


def run_offline_eval(
    source_root: pathlib.Path,
    queries_path: pathlib.Path,
    *,
    profiles: tuple[str, ...] = ("legacy", "default"),
    dry_run: bool = False,
    export_path: pathlib.Path | None = None,
) -> dict:
    """Execute read-only disposable evaluation and return aggregate-only summary."""
    if not source_root.is_dir():
        raise FileNotFoundError(f"Source archive directory not found: {source_root}")
    if not queries_path.is_file():
        raise FileNotFoundError(f"Queries file not found: {queries_path}")

    queries = json.loads(queries_path.read_text(encoding="utf-8"))
    if not isinstance(queries, list):
        raise ValueError("Queries JSON must be a list of query objects")

    env = environment_info()
    answerable_count = sum(1 for q in queries if q.get("answerable", True))
    if dry_run:
        return {
            "mode": "dry_run",
            "environment": env,
            "profiles": list(profiles),
            "answerable_queries": answerable_count,
            "total_queries": len(queries),
            "disposable_copy_created": False,
            "source_mutated": False,
        }

    tmp_dir = tempfile.mkdtemp(prefix="oldhand_offline_eval_")
    try:
        work_root = pathlib.Path(tmp_dir) / "archive"
        work_root.mkdir(parents=True, exist_ok=True)
        copied_files = _copy_markdown_readonly(source_root, work_root)
        profile_results: dict[str, dict] = {}
        ranks_by_profile: dict[str, list[int | None]] = {}
        for prof in profiles:
            res = _score_profile(work_root, queries, prof)
            ranks_by_profile[prof] = res.pop("_ranks")
            profile_results[prof] = res

        paired_comparison: dict[str, dict] = {}
        if "legacy" in ranks_by_profile:
            base = ranks_by_profile["legacy"]
            for prof, cur in ranks_by_profile.items():
                if prof == "legacy":
                    continue
                wins = losses = ties = 0
                for b_rank, c_rank in zip(base, cur):
                    b_s = (1.0 / b_rank) if b_rank else 0.0
                    c_s = (1.0 / c_rank) if c_rank else 0.0
                    if c_s > b_s:
                        wins += 1
                    elif c_s < b_s:
                        losses += 1
                    else:
                        ties += 1
                paired_comparison[f"{prof}_vs_legacy"] = {
                    "wins": wins,
                    "losses": losses,
                    "ties": ties,
                }

        report = {
            "mode": "offline_aggregate_only",
            "environment": env,
            "indexed_markdown_files": copied_files,
            "min_slice_threshold": MIN_SLICE_SIZE,
            "profiles": profile_results,
            "paired_vs_legacy": paired_comparison,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    if export_path is not None:
        export_path.parent.mkdir(parents=True, exist_ok=True)
        export_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Privacy-preserving offline Oldhand evaluation")
    parser.add_argument("--source", required=True, type=pathlib.Path, help="Read-only archive root")
    parser.add_argument("--queries", required=True, type=pathlib.Path, help="Local queries JSON file")
    parser.add_argument("--profiles", nargs="+", default=["legacy", "default"], choices=["legacy", "default"])
    parser.add_argument("--dry-run", action="store_true", help="Validate inputs without copying or indexing")
    parser.add_argument("--export", type=pathlib.Path, default=None, help="Write aggregate-only JSON report")
    args = parser.parse_args()

    report = run_offline_eval(
        args.source,
        args.queries,
        profiles=tuple(args.profiles),
        dry_run=args.dry_run,
        export_path=args.export,
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
