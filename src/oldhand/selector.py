"""Oldhand: bounded context selector, shadow mode, and rollover policy."""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from .conv_search import search_events
from .conversations import (
    AccessDeniedError,
    NotFoundError,
    _init_meta_db,
    _now_iso,
    _read_jsonl_events,
    _store_lock,
    get_active_state,
    list_coverage_gaps,
    resolve_conv_store_dir,
)


BUDGET_PRESETS: dict[int, dict[str, int]] = {
    8000: {"active_state": 2200, "recent_exchanges": 3200, "topic_map": 600, "retrieved_evidence": 2000},
    12000: {"active_state": 3000, "recent_exchanges": 5000, "topic_map": 1000, "retrieved_evidence": 3000},
    16000: {"active_state": 4000, "recent_exchanges": 6800, "topic_map": 1200, "retrieved_evidence": 4000},
}

FROZEN_SELECTOR_CONFIG: dict[str, Any] = {
    "budget_tokens": 12000,
    "allocations": dict(BUDGET_PRESETS[12000]),
    "rollover_cooldown_turns": 5,
    "prune_threshold": 0.50,
    "refresh_threshold": 0.65,
    "rollover_threshold": 0.80,
}


def estimate_tokens(text: str) -> int:
    """Calibrated deterministic token estimate (~4 chars/token)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def evaluate_rollover(
    observed_tokens: int,
    cap_tokens: int,
    last_rollover_turn: int | None,
    current_turn: int,
    *,
    cooldown_turns: int = 5,
) -> dict[str, Any]:
    """Evaluate 50% / 65% / 80% utilization thresholds with cooldown guard."""
    cap = max(1, int(cap_tokens))
    util = round(float(observed_tokens) / float(cap), 4)
    in_cooldown = (
        last_rollover_turn is not None and (current_turn - last_rollover_turn) < cooldown_turns
    )
    if util >= FROZEN_SELECTOR_CONFIG["rollover_threshold"]:
        action = "fresh_selection" if in_cooldown else "checkpoint_rollover"
    elif util >= FROZEN_SELECTOR_CONFIG["refresh_threshold"]:
        action = "fresh_selection"
    elif util >= FROZEN_SELECTOR_CONFIG["prune_threshold"]:
        action = "prune_redundant"
    else:
        action = "none"
    return {
        "utilization": util,
        "action": action,
        "cooldown_active": in_cooldown,
    }


def _record_receipt(
    meta: Any,
    *,
    conv_id: str,
    scope_id: str,
    mode: str,
    payload: dict[str, Any],
) -> str:
    rid = "rcp_" + hashlib.sha256(
        f"{conv_id}\0{mode}\0{time.time_ns()}".encode("utf-8")
    ).hexdigest()[:16]
    meta.execute(
        "INSERT INTO receipts (receipt_id, conv_id, scope_id, mode, payload_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (rid, conv_id, scope_id, mode, json.dumps(payload, sort_keys=True), _now_iso()),
    )
    return rid


def select_context(
    conv_id: str,
    scope_id: str,
    *,
    query: str = "",
    budget_tokens: int = 12000,
    mode: str = "shadow",
    store_dir: Any = None,
) -> dict[str, Any]:
    """Select bounded context components and record a body-free Receipt."""
    t0 = time.perf_counter()
    sdir = resolve_conv_store_dir(store_dir)
    alloc = BUDGET_PRESETS.get(budget_tokens)
    if alloc is None:
        alloc = {
            "active_state": int(budget_tokens * 0.25),
            "recent_exchanges": int(budget_tokens * 0.42),
            "topic_map": int(budget_tokens * 0.08),
            "retrieved_evidence": int(budget_tokens * 0.25),
        }

    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        try:
            crow = meta.execute("SELECT * FROM conversations WHERE conv_id = ?", (conv_id,)).fetchone()
            if crow is None:
                raise NotFoundError(f"Conversation not found: {conv_id}")
            if crow["scope_id"] != scope_id:
                raise AccessDeniedError(f"Conversation {conv_id} does not belong to {scope_id}")
            all_events, _ = _read_jsonl_events(sdir / "events" / f"{conv_id}.jsonl")
        finally:
            meta.close()

    active_state = get_active_state(scope_id, conv_id=conv_id, include_history=False, store_dir=sdir)
    gaps = list_coverage_gaps(scope_id, conv_id=conv_id, store_dir=sdir)

    # 1. Mandatory active state (never silently dropped)
    active_items = active_state["prohibitions"] + active_state["decisions"] + active_state["pending"]
    active_tokens = sum(estimate_tokens(f"[{i['kind']}] {i['original_wording']}") for i in active_items)
    mandatory_overflow = active_tokens > budget_tokens
    remaining_budget = max(0, budget_tokens - active_tokens)

    # 2. Recent exchanges (newest first, preserving order, deduplicated)
    recent_cap = min(remaining_budget, alloc["recent_exchanges"] + max(0, alloc["active_state"] - active_tokens))
    recent_selected: list[dict[str, Any]] = []
    recent_tokens = 0
    omitted_ids: list[str] = []
    for ev in reversed(all_events):
        toks = estimate_tokens(ev.get("content", ""))
        if recent_tokens + toks <= recent_cap:
            recent_selected.append(ev)
            recent_tokens += toks
        else:
            omitted_ids.append(ev["event_id"])
    recent_selected.reverse()
    selected_ids = {ev["event_id"] for ev in recent_selected}
    remaining_budget = max(0, remaining_budget - recent_tokens)

    # 3. Topic map from omitted older events
    topic_cap = min(remaining_budget, alloc["topic_map"])
    topic_entries: list[str] = []
    topic_tokens = 0
    for ev in all_events:
        if ev["event_id"] in selected_ids:
            continue
        snippet = (ev.get("content") or "").replace("\n", " ")[:80]
        line = f"seq={ev['seq']} ({ev['speaker']}): {snippet}"
        toks = estimate_tokens(line)
        if topic_tokens + toks <= topic_cap:
            topic_entries.append(line)
            topic_tokens += toks
        else:
            break
    remaining_budget = max(0, remaining_budget - topic_tokens)

    # 4. Retrieved evidence for query (deduplicated against recent_selected)
    ev_cap = min(remaining_budget, alloc["retrieved_evidence"])
    retrieved: list[dict[str, Any]] = []
    ev_tokens = 0
    if query.strip():
        sres = search_events(scope_id, query, limit=5, conv_id=conv_id, store_dir=sdir)
        for hit in sres.get("results", []):
            if hit["event_id"] in selected_ids:
                continue
            toks = estimate_tokens(hit.get("content", ""))
            if ev_tokens + toks <= ev_cap:
                retrieved.append(hit)
                ev_tokens += toks
                selected_ids.add(hit["event_id"])
            else:
                omitted_ids.append(hit["event_id"])

    total_selected_tokens = active_tokens + recent_tokens + topic_tokens + ev_tokens
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)

    ledger = {
        "budget_tokens": budget_tokens,
        "total_selected_tokens": total_selected_tokens,
        "remaining_tokens": max(0, budget_tokens - total_selected_tokens),
        "mandatory_overflow": mandatory_overflow,
        "components": {
            "active_state": active_tokens,
            "recent_exchanges": recent_tokens,
            "topic_map": topic_tokens,
            "retrieved_evidence": ev_tokens,
        },
        "selected_event_ids": [ev["event_id"] for ev in recent_selected] + [r["event_id"] for r in retrieved],
        "omitted_count": len(omitted_ids),
        "coverage_gap_count": len(gaps),
        "latency_ms": latency_ms,
    }

    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        try:
            receipt_id = _record_receipt(meta, conv_id=conv_id, scope_id=scope_id, mode=mode, payload=ledger)
            meta.commit()
        finally:
            meta.close()

    return {
        "receipt_id": receipt_id,
        "mode": mode,
        "conv_id": conv_id,
        "scope_id": scope_id,
        "ledger": ledger,
        "active_items": active_items,
        "recent_exchanges": recent_selected,
        "topic_map": topic_entries,
        "retrieved_evidence": retrieved,
        "coverage_gaps": gaps,
    }
