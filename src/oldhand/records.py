"""Oldhand: records layer. Split out of the former single-file CLI."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path, PurePosixPath
import re
import subprocess
from typing import Any

from .constants import FRONTMATTER_RE, HEADING_RE, RELATION_TYPES, SECTION_RE, yaml


def parse_expires_at(value: Any) -> tuple[bool, date | datetime] | None:
    """Parse an optional `expires_at` scalar into (is_date_only, value).

    YAML `safe_load` parses unquoted YYYY-MM-DD scalars as `datetime.date`
    and unquoted timestamps as `datetime.datetime`. Both quoted strings and
    native YAML date/datetime objects are supported.
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("expires_at must be an ISO-8601 date or offset-aware datetime")
        return False, value
    if isinstance(value, date):
        return True, value
    if not isinstance(value, str):
        raise ValueError("expires_at must be an ISO-8601 date or offset-aware datetime")
    raw = value.strip()
    if not raw:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        try:
            return True, date.fromisoformat(raw)
        except ValueError as error:
            raise ValueError("expires_at must be an ISO-8601 date or offset-aware datetime") from error
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as error:
        raise ValueError("expires_at must be an ISO-8601 date or offset-aware datetime") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None or "T" not in raw:
        raise ValueError("expires_at must be an ISO-8601 date or offset-aware datetime")
    return False, parsed


def is_expired(value: Any, now: datetime | None = None) -> bool:
    """Return True when `expires_at` is set, valid, and strictly in the past."""
    try:
        parsed = parse_expires_at(value)
    except ValueError:
        return False
    if parsed is None:
        return False
    is_date_only, target = parsed
    current = now if now is not None else datetime.now().astimezone()
    if is_date_only:
        return current.astimezone().date() > target
    return current.astimezone() > target.astimezone()


GRAPH_START = "<!-- oldhand:graph:start -->"
GRAPH_END = "<!-- oldhand:graph:end -->"


def graph_section_range(text: str) -> tuple[int, int] | None:
    starts = list(re.finditer(r"(?m)^" + re.escape(GRAPH_START) + r"\r?$", text))
    ends = list(re.finditer(r"(?m)^" + re.escape(GRAPH_END) + r"\r?$", text))
    if not starts and not ends:
        return None
    if len(starts) != 1 or len(ends) != 1 or ends[0].start() < starts[0].end():
        raise ValueError("malformed Oldhand graph ownership markers")
    end = ends[0].end()
    if text[end:end + 1] == "\n":
        end += 1
    return starts[0].start(), end


def without_graph_section(text: str) -> str:
    owned = graph_section_range(text)
    return text if owned is None else text[:owned[0]] + text[owned[1]:]


def parse_sections(body: str) -> dict[str, str]:
    matches = list(SECTION_RE.finditer(body))
    sections: dict[str, str] = {}
    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        sections[m.group(1).strip().lower()] = body[start:end].strip()
    return sections


def normalize_relations(value: Any) -> dict[str, list[str]]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("relations must be a mapping")
    out: dict[str, list[str]] = {}
    for k, v in value.items():
        if k not in RELATION_TYPES:
            raise ValueError(f"invalid relation type '{k}'")
        targets = [v] if isinstance(v, str) else v
        if not isinstance(targets, list) or any(
            not isinstance(target, str) or not target.strip() for target in targets
        ):
            raise ValueError(f"relation '{k}' must contain nonempty string targets")
        out[k] = targets
    return out


def normalize_anchors(value: Any) -> list[str]:
    """Validate and normalize relative POSIX code-anchor paths."""
    if value is None:
        return []
    raw_items = [value] if isinstance(value, str) else value
    if not isinstance(raw_items, list):
        raise ValueError("anchors must be a list of relative file paths")
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("anchors must contain nonempty string paths")
        norm = item.strip().replace("\\", "/")
        while "//" in norm:
            norm = norm.replace("//", "/")
        while norm.startswith("./"):
            norm = norm[2:]
        if not norm or norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
            raise ValueError(f"anchor path must be relative to the collection root: '{item}'")
        parts = PurePosixPath(norm).parts
        if ".." in parts:
            raise ValueError(f"anchor path must not contain '..': '{item}'")
        canonical = "/".join(parts)
        if canonical not in seen:
            seen.add(canonical)
            out.append(canonical)
    return out


