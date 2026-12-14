"""Oldhand: AutoDream offline consolidation and proposal engine."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import contextlib
import hashlib
import io
import json
from pathlib import Path
import re
import sys
from typing import Any

from .analysis import _collect_conflict_findings
from .constants import RETIRED_STATUSES
from .feedback import _existing_eval_queries, collect_eval_proposals
from .indexing import ensure_db
from .records import _parse_iso_dt, is_expired
from .workspace import _atomic_write, archive_lock


DREAM_STATE_SCHEMA = 1


def dream_dir(root: Path) -> Path:
    return root / ".oldhand" / "dream"


def dream_state_path(root: Path) -> Path:
    return dream_dir(root) / "state.json"


def dream_proposals_dir(root: Path) -> Path:
    return dream_dir(root) / "proposals"


def dream_dossier_json_path(root: Path) -> Path:
    return dream_dir(root) / "latest-dossier.json"


def dream_dossier_md_path(root: Path) -> Path:
    return dream_dir(root) / "latest-dossier.md"


def sessions_log_path(root: Path) -> Path:
    return root / ".oldhand" / "sessions.jsonl"


def retrieval_log_path(root: Path) -> Path:
    return root / ".oldhand" / "retrieval.jsonl"


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def _parse_event_dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    dt = _parse_iso_dt(raw)
    if dt is not None:
        return dt.astimezone(timezone.utc)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        try:
            return datetime.fromisoformat(raw + "T00:00:00+00:00")
        except ValueError:
            return None
    return None


def _atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    _atomic_write(path, rendered.encode("utf-8"))


def _proposal_id(kind: str, unique_key: str) -> str:
    kind_slug = re.sub(r"[^a-z0-9]+", "-", kind.lower()).strip("-") or "item"
    key_slug = re.sub(r"[^a-z0-9]+", "-", unique_key.lower()).strip("-")[:40].rstrip("-") or "item"
    digest = hashlib.sha1(f"{kind}:{unique_key}".encode("utf-8")).hexdigest()[:8]
    pid = f"dream-{kind_slug}-{key_slug}-{digest}"
    return pid[:80].rstrip("-")


def _load_state(root: Path, *, cooldown_hours: float = 12.0,
                min_sessions: int = 3, max_pending: int = 5) -> dict[str, Any]:
    path = dream_state_path(root)
    base: dict[str, Any] = {
        "schema": DREAM_STATE_SCHEMA,
        "last_dream_at": None,
        "last_session_events": 0,
        "last_retrieval_events": 0,
        "session_watermark_events": 0,
        "retrieval_watermark_events": 0,
        "runs": 0,
        "cooldown_hours": cooldown_hours,
        "min_sessions": min_sessions,
        "max_pending_proposals": max_pending,
    }
    if not path.is_file():
        return base
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return base
    if not isinstance(loaded, dict):
        return base
    base.update(loaded)
    base["schema"] = DREAM_STATE_SCHEMA
    return base


def _load_proposals(root: Path) -> dict[str, dict[str, Any]]:
    pdir = dream_proposals_dir(root)
    if not pdir.is_dir():
        return {}
    out: dict[str, dict[str, Any]] = {}
    for path in sorted(pdir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError):
            continue
        if isinstance(data, dict) and isinstance(data.get("id"), str):
            out[data["id"]] = data
    return out


def _read_jsonl_rows(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    rows: list[dict[str, Any]] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            item = json.loads(stripped)
        except ValueError:
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows


def _recent_rows_by_count_or_time(
    rows: list[dict[str, Any]],
    last_count: Any,
    has_prior_dream: bool,
    since_dt: datetime | None,
) -> list[dict[str, Any]]:
    if not has_prior_dream:
        return rows
    if isinstance(last_count, int) and not isinstance(last_count, bool) and 0 <= last_count <= len(rows):
        return rows[last_count:]
    if since_dt is None:
        return rows
    out: list[dict[str, Any]] = []
    for row in rows:
        dt = _parse_event_dt(row.get("at"))
        if dt is not None and dt > since_dt:
            out.append(row)
    return out


def evaluate_dream_gate(
    root: Path,
    *,
    cooldown_hours: float = 12.0,
    min_sessions: int = 3,
    max_pending: int = 5,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Evaluate whether AutoDream has actionable new signal without mutating state."""
    state = _load_state(
        root,
        cooldown_hours=cooldown_hours,
        min_sessions=min_sessions,
        max_pending=max_pending,
    )
    proposals = _load_proposals(root)
    pending = sum(1 for item in proposals.values() if item.get("status") == "pending")
    backlog_capped = pending >= max_pending

    last_dream_at = state.get("last_dream_at")
    has_prior_dream = last_dream_at is not None
    since_dt = _parse_event_dt(last_dream_at)
    current = (now if now is not None else datetime.now(timezone.utc)).astimezone(timezone.utc)
    hours_since_last: float | None = None
    if since_dt is not None:
        hours_since_last = max(0.0, (current - since_dt).total_seconds() / 3600.0)

    session_rows = _read_jsonl_rows(sessions_log_path(root))
    recent_sessions = _recent_rows_by_count_or_time(
        session_rows, state.get("last_session_events"), has_prior_dream, since_dt,
    )
    new_sessions = 0
    new_friction = 0
    for row in recent_sessions:
        ev = row.get("event")
        if ev == "session_start":
            new_sessions += 1
        elif ev == "tool_friction":
            new_friction += 1

    retrieval_rows = _read_jsonl_rows(retrieval_log_path(root))
    recent_retrieval = _recent_rows_by_count_or_time(
        retrieval_rows, state.get("last_retrieval_events"), has_prior_dream, since_dt,
    )
    new_searches = sum(1 for row in recent_retrieval if row.get("action") == "search")

    has_signal = (
        new_sessions > 0
        or new_friction > 0
        or new_searches > 0
        or last_dream_at is None
    )

    if backlog_capped:
        due = False
        reason = "backlog_cap"
    elif not has_signal:
        due = False
        reason = "no_signal"
    elif since_dt is not None and hours_since_last is not None and (
        hours_since_last < cooldown_hours and new_sessions < min_sessions
    ):
        due = False
        reason = "cooldown"
    else:
        due = True
        if since_dt is None:
            reason = "initial_run"
        elif new_sessions >= min_sessions:
            reason = "min_sessions"
        else:
            reason = "cooldown_elapsed"

    return {
        "due": due,
        "reason": reason,
        "pending_proposals": pending,
        "backlog_capped": backlog_capped,
        "new_sessions": new_sessions,
        "new_friction": new_friction,
        "new_searches": new_searches,
        "last_dream_at": last_dream_at,
        "hours_since_last": round(hours_since_last, 2) if hours_since_last is not None else None,
    }


