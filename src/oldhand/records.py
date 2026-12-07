"""Oldhand: records layer. Split out of the former single-file CLI."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
import re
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
        "text": text,
    }


def record_files(collection_root: Path) -> list[Path]:
    mem = collection_root / "memory"
    if not mem.is_dir():
        return []
    files = []
    for p in mem.rglob("*.md"):
        if p.name in {"README.md", "SCHEMA.md", "MEMORY_INDEX.md"}:
            continue
        # examples document the format but are not live memory
        if "examples" in p.parts:
            continue
        files.append(p)
    return sorted(files)
