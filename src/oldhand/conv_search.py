"""Oldhand: timeline, exact quote, identifier, speaker, ordinal, and relative-time recall."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
import sqlite3
from typing import Any

from .conversations import (
    _init_index_db,
    _init_meta_db,
    _store_lock,
    get_event,
    list_coverage_gaps,
    resolve_conv_store_dir,
)


_DIRECT_EVT_RE = re.compile(r"\bevt_[0-9a-f]{16}\b")
_QUOTED_RE = re.compile(r'"([^"]+)"')
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.\-/]{2,}")


def _parse_tz_offset(tz_offset: str | None) -> timezone:
    if not tz_offset:
        return timezone.utc
    m = re.fullmatch(r"([+-])(\d{2}):?(\d{2})", tz_offset.strip())
    if not m:
        return timezone.utc
    sign = 1 if m.group(1) == "+" else -1
    hours, mins = int(m.group(2)), int(m.group(3))
    return timezone(sign * timedelta(hours=hours, minutes=mins))


def relative_day_bounds(
    label: str,
    *,
    tz_offset: str | None = None,
    now_utc: datetime | None = None,
) -> tuple[str, str]:
    """Resolve 'today' or 'yesterday' in the caller's timezone into UTC ISO bounds."""
    tz = _parse_tz_offset(tz_offset)
    ref = (now_utc or datetime.now(timezone.utc)).astimezone(tz)
    day_start = ref.replace(hour=0, minute=0, second=0, microsecond=0)
    if label.strip().lower() == "yesterday":
        day_start = day_start - timedelta(days=1)
    day_end = day_start + timedelta(days=1)
    return day_start.astimezone(timezone.utc).isoformat(), day_end.astimezone(timezone.utc).isoformat()


def _fts_query_from_text(query: str) -> str:
    tokens = _TOKEN_RE.findall(query)
    if not tokens:
        return ""
    return " OR ".join(f'"{t.replace(chr(34), "")}"' for t in tokens[:12])


def search_events(
    scope_id: str,
    query: str,
    *,
    speaker: str | None = None,
    after: str | None = None,
    before: str | None = None,
    tz_offset: str | None = None,
    relative_day: str | None = None,
    ordinal: int | None = None,
    limit: int = 5,
    conv_id: str | None = None,
    store_dir: Any = None,
) -> dict[str, Any]:
    """Search retained events within a single scope with exact quote, timeline, and ambiguity support."""
    sdir = resolve_conv_store_dir(store_dir)
    if relative_day and not (after or before):
        after, before = relative_day_bounds(relative_day, tz_offset=tz_offset)

    direct_match = _DIRECT_EVT_RE.search(query or "")
    if direct_match:
        evt_id = direct_match.group(0)
        try:
            ev = get_event(scope_id, evt_id, store_dir=sdir)
            return {
                "status": "ok",
                "scope_id": scope_id,
                "query": query,
                "results": [
                    {
                        "event_id": ev["event_id"],
                        "conv_id": ev["conv_id"],
                        "seq": ev["seq"],
                        "ts_utc": ev["ts_utc"],
                        "speaker": ev["speaker"],
                        "kind": ev["kind"],
                        "score": 1000.0,
                        "content": ev["content"],
                        "capture_status": ev.get("capture_status", "retained"),
                    }
                ],
                "coverage_gaps": list_coverage_gaps(scope_id, conv_id=conv_id, store_dir=sdir),
            }
        except Exception:
            return {
                "status": "empty",
                "scope_id": scope_id,
                "query": query,
                "results": [],
                "coverage_gaps": list_coverage_gaps(scope_id, conv_id=conv_id, store_dir=sdir),
            }

    quoted_phrases = _QUOTED_RE.findall(query or "")
    fts_expr = _fts_query_from_text(query or "")

    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        idx = _init_index_db(sdir)
        try:
            clauses = ["scope_id = ?"]
            params: list[Any] = [scope_id]
            if conv_id:
                clauses.append("conv_id = ?")
                params.append(conv_id)
            if speaker:
                clauses.append("speaker = ?")
                params.append(speaker)
            if after:
                clauses.append("ts_utc >= ?")
                params.append(after)
            if before:
                clauses.append("ts_utc < ?")
                params.append(before)

            rows: list[sqlite3.Row] = []
            if fts_expr:
                sql = (
                    "SELECT event_id, conv_id, seq, ts_utc, speaker, kind, content, bm25(events_fts) AS rank "
                    "FROM events_fts WHERE " + " AND ".join(clauses) + " AND events_fts MATCH ? "
                    "ORDER BY rank ASC, seq ASC LIMIT ?"
                )
                rows = idx.execute(sql, [*params, fts_expr, max(limit * 6, 30)]).fetchall()
            else:
                sql = (
                    "SELECT event_id, conv_id, seq, ts_utc, speaker, kind, content, 0.0 AS rank "
                    "FROM events_fts WHERE " + " AND ".join(clauses) + " ORDER BY ts_utc ASC, seq ASC LIMIT ?"
                )
                rows = idx.execute(sql, [*params, max(limit * 6, 30)]).fetchall()

            gaps = [
                dict(r)
                for r in meta.execute(
                    "SELECT * FROM coverage_gaps WHERE scope_id = ?" + (" AND conv_id = ?" if conv_id else ""),
                    (scope_id, conv_id) if conv_id else (scope_id,),
                ).fetchall()
            ]
        finally:
            idx.close()
            meta.close()

    candidates: list[dict[str, Any]] = []
    q_tokens = [t.lower() for t in _TOKEN_RE.findall(query or "")]
    for r in rows:
        content = str(r["content"] or "")
        if quoted_phrases and not all(p in content for p in quoted_phrases):
            continue
        score = -float(r["rank"]) if r["rank"] is not None else 0.0
        lower_c = content.lower()
        for tok in q_tokens:
            if tok in lower_c:
                score += 2.0
            if ("-" in tok or "_" in tok or "." in tok) and tok in lower_c:
                score += 5.0
        if quoted_phrases:
            score += 20.0
        candidates.append({
            "event_id": r["event_id"],
            "conv_id": r["conv_id"],
            "seq": int(r["seq"]),
            "ts_utc": r["ts_utc"],
            "speaker": r["speaker"],
            "kind": r["kind"],
            "score": round(score, 4),
            "content": content,
        })

    if not candidates:
        status = "missing_gap" if gaps else "empty"
        return {
            "status": status,
            "scope_id": scope_id,
            "query": query,
            "results": [],
            "coverage_gaps": gaps,
        }

    if ordinal is not None:
        chronological = sorted(candidates, key=lambda x: (x["ts_utc"], x["seq"]))
        idx_pos = ordinal - 1
        if 0 <= idx_pos < len(chronological):
            return {
                "status": "ok",
                "scope_id": scope_id,
                "query": query,
                "results": [chronological[idx_pos]],
                "coverage_gaps": gaps,
            }
        return {
            "status": "empty",
            "scope_id": scope_id,
            "query": query,
            "results": [],
            "coverage_gaps": gaps,
        }

    ranked = sorted(candidates, key=lambda x: (-x["score"], x["seq"]))
    status = "ok"
    if (
        len(ranked) >= 2
        and not quoted_phrases
        and abs(ranked[0]["score"] - ranked[1]["score"]) <= 0.15
        and ranked[0]["content"] != ranked[1]["content"]
    ):
        status = "ambiguous"

    return {
        "status": status,
        "scope_id": scope_id,
        "query": query,
        "results": ranked[:limit],
        "coverage_gaps": gaps,
    }
