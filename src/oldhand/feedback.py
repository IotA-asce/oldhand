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


def summarize_feedback(
    root: Path,
    *,
    date_range: tuple[date, date] | None = None,
) -> dict[str, Any]:
    """Summarize durable local feedback with latest-wins semantics per (event_id, judge)."""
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