def _levenshtein_is_one(a: str, b: str) -> bool:
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(1 for ca, cb in zip(a, b) if ca != cb) == 1
    shorter, longer = (a, b) if len(a) < len(b) else (b, a)
    i = j = diffs = 0
    while i < len(shorter) and j < len(longer):
        if shorter[i] == longer[j]:
            i += 1
            j += 1
        else:
            diffs += 1
            if diffs > 1:
                return False
            j += 1
    return True


def _normalize_topic_shape(topic: str) -> str:
    return re.sub(r"[-_\s]+", "", topic.casefold())


def _topic_match_kind(source: str, target: str) -> str | None:
    s_low = source.casefold().strip()
    t_low = target.casefold().strip()
    if s_low == t_low:
        return None
    if _normalize_topic_shape(s_low) == _normalize_topic_shape(t_low):
        return "punctuation_variant"
    s_norm = re.sub(r"[-_\s]+", "-", s_low)
    t_norm = re.sub(r"[-_\s]+", "-", t_low)
    if min(len(s_norm), len(t_norm)) >= 3 and (
        s_norm + "s" == t_norm
        or t_norm + "s" == s_norm
        or s_norm + "es" == t_norm
        or t_norm + "es" == s_norm
    ):
        return "plural_variant"
    if len(s_norm) >= 5 and len(t_norm) >= 5 and _levenshtein_is_one(s_norm, t_norm):
        return "edit_distance_1"
    return None


