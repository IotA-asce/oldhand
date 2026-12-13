"""Oldhand: durable local usefulness feedback layer."""

from __future__ import annotations

from datetime import date, datetime
import json
from pathlib import Path
import re
import sys
from typing import Any

from .constants import (
    FEEDBACK_CHANGED_TASK,
    FEEDBACK_JUDGES,
    FEEDBACK_LABELS,
    FEEDBACK_SUFFICIENCY,
)
from .workspace import archive_lock, display_path


def feedback_path(root: Path) -> Path:
    """Return canonical path for durable local feedback events (outside `.oldhand/`)."""
    return root / "feedback" / "events.jsonl"


def _find_retrieval_event(root: Path, event_id: str) -> dict[str, Any] | None:
    """Resolve a retrieval event by exact `event_id` or `'latest'`."""
    log = root / ".oldhand" / "retrieval.jsonl"
    if not log.exists():
        return None
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None

    want_latest = event_id == "latest"
    for line in reversed(lines):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        if rec.get("action") not in ("search", "show"):
            continue
        eid = rec.get("event_id")
        if not isinstance(eid, str) or not eid:
            continue
        if want_latest or eid == event_id:
            return rec
    return None


def record_feedback(
    root: Path,
    event_id: str,
    label: str,
    sufficiency: str = "unknown",
    changed_task: str = "unknown",
    judge: str = "unknown",
    json_output: bool = False,
) -> int:
    """Append one content-free usefulness feedback row for a logged retrieval event."""
    if label not in FEEDBACK_LABELS:
        print(f"Invalid feedback label: {label}", file=sys.stderr)
        return 2
    if sufficiency not in FEEDBACK_SUFFICIENCY:
        print(f"Invalid feedback sufficiency: {sufficiency}", file=sys.stderr)
        return 2
    if changed_task not in FEEDBACK_CHANGED_TASK:
        print(f"Invalid feedback changed-task value: {changed_task}", file=sys.stderr)
        return 2
    if judge not in FEEDBACK_JUDGES:
        print(f"Invalid feedback judge: {judge}", file=sys.stderr)
        return 2

    matched = _find_retrieval_event(root, event_id)
    if matched is None:
        if event_id == "latest":
            print("No logged retrieval event with an event_id found.", file=sys.stderr)
        else:
            print(f"Unknown retrieval event id: {event_id}", file=sys.stderr)
        return 1

    resolved_event_id = str(matched["event_id"])
    row = {
        "schema": 1,
        "at": datetime.now().astimezone().replace(microsecond=0).isoformat(),
        "event_id": resolved_event_id,
        "action": str(matched["action"]),
        "label": label,
        "sufficiency": sufficiency,
        "changed_task": changed_task,
        "judge": judge,
    }
    path = feedback_path(root)
    with archive_lock(root, "feedback"):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    if json_output:
        print(json.dumps(row, ensure_ascii=False, indent=2))
    else:
        print(
            f"Recorded feedback for {resolved_event_id} ({row['action']}): "
            f"label={label}, sufficiency={sufficiency}, "
            f"changed_task={changed_task}, judge={judge}"
        )
    return 0


def _load_feedback_records(
    root: Path,
    *,
    date_range: tuple[date, date] | None = None,
) -> tuple[bool, int, list[dict[str, Any]], dict[tuple[str, str], dict[str, Any]]]:
    """Load valid feedback rows and apply latest-wins deduplication per (event_id, judge)."""
    path = feedback_path(root)
    log_available = path.exists()
    malformed_events = 0
    raw_rows: list[dict[str, Any]] = []
    start_iso = end_iso = None
    if date_range is not None:
        start_iso, end_iso = (bound.isoformat() for bound in date_range)

    if log_available:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                malformed_events += 1
                continue
            if not isinstance(rec, dict):
                malformed_events += 1
                continue
            at = rec.get("at")
            eid = rec.get("event_id")
            action = rec.get("action")
            label = rec.get("label")
            sufficiency = rec.get("sufficiency")
            changed_task = rec.get("changed_task")
            judge = rec.get("judge")
            if (
                not isinstance(at, str)
                or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", at[:10])
                or not isinstance(eid, str)
                or not eid
                or action not in ("search", "show")
                or label not in FEEDBACK_LABELS
                or sufficiency not in FEEDBACK_SUFFICIENCY
                or changed_task not in FEEDBACK_CHANGED_TASK
                or judge not in FEEDBACK_JUDGES
            ):
                malformed_events += 1
                continue
            try:
                datetime.fromisoformat(at[:10])
            except ValueError:
                malformed_events += 1
                continue
            day = at[:10]
            if date_range is not None and not (start_iso <= day <= end_iso):
                continue
            raw_rows.append(rec)

    effective: dict[tuple[str, str], dict[str, Any]] = {}
    for row in raw_rows:
        effective[(str(row["event_id"]), str(row["judge"]))] = row

    return log_available, malformed_events, raw_rows, effective


