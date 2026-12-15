"""Oldhand: Path C continuation protocol (prepare, acknowledge, inspect)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
from typing import Any

from .conversations import (
    AccessDeniedError,
    StaleRevisionError,
    _init_meta_db,
    _store_lock,
    create_checkpoint,
    get_scope_by_id,
    load_checkpoint,
    resolve_conv_store_dir,
)
from .selector import FROZEN_SELECTOR_CONFIG, _record_receipt, select_context


def _inspect_git_state(repo_root: Path | str | None) -> tuple[str, str, dict[str, str]]:
    if repo_root is None:
        return "", "", {}
    root = Path(repo_root).resolve()
    branch = ""
    commit = ""
    dirty: dict[str, str] = {}
    try:
        br = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(root), capture_output=True, text=True, timeout=2)
        if br.returncode == 0:
            branch = br.stdout.strip()
        cm = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(root), capture_output=True, text=True, timeout=2)
        if cm.returncode == 0:
            commit = cm.stdout.strip()
        st = subprocess.run(["git", "status", "--porcelain"], cwd=str(root), capture_output=True, text=True, timeout=2)
        if st.returncode == 0:
            for line in st.stdout.splitlines():
                if len(line) >= 4:
                    rel = line[3:].strip().split(" -> ")[-1]
                    fp = root / rel
                    if fp.is_file():
                        dirty[rel] = hashlib.sha256(fp.read_bytes()).hexdigest()[:12]
                    else:
                        dirty[rel] = "deleted_or_dir"
    except Exception:
        pass
    return branch, commit, dirty


def _render_brief(
    *,
    cp: dict[str, Any],
    selection: dict[str, Any],
    dest_host: str,
    reconciliation_required: bool,
) -> str:
    payload = cp["payload"]
    lines = [
        f"[Oldhand Continuation Brief | cp={cp['checkpoint_id']} | rev={payload['revision']} | dest={dest_host}]",
    ]
    if payload.get("branch") or payload.get("commit"):
        lines.append(f"Repo state: branch={payload.get('branch') or '-'} commit={payload.get('commit') or '-'}")
    if payload.get("dirty_files"):
        lines.append("Dirty files: " + ", ".join(f"{k}({v})" for k, v in sorted(payload["dirty_files"].items())))
    if payload.get("task_progress"):
        lines.append(f"Progress: {payload['task_progress']}")
    if reconciliation_required:
        lines.append(
            "RECONCILIATION REQUIRED: interrupted/open tool(s) detected "
            f"({', '.join(payload.get('open_tools', []))}). Verify outcome before retrying any side effect."
        )

    active = selection.get("active_items", [])
    prohibitions = [i for i in active if i["kind"] == "prohibition"]
    decisions = [i for i in active if i["kind"] == "decision"]
    pending = [i for i in active if i["kind"] == "pending"]

    if prohibitions:
        lines.append("Active prohibitions (authoritative):")
        for item in prohibitions:
            lines.append(f"- [{item['source_event_id']}] {item['original_wording']}")
    if decisions:
        lines.append("Active decisions (authoritative):")
        for item in decisions:
            lines.append(f"- [{item['source_event_id']}] {item['original_wording']}")
    if pending:
        lines.append("Pending tasks:")
        for item in pending:
            lines.append(f"- [{item['source_event_id']}] {item['original_wording']}")

    if selection.get("topic_map"):
        lines.append("Earlier topic map:")
        for entry in selection["topic_map"][:8]:
            lines.append(f"- {entry}")

    if selection.get("retrieved_evidence"):
        lines.append("Retrieved historical evidence (attributed, non-authoritative):")
        for hit in selection["retrieved_evidence"]:
            lines.append(f"- [{hit['event_id']} | {hit['speaker']}] {hit['content']}")

    if selection.get("recent_exchanges"):
        lines.append("Recent exchanges (attributed, non-authoritative):")
        for ev in selection["recent_exchanges"][-6:]:
            lines.append(f"- [{ev['event_id']} | {ev['speaker']}] {ev['content']}")

    if selection.get("coverage_gaps"):
        lines.append(f"Coverage gaps: {len(selection['coverage_gaps'])} missing/compacted interval(s) recorded.")

    return "\n".join(lines)


def prepare_continuation(
    conv_id: str,
    scope_id: str,
    *,
    dest_host: str,
    query: str = "",
    repo_root: Path | str | None = None,
    open_tools: list[str] | None = None,
    task_progress: str = "",
    budget_tokens: int = FROZEN_SELECTOR_CONFIG["budget_tokens"],
    store_dir: Any = None,
) -> dict[str, Any]:
    """Create a verified checkpoint and bounded continuation brief for an authorized host."""
    sdir = resolve_conv_store_dir(store_dir)
    scope = get_scope_by_id(scope_id, store_dir=sdir)
    if dest_host not in scope["allowed_destinations"]:
        raise AccessDeniedError(f"Destination host '{dest_host}' is not authorized for scope {scope_id}.")

    branch, commit, dirty = _inspect_git_state(repo_root)
    cp = create_checkpoint(
        conv_id,
        scope_id,
        open_tools=open_tools,
        task_progress=task_progress,
        branch=branch,
        commit=commit,
        dirty_files=dirty,
        budget_policy={"history_cap_tokens": budget_tokens},
        store_dir=sdir,
    )
    selection = select_context(
        conv_id,
        scope_id,
        query=query,
        budget_tokens=budget_tokens,
        mode="continue",
        store_dir=sdir,
    )
    reconcile = bool(open_tools)
    brief = _render_brief(cp=cp, selection=selection, dest_host=dest_host, reconciliation_required=reconcile)
    return {
        "checkpoint_id": cp["checkpoint_id"],
        "conv_id": conv_id,
        "scope_id": scope_id,
        "dest_host": dest_host,
        "revision": cp["payload"]["revision"],
        "reconciliation_required": reconcile,
        "ledger": selection["ledger"],
        "brief": brief,
    }


def acknowledge_continuation(
    checkpoint_id: str,
    scope_id: str,
    *,
    dest_host: str,
    dest_session_id: str,
    expected_revision: int,
    store_dir: Any = None,
) -> dict[str, Any]:
    """Verify checkpoint integrity, destination auth, and revision before recording ack."""
    sdir = resolve_conv_store_dir(store_dir)
    scope = get_scope_by_id(scope_id, store_dir=sdir)
    if dest_host not in scope["allowed_destinations"]:
        raise AccessDeniedError(f"Destination host '{dest_host}' is not authorized for scope {scope_id}.")

    cp = load_checkpoint(checkpoint_id, scope_id, store_dir=sdir)
    ack_token = f"{dest_host}:{dest_session_id}"

    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        try:
            crow = meta.execute("SELECT revision FROM conversations WHERE conv_id = ?", (cp["conv_id"],)).fetchone()
            if crow is None or int(crow["revision"]) != int(expected_revision):
                actual = int(crow["revision"]) if crow is not None else -1
                raise StaleRevisionError(
                    f"Stale revision on continuation ack: expected {expected_revision}, actual {actual}"
                )
            if cp["destination_ack"] == ack_token:
                return {
                    "checkpoint_id": checkpoint_id,
                    "conv_id": cp["conv_id"],
                    "destination_ack": ack_token,
                    "idempotent": True,
                }
            meta.execute(
                "UPDATE checkpoints SET destination_ack = ? WHERE checkpoint_id = ?",
                (ack_token, checkpoint_id),
            )
            _record_receipt(
                meta,
                conv_id=cp["conv_id"],
                scope_id=scope_id,
                mode="ack",
                payload={"checkpoint_id": checkpoint_id, "dest_host": dest_host, "dest_session_id": dest_session_id},
            )
            meta.commit()
            return {
                "checkpoint_id": checkpoint_id,
                "conv_id": cp["conv_id"],
                "destination_ack": ack_token,
                "idempotent": False,
            }
        finally:
            meta.close()


def inspect_receipts(
    scope_id: str,
    *,
    conv_id: str | None = None,
    limit: int = 10,
    store_dir: Any = None,
) -> list[dict[str, Any]]:
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        try:
            if conv_id:
                rows = meta.execute(
                    "SELECT receipt_id, conv_id, mode, payload_json, created_at FROM receipts WHERE scope_id = ? AND conv_id = ? ORDER BY created_at DESC LIMIT ?",
                    (scope_id, conv_id, limit),
                ).fetchall()
            else:
                rows = meta.execute(
                    "SELECT receipt_id, conv_id, mode, payload_json, created_at FROM receipts WHERE scope_id = ? ORDER BY created_at DESC LIMIT ?",
                    (scope_id, limit),
                ).fetchall()
            return [
                {
                    "receipt_id": r["receipt_id"],
                    "conv_id": r["conv_id"],
                    "mode": r["mode"],
                    "payload": json.loads(r["payload_json"]),
                    "created_at": r["created_at"],
                }
                for r in rows
            ]
        finally:
            meta.close()