def _find_topic_merge_candidates(con) -> list[dict[str, Any]]:
    rows = con.execute(
        """SELECT t.display_name, et.entry_id, e.status, e.expires_at
           FROM entry_topics et
           JOIN topics t ON t.id = et.topic_id
           JOIN entries e ON e.id = et.entry_id
           WHERE e.status NOT IN ('superseded','deprecated')"""
    ).fetchall()
    by_topic: dict[str, set[str]] = {}
    for row in rows:
        if is_expired(row["expires_at"]):
            continue
        topic = str(row["display_name"]).strip()
        if not topic:
            continue
        by_topic.setdefault(topic, set()).add(str(row["entry_id"]))

    singletons = sorted((t, sorted(ids)) for t, ids in by_topic.items() if len(ids) == 1)
    established = sorted(
        ((t, len(ids)) for t, ids in by_topic.items() if len(ids) >= 2),
        key=lambda item: (-item[1], item[0].casefold(), item[0]),
    )
    candidates: list[dict[str, Any]] = []
    for source_topic, record_ids in singletons:
        best: tuple[int, str, str] | None = None
        for target_topic, target_count in established:
            mtype = _topic_match_kind(source_topic, target_topic)
            if mtype is None:
                continue
            rank = (-target_count, target_topic.casefold(), target_topic)
            if best is None or rank < (-best[0], best[1].casefold(), best[1]):
                best = (target_count, target_topic, mtype)
        if best is not None:
            candidates.append({
                "source_topic": source_topic,
                "target_topic": best[1],
                "record_ids": record_ids,
                "target_count": best[0],
                "match_type": best[2],
            })
    return candidates


def _find_session_signals(
    root: Path,
    con,
    session_watermark: int = 0,
    retrieval_watermark: int = 0,
) -> list[dict[str, Any]]:
    friction_counts: dict[str, int] = {}
    touch_counts: dict[str, int] = {}

    session_rows = _read_jsonl_rows(sessions_log_path(root))
    recent_sessions = (
        session_rows[session_watermark:]
        if 0 <= session_watermark <= len(session_rows)
        else session_rows
    )
    for row in recent_sessions:
        ev = row.get("event")
        if ev == "tool_friction":
            tool = str(row.get("tool") or "unknown").strip() or "unknown"
            friction_counts[tool] = friction_counts.get(tool, 0) + 1
        elif ev == "file_touch":
            rel = str(row.get("path") or "").strip().replace("\\", "/")
            if rel:
                touch_counts[rel] = touch_counts.get(rel, 0) + 1

    anchored_paths: set[str] = set()
    anchor_rows = con.execute(
        """SELECT ea.anchor_path, e.status, e.expires_at
           FROM entry_anchors ea
           JOIN entries e ON e.id = ea.entry_id
           WHERE e.status NOT IN ('superseded','deprecated')"""
    ).fetchall()
    for arow in anchor_rows:
        if not is_expired(arow["expires_at"]):
            anchored_paths.add(str(arow["anchor_path"]).strip().replace("\\", "/").lower())

    signals: list[dict[str, Any]] = []
    for tool in sorted(friction_counts):
        count = friction_counts[tool]
        if count >= 3:
            signals.append({
                "signal_type": "tool_friction",
                "unique_key": f"tool:{tool}",
                "title": f"Investigate repeated `{tool}` tool friction ({count} errors)",
                "detail": f"Tool `{tool}` failed {count} times since the last dream window.",
                "count": count,
                "tool": tool,
                "suggested_command": (
                    f'oldhand new --title "Fix recurring {tool} friction" '
                    '--type lesson --importance normal'
                ),
            })

    for rel in sorted(touch_counts):
        count = touch_counts[rel]
        if count < 3:
            continue
        rel_low = rel.lower()
        is_anchored = any(
            ap == rel_low or ap.endswith("/" + rel_low) or rel_low.endswith("/" + ap)
            for ap in anchored_paths
        )
        if not is_anchored:
            signals.append({
                "signal_type": "unanchored_hotspot",
                "unique_key": f"file:{rel}",
                "title": f"Consider documenting hotspot `{rel}` ({count} edits, unanchored)",
                "detail": f"File `{rel}` was touched {count} times with no active Oldhand anchor.",
                "count": count,
                "path": rel,
                "suggested_command": (
                    f'oldhand new --title "Constraints for {rel}" --type constraint '
                    f'--importance normal --anchors "{rel}"'
                ),
            })

    zero_results = 0
    retrieval_rows = _read_jsonl_rows(retrieval_log_path(root))
    recent_retrieval = (
        retrieval_rows[retrieval_watermark:]
        if 0 <= retrieval_watermark <= len(retrieval_rows)
        else retrieval_rows
    )
    for row in recent_retrieval:
        if row.get("action") != "search":
            continue
        returned = row.get("returned")
        if isinstance(returned, list) and len(returned) == 0:
            zero_results += 1

    if zero_results >= 3:
        signals.append({
            "signal_type": "zero_result_cluster",
            "unique_key": "zero_results:summary",
            "title": f"Review {zero_results} zero-result searches since last dream",
            "detail": (
                f"{zero_results} searches returned no matches since the last dream window; "
                "check `oldhand usage` or run `oldhand feedback-propose`."
            ),
            "count": zero_results,
            "suggested_command": "oldhand feedback-propose",
        })
    return signals