def summarize_feedback(
    root: Path,
    *,
    date_range: tuple[date, date] | None = None,
) -> dict[str, Any]:
    """Summarize durable local feedback with latest-wins semantics per (event_id, judge)."""
    log_available, malformed_events, raw_rows, effective = _load_feedback_records(
        root, date_range=date_range,
    )

    by_label: dict[str, int] = {}
    by_sufficiency: dict[str, int] = {}
    by_changed_task: dict[str, int] = {}
    by_judge: dict[str, int] = {}
    for row in effective.values():
        lbl = str(row["label"])
        suf = str(row["sufficiency"])
        chg = str(row["changed_task"])
        jdg = str(row["judge"])
        by_label[lbl] = by_label.get(lbl, 0) + 1
        by_sufficiency[suf] = by_sufficiency.get(suf, 0) + 1
        by_changed_task[chg] = by_changed_task.get(chg, 0) + 1
        by_judge[jdg] = by_judge.get(jdg, 0) + 1

    raw_count = len(raw_rows)
    effective_count = len(effective)
    useful = by_label.get("useful", 0)
    return {
        "log_available": log_available,
        "raw_events": raw_count,
        "judgments": effective_count,
        "corrections": raw_count - effective_count,
        "malformed_events": malformed_events,
        "useful_rate": round(useful / effective_count, 4) if effective_count else None,
        "by_label": by_label,
        "by_sufficiency": by_sufficiency,
        "by_changed_task": by_changed_task,
        "by_judge": by_judge,
    }


def feedback_summary_cmd(root: Path, json_output: bool = False) -> int:
    """Print summary of recorded local usefulness feedback."""
    summary = summarize_feedback(root)
    if json_output:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    path = display_path(root, feedback_path(root))
    print(f"feedback log: {path} ({'present' if summary['log_available'] else 'missing'})")
    print(
        f"judgments: {summary['judgments']} effective "
        f"({summary['raw_events']} raw, {summary['corrections']} correction(s), "
        f"{summary['malformed_events']} malformed)"
    )
    if summary["useful_rate"] is not None:
        print(f"useful rate: {summary['useful_rate']:.0%}")
    else:
        print("useful rate: N/A")
    if summary["by_label"]:
        print("by label: " + ", ".join(f"{k}={v}" for k, v in sorted(summary["by_label"].items())))
    if summary["by_sufficiency"]:
        print(
            "by sufficiency: "
            + ", ".join(f"{k}={v}" for k, v in sorted(summary["by_sufficiency"].items()))
        )
    if summary["by_changed_task"]:
        print(
            "by changed_task: "
            + ", ".join(f"{k}={v}" for k, v in sorted(summary["by_changed_task"].items()))
        )
    if summary["by_judge"]:
        print("by judge: " + ", ".join(f"{k}={v}" for k, v in sorted(summary["by_judge"].items())))
    return 0


def _load_retrieval_events_by_id(root: Path) -> dict[str, dict[str, Any]]:
    """Index logged retrieval events by `event_id`, failing open if absent or corrupt."""
    log = root / ".oldhand" / "retrieval.jsonl"
    if not log.exists():
        return {}
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    by_id: dict[str, dict[str, Any]] = {}
    for line in lines:
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        eid = rec.get("event_id")
        if isinstance(eid, str) and eid and rec.get("action") in ("search", "show"):
            by_id[eid] = rec
    return by_id


def _existing_eval_queries(root: Path, split: str) -> set[str]:
    """Return normalized existing queries from `eval/queries.jsonl` or `eval/holdout.jsonl`."""
    filename = "queries.jsonl" if split == "regression" else "holdout.jsonl"
    path = root / "eval" / filename
    if not path.exists():
        return set()
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return set()
    out: set[str] = set()
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        try:
            obj = json.loads(stripped)
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("q"), str):
            q_norm = obj["q"].strip().lower()
            if q_norm:
                out.add(q_norm)
    return out


