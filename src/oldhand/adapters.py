"""Oldhand: host transcript normalizers and scoped cross-host recall."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .conversations import (
    AccessDeniedError,
    ConversationError,
    get_scope_by_id,
    ingest_events_batch,
    list_coverage_gaps,
    record_coverage_gap,
    resolve_conv_store_dir,
)


SUPPORTED_HOSTS = ("antigravity", "codex", "claude")


def _flatten_content(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val
    if isinstance(val, list):
        parts: list[str] = []
        for item in val:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if "text" in item and isinstance(item["text"], str):
                    parts.append(item["text"])
                elif "content" in item:
                    parts.append(_flatten_content(item["content"]))
        return "\n".join(p for p in parts if p)
    if isinstance(val, dict):
        if "text" in val and isinstance(val["text"], str):
            return val["text"]
        if "content" in val:
            return _flatten_content(val["content"])
    return json.dumps(val, ensure_ascii=False)


def parse_antigravity_transcript(path: Path | str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse Antigravity transcript_full.jsonl into normalized events and coverage gaps."""
    events: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    prev_step: int | None = None
    for idx, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines()):
        if not line.strip():
            continue
        row = json.loads(line)
        step_idx = row.get("step_index")
        seq = int(step_idx) if isinstance(step_idx, int) else idx
        if prev_step is not None and seq > prev_step + 1:
            gaps.append({"after_seq": prev_step, "before_seq": seq, "reason": "non_contiguous_step_index"})
        prev_step = seq

        rtype = str(row.get("type") or "")
        if rtype == "USER_INPUT":
            speaker, kind = "user", "message"
        elif rtype == "PLANNER_RESPONSE":
            speaker = "assistant"
            kind = "tool_call" if row.get("tool_calls") else "message"
        else:
            speaker, kind = "tool", "tool_result"

        content = _flatten_content(row.get("content"))
        if not content and row.get("tool_calls"):
            content = json.dumps(row["tool_calls"], ensure_ascii=False)
        usage = None
        if any(k in row for k in ("input_tokens", "cache_read_tokens", "output_tokens")):
            usage = {
                "input_tokens": row.get("input_tokens", 0),
                "cache_read_tokens": row.get("cache_read_tokens", 0),
                "output_tokens": row.get("output_tokens", 0),
            }
        events.append({
            "source_event_key": f"agy_step_{seq}",
            "seq": seq,
            "ts_utc": row.get("created_at") or "",
            "speaker": speaker,
            "kind": kind,
            "content": content,
            "usage": usage,
            "capture_status": "retained",
        })
    return events, gaps