def _render_dossier_markdown(dossier: dict[str, Any]) -> str:
    summary = dossier["summary"]
    gate = dossier["gate"]
    lines = [
        "# Oldhand AutoDream Dossier",
        "",
        f"- Generated at: `{dossier['generated_at']}`",
        f"- Gate reason: `{gate['reason']}` (new sessions: {gate['new_sessions']}, "
        f"friction: {gate['new_friction']}, searches: {gate['new_searches']})",
        f"- Active records checked: {summary['checked_records']}",
        f"- Auto-applied now: {len(dossier['auto_applied'])}",
        f"- Pending proposals: {summary['pending_total']} "
        f"(newly staged: {summary['newly_staged']}, deferred: {summary['deferred_count']})",
        "",
    ]
    if dossier["auto_applied"]:
        lines.append("## Auto-applied")
        lines.append("")
        for item in dossier["auto_applied"]:
            lines.append(f"- `{item['id']}` [{item['kind']}]: {item['title']}")
        lines.append("")

    pending_items = dossier["pending_proposals"]
    lines.append("## Pending Proposals")
    lines.append("")
    if not pending_items:
        lines.append("- None.")
    else:
        for item in pending_items:
            lines.append(f"- `{item['id']}` [{item['kind']}]: {item['title']}")
            lines.append(f"  - Reason: {item['reason']}")
            lines.append(f"  - Next: `{item['suggested_command']}`")
    lines.append("")
    return "\n".join(lines)


def _apply_one_proposal(root: Path, prop: dict[str, Any], *, mark_done: bool = False) -> tuple[int, str]:
    """Execute a deterministic proposal or record completion of a semantic one."""
    from . import harness

    kind = str(prop.get("kind") or "")
    meta = prop.get("meta") if isinstance(prop.get("meta"), dict) else {}

    if kind in ("retire_expired", "retire_stale_temporary"):
        rid = str(meta.get("record_id") or "")
        with contextlib.redirect_stdout(io.StringIO()):
            rc = harness.set_record_status(root, rid, "historical")
        return rc, f"Retired {rid} as historical" if rc == 0 else f"Failed to retire {rid}"

    if kind == "topic_merge":
        source = str(meta.get("source_topic") or "")
        target = str(meta.get("target_topic") or "")
        rids = [str(x) for x in (meta.get("record_ids") or []) if str(x)]
        if not source or not target or not rids:
            return 1, "Proposal is missing topic merge metadata."
        for rid in rids:
            with contextlib.redirect_stdout(io.StringIO()):
                if harness.curate_topic(root, rid, add=target) != 0:
                    return 1, f"Failed to add target topic {target} to {rid}"
                if harness.curate_topic(root, rid, remove=source) != 0:
                    return 1, f"Failed to remove source topic {source} from {rid}"
        return 0, f"Merged topic {source} -> {target} on {', '.join(rids)}"

    if kind == "eval_case":
        draft = meta.get("draft_row")
        query_raw = str(meta.get("query") or "").strip()
        if not query_raw or not isinstance(draft, dict):
            return 1, "Proposal is missing eval draft metadata."
        with archive_lock(root, "eval"):
            existing = _existing_eval_queries(root, "regression")
            if query_raw.lower() in existing:
                return 0, f"Eval query already present in eval/queries.jsonl: {query_raw}"
            eval_file = root / "eval" / "queries.jsonl"
            eval_file.parent.mkdir(parents=True, exist_ok=True)
            before = eval_file.read_text(encoding="utf-8") if eval_file.is_file() else ""
            sep = "" if (not before or before.endswith("\n")) else "\n"
            row_line = json.dumps(draft, ensure_ascii=False) + "\n"
            _atomic_write(eval_file, (before + sep + row_line).encode("utf-8"))
        return 0, f"Appended draft eval case to eval/queries.jsonl: {query_raw}"

    if not mark_done:
        return 2, (
            f"Proposal `{prop['id']}` ({kind}) requires semantic review/editing first. "
            f"Run `{prop.get('suggested_command')}`, then mark complete with "
            f"`oldhand dream-apply {prop['id']} --mark-done`."
        )
    return 0, f"Marked semantic proposal {prop['id']} as applied"