def collect_eval_proposals(
    root: Path,
    *,
    split: str = "regression",
    judge: str | None = None,
) -> dict[str, Any]:
    """Build read-only draft eval cases from `'missed'` feedback judgments."""
    _, _, _, effective = _load_feedback_records(root)
    missed_rows = [
        row for row in effective.values()
        if row["label"] == "missed" and (judge is None or row["judge"] == judge)
    ]
    missed_rows.sort(key=lambda r: (str(r["at"]), str(r["event_id"]), str(r["judge"])))

    by_id = _load_retrieval_events_by_id(root)
    existing_regression = _existing_eval_queries(root, "regression")
    existing_holdout = _existing_eval_queries(root, "holdout")
    target_file = "eval/queries.jsonl" if split == "regression" else "eval/holdout.jsonl"

    proposals: list[dict[str, Any]] = []
    unresolved: list[dict[str, str]] = []
    for row in missed_rows:
        eid = str(row["event_id"])
        retrieval = by_id.get(eid)
        query_raw = retrieval.get("query") if retrieval is not None else None
        if (
            retrieval is None
            or retrieval.get("action") != "search"
            or not isinstance(query_raw, str)
            or not query_raw.strip()
        ):
            unresolved.append({
                "event_id": eid,
                "judge": str(row["judge"]),
                "reason": "retrieval_event_unavailable_or_not_search",
            })
            continue
        query_text = query_raw.strip()
        q_norm = query_text.lower()
        proposals.append({
            "event_id": eid,
            "at": str(row["at"]),
            "judge": str(row["judge"]),
            "human_confirmed": row["judge"] == "human",
            "query": query_text,
            "returned_ids": list(retrieval.get("returned") or []),
            "already_in_eval": q_norm in existing_regression,
            "already_in_holdout": q_norm in existing_holdout,
            "split": split,
            "target_file": target_file,
            "draft_row": {"q": query_text, "expect": ["<expected-record-id>"]},
        })

    return {
        "split": split,
        "target_file": target_file,
        "judge_filter": judge,
        "mutated": False,
        "count": len(proposals),
        "proposals": proposals,
        "unresolved": unresolved,
    }


def propose_eval_cases(
    root: Path,
    *,
    split: str = "regression",
    judge: str | None = None,
    json_output: bool = False,
) -> int:
    """Emit read-only draft eval cases from `'missed'` feedback judgments.

    Never modifies `eval/queries.jsonl` or `eval/holdout.jsonl`; proposed cases
    require explicit review and concrete expected record IDs before being added.
    """
    if split not in ("regression", "holdout"):
        print(f"Invalid split: {split}", file=sys.stderr)
        return 2
    if judge is not None and judge not in FEEDBACK_JUDGES:
        print(f"Invalid feedback judge: {judge}", file=sys.stderr)
        return 2

    payload = collect_eval_proposals(root, split=split, judge=judge)
    target_file = payload["target_file"]
    proposals = payload["proposals"]
    unresolved = payload["unresolved"]

    if json_output:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if not proposals and not unresolved:
        print(f"No 'missed' feedback judgments available to propose for {target_file}.")
        return 0

    print(
        f"Proposed {len(proposals)} draft eval case(s) for {target_file} "
        "(read-only; nothing written):"
    )
    for idx, item in enumerate(proposals, 1):
        confirm_tag = (
            "[HUMAN CONFIRMED]"
            if item["human_confirmed"]
            else f"[NEEDS HUMAN REVIEW: judge={item['judge']}]"
        )
        print(f"{idx}. {confirm_tag} {item['query']}")
        returned = ", ".join(item["returned_ids"]) or "none"
        print(f"   event_id: {item['event_id']}   returned: {returned}")
        flags = []
        if item["already_in_eval"]:
            flags.append("already in eval/queries.jsonl")
        if item["already_in_holdout"]:
            flags.append("already in eval/holdout.jsonl")
        if flags:
            print(f"   note: {'; '.join(flags)}")
        print(f"   draft: {json.dumps(item['draft_row'], ensure_ascii=False)}")
    if unresolved:
        print()
        print(
            f"Unresolved 'missed' judgment(s): {len(unresolved)} "
            "(matching search event missing from .oldhand/retrieval.jsonl)"
        )
    return 0