def parse_codex_rollout(path: Path | str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse Codex rollout-*.jsonl into normalized events and coverage gaps."""
    events: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    prev_ord: int | None = None
    for idx, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines()):
        if not line.strip():
            continue
        row = json.loads(line)
        ordinal = row.get("ordinal")
        seq = int(ordinal) if isinstance(ordinal, int) else idx
        if prev_ord is not None and seq > prev_ord + 1:
            gaps.append({"after_seq": prev_ord, "before_seq": seq, "reason": "non_contiguous_ordinal"})
        prev_ord = seq

        rtype = str(row.get("type") or "")
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        ptype = str(payload.get("type") or "")
        if rtype == "response_item" and ptype == "message":
            role = str(payload.get("role") or "assistant")
            speaker = "user" if role == "user" else "assistant"
            content = _flatten_content(payload.get("content"))
            events.append({
                "source_event_key": f"codex_ord_{seq}",
                "seq": seq,
                "ts_utc": row.get("timestamp") or "",
                "speaker": speaker,
                "kind": "message",
                "content": content,
                "capture_status": "retained",
            })
        elif rtype == "response_item" and ptype in ("custom_tool_call", "custom_tool_call_output"):
            speaker = "assistant" if ptype == "custom_tool_call" else "tool"
            kind = "tool_call" if ptype == "custom_tool_call" else "tool_result"
            content = _flatten_content(payload.get("output") or payload.get("arguments") or payload)
            events.append({
                "source_event_key": f"codex_ord_{seq}",
                "seq": seq,
                "ts_utc": row.get("timestamp") or "",
                "speaker": speaker,
                "kind": kind,
                "content": content,
                "capture_status": "retained",
            })
        elif rtype == "event_msg" and ptype == "compaction":
            gaps.append({"after_seq": seq, "before_seq": seq + 1, "reason": "native_compaction"})
    return events, gaps


def parse_codex_stream(path: Path | str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse `codex exec --json` stream output into normalized events."""
    events: list[dict[str, Any]] = []
    seq = 0
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip().startswith("{"):
            continue
        row = json.loads(line)
        rtype = str(row.get("type") or "")
        if rtype == "item.completed" and isinstance(row.get("item"), dict):
            item = row["item"]
            itype = str(item.get("type") or "")
            if itype == "agent_message":
                events.append({
                    "source_event_key": f"codex_stream_{item.get('id') or seq}",
                    "seq": seq,
                    "ts_utc": "",
                    "speaker": "assistant",
                    "kind": "message",
                    "content": str(item.get("text") or ""),
                    "capture_status": "retained",
                })
                seq += 1
            elif itype == "command_execution":
                events.append({
                    "source_event_key": f"codex_stream_{item.get('id') or seq}",
                    "seq": seq,
                    "ts_utc": "",
                    "speaker": "tool",
                    "kind": "tool_result",
                    "content": str(item.get("aggregated_output") or item.get("command") or ""),
                    "capture_status": "retained",
                })
                seq += 1
    return events, []


def parse_claude_transcript(path: Path | str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse Claude Code session JSONL into normalized events and coverage gaps."""
    events: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    seen_uuids: set[str] = set()
    seq = 0
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        rtype = str(row.get("type") or "")
        uid = str(row.get("uuid") or f"claude_{seq}")
        parent = row.get("parentUuid")
        if parent and parent not in seen_uuids and seq > 0:
            gaps.append({"after_seq": seq - 1, "before_seq": seq, "reason": "missing_parent_uuid"})
        if rtype == "system" and row.get("subtype") == "compact_boundary":
            gaps.append({"after_seq": max(0, seq - 1), "before_seq": seq, "reason": "claude_compact_boundary"})
        if rtype in ("user", "assistant"):
            msg = row.get("message") if isinstance(row.get("message"), dict) else {}
            content = _flatten_content(msg.get("content") if msg else row.get("content"))
            usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else None
            events.append({
                "source_event_key": uid,
                "seq": seq,
                "ts_utc": row.get("timestamp") or "",
                "speaker": rtype,
                "kind": "message",
                "parent_event_id": parent,
                "usage": usage,
                "content": content,
                "capture_status": "retained",
            })
            seen_uuids.add(uid)
            seq += 1
    return events, gaps


def normalize_host_file(host: str, file_path: Path | str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if host == "antigravity":
        return parse_antigravity_transcript(file_path)
    if host == "codex":
        p = Path(file_path)
        first = ""
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("{"):
                first = line
                break
        if first and json.loads(first).get("type") == "thread.started":
            return parse_codex_stream(p)
        return parse_codex_rollout(p)
    if host == "claude":
        return parse_claude_transcript(file_path)
    raise ConversationError(f"Unsupported host adapter: {host}", error_code="unsupported_mode")


def ingest_host_file(
    session_id: str,
    *,
    host: str,
    file_path: Path | str,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    events, gaps = normalize_host_file(host, file_path)
    res = ingest_events_batch(session_id, events, new_cursor=str(len(events)), store_dir=store_dir)
    for gap in gaps:
        record_coverage_gap(
            res["conv_id"],
            session_id,
            after_seq=gap["after_seq"],
            before_seq=gap["before_seq"],
            reason=gap["reason"],
            store_dir=store_dir,
        )
    res["gaps_recorded"] = len(gaps)
    return res


def cross_host_recall(
    scope_id: str,
    *,
    dest_host: str,
    query: str,
    limit: int = 5,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Scoped cross-host recall gated on explicit destination authorization."""
    from .conv_search import search_events

    sdir = resolve_conv_store_dir(store_dir)
    scope = get_scope_by_id(scope_id, store_dir=sdir)
    if dest_host not in scope["allowed_destinations"]:
        raise AccessDeniedError(
            f"Destination host '{dest_host}' is not authorized for scope {scope_id}."
        )
    res = search_events(scope_id, query, limit=limit, store_dir=sdir)
    res["dest_host"] = dest_host
    res["coverage_gaps"] = list_coverage_gaps(scope_id, store_dir=sdir)
    return res