def run_dream(
    root: Path,
    *,
    if_due: bool = False,
    force: bool = False,
    auto_apply: bool = False,
    stale_days: int = 30,
    max_proposals: int = 5,
    cooldown_hours: float = 12.0,
    min_sessions: int = 3,
    json_output: bool = False,
) -> int:
    """Run an AutoDream consolidation sweep and stage bounded reviewable proposals."""
    now_dt = datetime.now().astimezone()
    now_iso = now_dt.isoformat()

    with archive_lock(root, "dream"):
        gate = evaluate_dream_gate(
            root,
            cooldown_hours=cooldown_hours,
            min_sessions=min_sessions,
            max_pending=max_proposals,
            now=now_dt,
        )
        if if_due and not force and not gate["due"]:
            payload = {
                "skipped": True,
                "reason": gate["reason"],
                "gate": gate,
            }
            if json_output:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print(
                    f"AutoDream skipped ({gate['reason']}); "
                    f"pending proposals: {gate['pending_proposals']}."
                )
            return 0

        con = ensure_db(root)
        try:
            active_rows = con.execute(
                """SELECT e.id, e.title, e.summary, e.durability, e.status,
                          e.created_at, e.updated_at, e.expires_at, e.path,
                          c.name AS coll
                   FROM entries e JOIN collections c ON c.id = e.collection_id
                   WHERE e.status NOT IN ('superseded','deprecated')
                   ORDER BY e.id"""
            ).fetchall()
            topic_merges = _find_topic_merge_candidates(con)
            proc_ids = {
                str(r["entry_id"])
                for r in con.execute(
                    """SELECT et.entry_id FROM entry_topics et
                       JOIN topics t ON t.id = et.topic_id
                       WHERE t.topic_key = 'procedure'"""
                ).fetchall()
            }
            state = _load_state(
                root,
                cooldown_hours=cooldown_hours,
                min_sessions=min_sessions,
                max_pending=max_proposals,
            )
            session_rows_now = _read_jsonl_rows(sessions_log_path(root))
            retrieval_rows_now = _read_jsonl_rows(retrieval_log_path(root))
            prev_sess_wm = int(state.get("session_watermark_events", 0))
            prev_retr_wm = int(state.get("retrieval_watermark_events", 0))
            if prev_sess_wm > len(session_rows_now):
                prev_sess_wm = 0
            if prev_retr_wm > len(retrieval_rows_now):
                prev_retr_wm = 0
            session_signals = _find_session_signals(
                root, con, prev_sess_wm, prev_retr_wm,
            )
        finally:
            con.close()

        findings = _collect_conflict_findings(root)
        eval_drafts = collect_eval_proposals(root, split="regression")
        existing = _load_proposals(root)
        pending_count = sum(1 for p in existing.values() if p.get("status") == "pending")

        candidates: list[dict[str, Any]] = []

        def add_candidate(
            kind: str,
            unique_key: str,
            title: str,
            reason: str,
            suggested_command: str,
            *,
            auto_applicable: bool = False,
            meta: dict[str, Any] | None = None,
        ) -> None:
            pid = _proposal_id(kind, unique_key)
            if pid in existing:
                return
            candidates.append({
                "id": pid,
                "kind": kind,
                "status": "pending",
                "auto_applicable": auto_applicable,
                "created_at": now_iso,
                "updated_at": now_iso,
                "title": title,
                "reason": reason,
                "suggested_command": suggested_command,
                "meta": meta or {},
            })

        # 1. Expired current records (deterministic auto-applicable)
        for row in findings["expired_current"]:
            rid = str(row["id"])
            add_candidate(
                "retire_expired",
                rid,
                f"Retire expired record {rid}",
                f"`expires_at` ({row['expires_at']}) has passed while status is `{row['status']}`.",
                f"oldhand status {rid} historical",
                auto_applicable=True,
                meta={"record_id": rid, "expires_at": str(row["expires_at"])},
            )

        # 2. Topic sprawl singleton -> established canonical topic (deterministic auto-applicable)
        for cand in topic_merges:
            src = cand["source_topic"]
            dst = cand["target_topic"]
            rids = cand["record_ids"]
            rid = rids[0]
            add_candidate(
                "topic_merge",
                f"{src}->{dst}:{','.join(rids)}",
                f"Merge singleton topic `{src}` into `{dst}` ({cand['target_count']} records)",
                f"Matched `{src}` -> `{dst}` via {cand['match_type']}.",
                f"oldhand topic {rid} --add {json.dumps(dst)} && oldhand topic {rid} --remove {json.dumps(src)}",
                auto_applicable=True,
                meta={
                    "source_topic": src,
                    "target_topic": dst,
                    "record_ids": rids,
                    "match_type": cand["match_type"],
                },
            )

        # 3. Stale temporary records (deterministic via explicit apply, reviewable by default)
        stale_cutoff = now_dt.astimezone(timezone.utc) - timedelta(days=stale_days)
        for row in active_rows:
            if str(row["durability"]) != "temporary" or is_expired(row["expires_at"], now=now_dt):
                continue
            ref_dt = _parse_event_dt(row["updated_at"]) or _parse_event_dt(row["created_at"])
            if ref_dt is not None and ref_dt < stale_cutoff:
                rid = str(row["id"])
                add_candidate(
                    "retire_stale_temporary",
                    rid,
                    f"Review stale temporary record {rid}",
                    f"Marked `temporary` and untouched since {row['updated_at']}.",
                    f"oldhand status {rid} historical",
                    auto_applicable=False,
                    meta={"record_id": rid, "updated_at": str(row["updated_at"])},
                )

        # 3b. Stale procedure records (reviewable drift check, never auto-mutated)
        for row in active_rows:
            rid = str(row["id"])
            if is_expired(row["expires_at"], now=now_dt):
                continue
            if rid not in proc_ids and not str(row["title"]).lower().startswith("procedure:"):
                continue
            ref_dt = _parse_event_dt(row["updated_at"]) or _parse_event_dt(row["created_at"])
            if ref_dt is not None and ref_dt < stale_cutoff:
                add_candidate(
                    "stale_procedure",
                    rid,
                    f"Review stale procedure {rid}",
                    f"Procedure untouched since {row['updated_at']}; verify UI/API steps still hold.",
                    f"oldhand status {rid} historical",
                    auto_applicable=False,
                    meta={"record_id": rid, "updated_at": str(row["updated_at"])},
                )

        # 4. Drifted or missing code anchors
        for row, drift in findings["drifted_anchors"]:
            rid = str(row["id"])
            detail = ", ".join(f"{d['path']} ({d['state']})" for d in drift[:3])
            add_candidate(
                "anchor_drift",
                rid,
                f"Verify drifted anchor(s) on {rid}",
                f"Anchored code changed or disappeared: {detail}.",
                f"oldhand show {rid}",
                meta={"record_id": rid, "drift": drift},
            )

        # 5. Conflict review (stale summary, declared stale, polarity hints)
        for row in findings["stale_summary"]:
            rid = str(row["id"])
            add_candidate(
                "conflict_review",
                f"stale-summary:{rid}",
                f"Update summary hiding correction on {rid}",
                "Body contains a correction header not yet reflected in `## Summary`.",
                f"oldhand show {rid}",
                meta={"record_id": rid, "subtype": "stale_summary"},
            )
        for row in findings["declared_stale"]:
            rid = str(row["id"])
            add_candidate(
                "conflict_review",
                f"declared-stale:{rid}",
                f"Confirm retirement of declared-stale record {rid}",
                "Summary announces superseded/outdated while status remains active.",
                f"oldhand status {rid} deprecated",
                meta={"record_id": rid, "subtype": "declared_stale"},
            )
        for score, a, b, pol_a, pol_b in findings["polarity_hints"]:
            pair = tuple(sorted((str(a["id"]), str(b["id"]))))
            add_candidate(
                "conflict_review",
                f"polarity:{pair[0]}:{pair[1]}",
                f"Resolve possible contradiction: {pair[0]} vs {pair[1]}",
                f"Opposite polarity cues ({pol_a} vs {pol_b}, {score:.0%} overlap).",
                f"oldhand relate {pair[0]} contradicts {pair[1]}",
                meta={"pair": list(pair), "score": round(score, 3), "subtype": "polarity"},
            )

        # 6. Near-duplicate compact candidates
        for score, a, b in findings["near_duplicates"]:
            a_id = str(a["id"])
            b_id = str(b["id"])
            if str(a["status"]) in RETIRED_STATUSES or str(b["status"]) in RETIRED_STATUSES:
                continue
            pair = tuple(sorted((a_id, b_id)))
            add_candidate(
                "compact_candidate",
                f"{pair[0]}:{pair[1]}",
                f"Consider compacting duplicate pair {pair[0]} and {pair[1]}",
                f"Title and summary share {score:.0%} token overlap with no explicit relation.",
                f"oldhand compact --into {pair[0]} {pair[1]} --dry-run",
                meta={"pair": list(pair), "score": round(score, 3)},
            )

        # 7. Unindexed missed-search eval drafts
        for item in eval_drafts["proposals"]:
            if item["already_in_eval"] or item["already_in_holdout"]:
                continue
            eid = str(item["event_id"])
            add_candidate(
                "eval_case",
                f"eval:{eid}",
                f"Add missed-search eval case from {eid}",
                f"Feedback marked search `{item['query']}` as `missed` (judge={item['judge']}).",
                "oldhand feedback-propose",
                auto_applicable=False,
                meta={
                    "event_id": eid,
                    "query": item["query"],
                    "judge": item["judge"],
                    "human_confirmed": item["human_confirmed"],
                    "returned_ids": item["returned_ids"],
                    "draft_row": item["draft_row"],
                },
            )

        # 8. Active-session signals
        for sig in session_signals:
            add_candidate(
                "distill_session",
                sig["unique_key"],
                sig["title"],
                sig["detail"],
                sig["suggested_command"],
                meta=sig,
            )

        # 9. Weak summaries (< 60 chars)
        for row in active_rows:
            if is_expired(row["expires_at"], now=now_dt):
                continue
            summary = " ".join(str(row["summary"]).split())
            if len(summary) < 60:
                rid = str(row["id"])
                add_candidate(
                    "weak_summary",
                    rid,
                    f"Expand thin summary ({len(summary)} chars) on {rid}",
                    "Summary carries 4x FTS weight; short summaries hurt retrieval.",
                    f"oldhand show {rid}",
                    meta={"record_id": rid, "summary_chars": len(summary)},
                )

        auto_applied: list[dict[str, Any]] = []
        staged: list[dict[str, Any]] = []
        deferred_count = 0
        distill_deferred = False
        pdir = dream_proposals_dir(root)

        for prop in candidates:
            if auto_apply and prop["auto_applicable"]:
                rc, msg = _apply_one_proposal(root, prop)
                if rc == 0:
                    prop["status"] = "applied"
                    prop["updated_at"] = _now_iso()
                    prop["resolution_note"] = msg
                    _atomic_json(pdir / f"{prop['id']}.json", prop)
                    existing[prop["id"]] = prop
                    auto_applied.append(prop)
                    continue
            if not force and pending_count >= max_proposals:
                deferred_count += 1
                if prop.get("kind") == "distill_session":
                    distill_deferred = True
                continue
            _atomic_json(pdir / f"{prop['id']}.json", prop)
            existing[prop["id"]] = prop
            staged.append(prop)
            pending_count += 1

        pending_all = sorted(
            (p for p in existing.values() if p.get("status") == "pending"),
            key=lambda p: (str(p.get("created_at", "")), str(p["id"])),
        )
        dossier = {
            "schema": DREAM_STATE_SCHEMA,
            "generated_at": now_iso,
            "gate": gate,
            "auto_applied": auto_applied,
            "staged": staged,
            "pending_proposals": pending_all,
            "summary": {
                "checked_records": len(active_rows),
                "candidates_discovered": len(candidates),
                "newly_staged": len(staged),
                "deferred_count": deferred_count,
                "pending_total": len(pending_all),
                "auto_applied_count": len(auto_applied),
            },
        }
        _atomic_json(dream_dossier_json_path(root), dossier)
        _atomic_write(
            dream_dossier_md_path(root),
            _render_dossier_markdown(dossier).encode("utf-8"),
        )

        next_sess_wm = prev_sess_wm if distill_deferred else len(session_rows_now)
        next_retr_wm = prev_retr_wm if distill_deferred else len(retrieval_rows_now)
        new_state = {
            "schema": DREAM_STATE_SCHEMA,
            "last_dream_at": now_iso,
            "last_session_events": len(_read_jsonl_rows(sessions_log_path(root))),
            "last_retrieval_events": len(_read_jsonl_rows(retrieval_log_path(root))),
            "session_watermark_events": next_sess_wm,
            "retrieval_watermark_events": next_retr_wm,
            "runs": int(state.get("runs", 0)) + 1,
            "cooldown_hours": cooldown_hours,
            "min_sessions": min_sessions,
            "max_pending_proposals": max_proposals,
        }
        _atomic_json(dream_state_path(root), new_state)

    if json_output:
        print(json.dumps(dossier, ensure_ascii=False, indent=2))
        return 0

    print(
        f"AutoDream completed: checked {len(active_rows)} active record(s), "
        f"auto-applied {len(auto_applied)}, staged {len(staged)}, "
        f"pending total {len(pending_all)}"
        + (f", deferred {deferred_count} (backlog cap {max_proposals})" if deferred_count else "")
        + "."
    )
    if pending_all:
        print("Pending proposals:")
        for item in pending_all:
            print(f"  - {item['id']} [{item['kind']}]: {item['title']}")
            print(f"    next: {item['suggested_command']}")
    return 0