def _parse_iso_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if (value.tzinfo is not None and value.utcoffset() is not None) else None
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def check_anchor_drift(
    collection_root: Path,
    anchors: list[str],
    updated_at: str,
    git_cache: dict[tuple[Path, str], str | None] | None = None,
) -> list[dict[str, str]]:
    """Return missing or git-modified code anchors newer than `updated_at`."""
    if not anchors:
        return []
    cache = git_cache if git_cache is not None else {}
    in_git_key = (collection_root, "__in_git__")
    if in_git_key not in cache:
        try:
            probe = subprocess.run(
                ["git", "-C", str(collection_root), "rev-parse", "--is-inside-work-tree"],
                capture_output=True, text=True, encoding="utf-8", check=False, timeout=5,
            )
            cache[in_git_key] = "true" if (probe.returncode == 0 and probe.stdout.strip() == "true") else None
        except (OSError, subprocess.SubprocessError):
            cache[in_git_key] = None
    in_git = cache[in_git_key] == "true"
    updated_dt = _parse_iso_dt(updated_at)

    drifted: list[dict[str, str]] = []
    for anchor_path in anchors:
        target = collection_root / anchor_path
        if not target.exists():
            drifted.append({"path": anchor_path, "state": "missing"})
            continue
        if not in_git or updated_dt is None:
            continue
        cache_key = (collection_root, anchor_path)
        if cache_key not in cache:
            try:
                res = subprocess.run(
                    ["git", "-C", str(collection_root), "log", "-1", "--format=%cI", "--", anchor_path],
                    capture_output=True, text=True, encoding="utf-8", check=False, timeout=5,
                )
                commit_iso = res.stdout.strip() if res.returncode == 0 else ""
                cache[cache_key] = commit_iso or None
            except (OSError, subprocess.SubprocessError):
                cache[cache_key] = None
        commit_iso = cache[cache_key]
        if commit_iso:
            commit_dt = _parse_iso_dt(commit_iso)
            if commit_dt is not None and commit_dt > updated_dt:
                drifted.append({
                    "path": anchor_path,
                    "state": "modified",
                    "last_commit": commit_iso,
                })
    return drifted


_BODY_SECTION_RE = re.compile(r"^(#{2,4})\s+(.+?)\s*$", re.M)


def list_body_sections(body: str) -> list[dict[str, Any]]:
    """Return ordered ##/###/#### sections with heading ancestry and full subtree slices."""
    matches = list(_BODY_SECTION_RE.finditer(body))
    if not matches:
        return []
    stack: list[tuple[int, str]] = []
    sections: list[dict[str, Any]] = []
    for index, match in enumerate(matches):
        level = len(match.group(1))
        heading = match.group(2).strip()
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, heading))
        ancestry = [name for _lvl, name in stack]
        end = len(body)
        for nxt in matches[index + 1:]:
            if len(nxt.group(1)) <= level:
                end = nxt.start()
                break
        sections.append({
            "heading": heading,
            "level": level,
            "ancestry": ancestry,
            "path": " > ".join(ancestry),
            "content": body[match.start():end].strip(),
        })
    return sections


def extract_sections(body: str, query: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Match sections by exact ancestry path, exact heading, or case-insensitive substring."""
    sections = list_body_sections(body)
    available = [section["path"] for section in sections]
    needle = query.strip().lower()
    if not needle:
        return [], available
    exact_path = [s for s in sections if s["path"].lower() == needle]
    if exact_path:
        return exact_path, available
    exact_heading = [s for s in sections if s["heading"].lower() == needle]
    if exact_heading:
        return exact_heading, available
    partial = [
        s for s in sections
        if needle in s["heading"].lower() or needle in s["path"].lower()
    ]
    return partial, available


def parse_record(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    m = FRONTMATTER_RE.match(text)
    if not m:
        raise ValueError("missing YAML frontmatter")
    meta = yaml.safe_load(m.group(1)) or {}
    if not isinstance(meta, dict):
        raise ValueError("frontmatter must be a mapping")

    # Navigation is derived from metadata, not additional learned knowledge.
    # Keep the original text for fingerprints, but do not rank generated links.
    body = without_graph_section(text[m.end():]).strip()
    hm = HEADING_RE.search(body)
    title = hm.group(1).strip() if hm else str(meta.get("title") or path.stem)
    sections = parse_sections(body)

    topics = meta.get("topics") or []
    if isinstance(topics, str):
        topics = [topics]
    topics = [str(x).strip() for x in topics if str(x).strip()]

    return {
        "meta": meta,
        "title": title,
        "summary": sections.get("summary", "").strip(),
        "sections": sections,
        "body": body,
        "topics": topics,
        "relations": normalize_relations(meta.get("relations")),
        "anchors": normalize_anchors(meta.get("anchors")),
        "text": text,
    }


def record_files(collection_root: Path, root: Path | None = None) -> list[Path]:
    """Record files of one collection; with `root`, `.oldhandignore` applies."""
    mem = collection_root / "memory"
    if not mem.is_dir():
        return []
    from .ignore import load_ignore
    ignore = load_ignore(root) if root is not None else None
    files = []
    for p in mem.rglob("*.md"):
        if p.name in {"README.md", "SCHEMA.md", "MEMORY_INDEX.md"}:
            continue
        # examples document the format but are not live memory
        if "examples" in p.parts:
            continue
        if ignore and ignore.matches(p):
            continue
        files.append(p)
    return sorted(files)
