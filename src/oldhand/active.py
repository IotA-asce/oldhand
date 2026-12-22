"""Oldhand: active-operation harness hook handlers."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sys
from typing import Any

from .dream import evaluate_dream_gate, sessions_log_path
from .harness import agent_command
from .quickstart import has_notes
from .recall import prompt_links, prompt_matches, render_matches
from .search import _collect_context_matches, top_critical_invariants
from .workspace import archive_lock, discover_collections


ACTIVE_HARNESSES = ("claude", "antigravity", "generic")
DEFAULT_HOOK_BUDGET = 400


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def _read_hook_stdin() -> dict[str, Any]:
    """Read optional JSON payload from stdin without blocking or failing."""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return {}
        raw = sys.stdin.read()
    except Exception:
        return {}
    if not raw or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _is_archive_root(root: Path) -> bool:
    return (root / "memory").is_dir() or (root / ".oldhand").is_dir()


def _append_session_event(root: Path, row: dict[str, Any]) -> None:
    if not _is_archive_root(root):
        return
    try:
        with archive_lock(root, "sessions"):
            log_path = sessions_log_path(root)
            log_path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(row, ensure_ascii=False) + "\n"
            with log_path.open("a", encoding="utf-8") as handle:
                handle.write(line)
    except OSError:
        return


def _antigravity_tool_call(payload: dict[str, Any]) -> dict[str, Any]:
    """Antigravity nests the tool as `toolCall: {"name": ..., "args": {...}}`."""
    tool_call = payload.get("toolCall")
    return tool_call if isinstance(tool_call, dict) else {}


def _hook_tool_name(payload: dict[str, Any]) -> str:
    name = (payload.get("tool_name") or payload.get("toolName")
            or _antigravity_tool_call(payload).get("name") or "")
    return str(name).strip()


def _extract_touched_path(root: Path, payload: dict[str, Any]) -> str | None:
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        tool_input = payload.get("toolInput")
    if not isinstance(tool_input, dict):
        tool_input = _antigravity_tool_call(payload).get("args")
    if not isinstance(tool_input, dict):
        return None
    raw_path = None
    for key in ("file_path", "path", "Path", "target_file", "TargetFile"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            raw_path = val.strip()
            break
    if not raw_path:
        return None
    norm = raw_path.replace("\\", "/")
    while "//" in norm:
        norm = norm.replace("//", "/")
    candidate = Path(raw_path)
    try:
        resolved_root = root.resolve()
        if candidate.is_absolute():
            rel = candidate.resolve().relative_to(resolved_root).as_posix()
        else:
            stripped = norm[2:] if norm.startswith("./") else norm
            rel = (resolved_root / stripped).resolve().relative_to(resolved_root).as_posix()
    except (OSError, ValueError):
        return None
    if not rel or rel == "." or rel.startswith(".oldhand/"):
        return None
    return rel


def _trim_to_budget(lines: list[str], budget: int) -> str:
    if budget <= 0 or not lines:
        return ""
    char_cap = max(80, budget * 4)
    kept: list[str] = []
    used = 0
    for line in lines:
        add_len = len(line) + (1 if kept else 0)
        if used + add_len <= char_cap:
            kept.append(line)
            used += add_len
        elif not kept:
            kept.append(line[: max(1, char_cap - 3)].rstrip() + "...")
            break
        else:
            break
    return "\n".join(kept)


def hook_session_start(
    root: Path,
    *,
    harness: str = "generic",
    budget: int = DEFAULT_HOOK_BUDGET,
    json_output: bool = False,
) -> int:
    """Emit a token-bounded active memory brief and log the session start."""
    payload = _read_hook_stdin()
    session_id = str(payload.get("session_id") or payload.get("conversationId") or "")
    cwd = str(payload.get("cwd") or "")
    _append_session_event(root, {
        "at": _now_iso(),
        "event": "session_start",
        "harness": harness,
        "session_id": session_id,
        "cwd": cwd,
    })

    context_matches: list[dict[str, Any]] = []
    invariants: list[dict[str, Any]] = []
    gate = {
        "due": False,
        "reason": "uninitialized",
        "pending_proposals": 0,
        "backlog_capped": False,
        "new_sessions": 0,
        "new_friction": 0,
        "new_searches": 0,
        "last_dream_at": None,
        "hours_since_last": None,
    }
    if _is_archive_root(root):
        try:
            _files, context_matches = _collect_context_matches(
                root, git_diff=True, limit=3, warn=False,
            )
            if len(context_matches) < 3:
                seen = {str(item["id"]) for item in context_matches}
                invariants = top_critical_invariants(root, limit=2, exclude_ids=seen)
        except Exception:
            context_matches = []
            invariants = []
        try:
            gate = evaluate_dream_gate(root)
        except Exception:
            pass

    lines: list[str] = []
    if context_matches or invariants:
        lines.append("[Oldhand active memory]")
        for item in context_matches:
            reasons = ",".join(item.get("match_reasons") or [])
            lines.append(
                f"- {item['id']} [{item['importance']}|{reasons}]: {item['title']}"
            )
        for item in invariants:
            lines.append(
                f"- {item['id']} [{item['importance']}|invariant]: {item['title']}"
            )

    if _is_archive_root(root):
        command = agent_command(root)
        if command != "oldhand":
            lines.insert(0, f"To reach this project's Oldhand archive, run `{command}` "
                            "wherever instructions say `oldhand`.")

    pending = int(gate.get("pending_proposals", 0))
    if _is_archive_root(root) and not has_notes(root):
        lines.append(
            "Oldhand keeps this project's engineering notes and has none yet. When you find "
            "out something that would be expensive to find out again, offer to save it: "
            "`oldhand new`, fill in the file, then `oldhand rebuild`. "
            "Advice: `oldhand guide writing`."
        )
    elif not has_notes(root, at_least=2):
        pass  # one note gives AutoDream nothing to compare
    elif pending > 0:
        lines.append(
            f"Oldhand AutoDream: {pending} pending proposal(s). Inspect with `oldhand dream-status`."
        )
    elif gate.get("due"):
        lines.append(
            "Oldhand AutoDream has new signal ready. Run `oldhand dream` when idle."
        )

    brief = _trim_to_budget(lines, budget)

    if harness == "claude":
        out = (
            {
                "hookSpecificOutput": {
                    "hookEventName": "SessionStart",
                    "additionalContext": brief,
                }
            }
            if brief else {}
        )
        print(json.dumps(out, ensure_ascii=False))
    elif harness == "antigravity":
        out = (
            {
                "injectSteps": [
                    {
                        "systemMessage": {
                            "systemMessage": brief,
                        }
                    }
                ]
            }
            if brief else {}
        )
        print(json.dumps(out, ensure_ascii=False))
    elif json_output:
        print(json.dumps({
            "event": "session_start",
            "harness": harness,
            "context_matches": context_matches,
            "invariants": invariants,
            "pending_proposals": pending,
            "dream_due": bool(gate.get("due")),
            "dream_reason": str(gate.get("reason") or ""),
            "brief": brief,
        }, ensure_ascii=False, indent=2))
    else:
        if brief:
            print(brief)
    return 0


def hook_prompt(
    root: Path,
    *,
    harness: str = "generic",
    json_output: bool = False,
) -> int:
    """Search with the message a person just sent and hand over the best notes.

    Always returns 0: a nonzero status can block the person's message.
    """
    context = ""
    hits: list[dict[str, Any]] = []
    try:
        prompt = _read_hook_stdin().get("prompt")
        if isinstance(prompt, str) and discover_collections(root):
            hits = prompt_matches(root, prompt)
            context = render_matches(
                hits, agent_command(root), prompt_links(root, hits)) if hits else ""
    except (Exception, SystemExit):
        hits, context = [], ""
    if harness == "claude":
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit", "additionalContext": context,
        }} if context else {}, ensure_ascii=False))
    elif json_output:
        print(json.dumps({"event": "prompt", "harness": harness,
                          "matches": [hit["id"] for hit in hits],
                          "context": context}, ensure_ascii=False, indent=2))
    elif context:
        print(context)
    return 0


def hook_post_tool(
    root: Path,
    *,
    harness: str = "generic",
    json_output: bool = False,
) -> int:
    """Silently capture tool friction and repo file touches from PostToolUse payloads."""
    payload = _read_hook_stdin()
    tool_name = _hook_tool_name(payload)
    raw_error = payload.get("error")
    is_error = bool(payload.get("is_error") or payload.get("isError"))
    if isinstance(raw_error, dict):
        err_text = str(raw_error.get("message") or raw_error).strip()
    elif raw_error is not None:
        err_text = str(raw_error).strip()
    else:
        err_text = ""

    recorded_event: str | None = None
    if is_error or err_text:
        snippet = (err_text or "tool error")[:120]
        _append_session_event(root, {
            "at": _now_iso(),
            "event": "tool_friction",
            "harness": harness,
            "tool": tool_name or "unknown",
            "error": snippet,
        })
        recorded_event = "tool_friction"
    else:
        rel = _extract_touched_path(root, payload)
        if rel is not None:
            _append_session_event(root, {
                "at": _now_iso(),
                "event": "file_touch",
                "harness": harness,
                "tool": tool_name or "unknown",
                "path": rel,
            })
            recorded_event = "file_touch"

    if harness in ("claude", "antigravity"):
        print("{}")
    elif json_output:
        print(json.dumps({
            "event": "post_tool",
            "harness": harness,
            "recorded": recorded_event,
        }, ensure_ascii=False, indent=2))
    return 0


def hook_stop(
    root: Path,
    *,
    harness: str = "generic",
    json_output: bool = False,
) -> int:
    """Record turn completion and evaluate whether AutoDream is due."""
    payload = _read_hook_stdin()
    session_id = str(payload.get("session_id") or payload.get("conversationId") or "")
    stop_hook_active = bool(payload.get("stop_hook_active"))
    had_error = bool(payload.get("error"))
    _append_session_event(root, {
        "at": _now_iso(),
        "event": "stop",
        "harness": harness,
        "session_id": session_id,
        "had_error": had_error,
    })

    gate = {
        "due": False,
        "reason": "uninitialized",
        "pending_proposals": 0,
        "backlog_capped": False,
        "new_sessions": 0,
        "new_friction": 0,
        "new_searches": 0,
        "last_dream_at": None,
        "hours_since_last": None,
    }
    if _is_archive_root(root):
        try:
            if has_notes(root, at_least=2):
                gate = evaluate_dream_gate(root)
        except Exception:
            pass

    if harness == "antigravity":
        print(json.dumps({"decision": "allow"}, ensure_ascii=False))
    elif harness == "claude":
        if gate.get("due") and not stop_hook_active:
            print(json.dumps({
                "systemMessage": (
                    "Oldhand AutoDream has new signal ready. "
                    "Run /oldhand-dream or `oldhand dream` to distill."
                )
            }, ensure_ascii=False))
        else:
            print("{}")
    elif json_output:
        print(json.dumps({
            "event": "stop",
            "harness": harness,
            "stop_hook_active": stop_hook_active,
            "gate": gate,
        }, ensure_ascii=False, indent=2))
    else:
        if gate.get("due") and not stop_hook_active:
            print(f"Oldhand AutoDream due ({gate['reason']}). Run `oldhand dream` to distill.")
    return 0