def dream_status(root: Path, json_output: bool = False) -> int:
    """Display AutoDream state, trigger gate, and pending proposal queue."""
    state = _load_state(root)
    gate = evaluate_dream_gate(
        root,
        cooldown_hours=float(state.get("cooldown_hours", 12.0)),
        min_sessions=int(state.get("min_sessions", 3)),
        max_pending=int(state.get("max_pending_proposals", 5)),
    )
    proposals = _load_proposals(root)
    counts = {"pending": 0, "applied": 0, "rejected": 0}
    pending_list: list[dict[str, Any]] = []
    for prop in sorted(proposals.values(), key=lambda p: (str(p.get("created_at", "")), str(p["id"]))):
        status = str(prop.get("status") or "pending")
        if status in counts:
            counts[status] += 1
        if status == "pending":
            pending_list.append(prop)

    payload = {
        "state": state,
        "gate": gate,
        "counts": counts,
        "pending_proposals": pending_list,
    }
    if json_output:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(
        f"AutoDream status: runs={state.get('runs', 0)}  "
        f"last_dream_at={state.get('last_dream_at') or 'never'}  "
        f"due={'yes' if gate['due'] else 'no'} ({gate['reason']})"
    )
    print(
        f"Proposals: pending={counts['pending']}  "
        f"applied={counts['applied']}  rejected={counts['rejected']}"
    )
    if pending_list:
        print()
        for prop in pending_list:
            print(f"  {prop['id']} [{prop['kind']}]")
            print(f"    {prop['title']}")
            print(f"    next: {prop['suggested_command']}")
    return 0


def dream_apply(
    root: Path,
    proposal_id: str,
    *,
    mark_done: bool = False,
    json_output: bool = False,
) -> int:
    """Apply a deterministic AutoDream proposal or mark a semantic one completed."""
    with archive_lock(root, "dream"):
        path = dream_proposals_dir(root) / f"{proposal_id}.json"
        if not path.is_file():
            print(f"Unknown AutoDream proposal: {proposal_id}", file=sys.stderr)
            return 1
        try:
            prop = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError) as error:
            print(f"Could not read proposal {proposal_id}: {error}", file=sys.stderr)
            return 1
        if prop.get("status") != "pending":
            print(
                f"Proposal {proposal_id} is already {prop.get('status')}.",
                file=sys.stderr,
            )
            return 1

        rc, message = _apply_one_proposal(root, prop, mark_done=mark_done)
        if rc != 0:
            if json_output:
                print(json.dumps({
                    "id": proposal_id, "applied": False, "status": prop.get("status"),
                    "message": message,
                }, ensure_ascii=False, indent=2))
            else:
                print(message, file=sys.stderr)
            return rc

        prop["status"] = "applied"
        prop["updated_at"] = _now_iso()
        prop["resolution_note"] = message
        _atomic_json(path, prop)

    if json_output:
        print(json.dumps({
            "id": proposal_id, "applied": True, "status": "applied", "message": message,
        }, ensure_ascii=False, indent=2))
    else:
        print(message)
    return 0


def dream_reject(
    root: Path,
    proposal_id: str,
    *,
    reason: str | None = None,
    json_output: bool = False,
) -> int:
    """Reject an AutoDream proposal so future dream runs will not re-stage it."""
    with archive_lock(root, "dream"):
        path = dream_proposals_dir(root) / f"{proposal_id}.json"
        if not path.is_file():
            print(f"Unknown AutoDream proposal: {proposal_id}", file=sys.stderr)
            return 1
        try:
            prop = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError) as error:
            print(f"Could not read proposal {proposal_id}: {error}", file=sys.stderr)
            return 1
        if prop.get("status") != "pending":
            print(
                f"Proposal {proposal_id} is already {prop.get('status')}.",
                file=sys.stderr,
            )
            return 1

        prop["status"] = "rejected"
        prop["updated_at"] = _now_iso()
        if reason:
            prop["rejection_reason"] = reason.strip()
        _atomic_json(path, prop)

    if json_output:
        print(json.dumps({
            "id": proposal_id, "rejected": True, "status": "rejected",
            "reason": prop.get("rejection_reason"),
        }, ensure_ascii=False, indent=2))
    else:
        suffix = f" ({prop['rejection_reason']})" if prop.get("rejection_reason") else ""
        print(f"Rejected proposal {proposal_id}{suffix}")
    return 0
