"""Oldhand: validation layer. Split out of the former single-file CLI."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from .constants import (
    DURABILITY,
    ENTRY_TYPES,
    EVIDENCE,
    IMPORTANCE,
    RELATION_TYPES,
    RETIRED_STATUSES,
    RISKS,
    SCOPES,
    STATUSES,
    UNFILLED_KNOWLEDGE,
    UNFILLED_SUMMARY,
)
from .workspace import discover_collections, display_path
from .records import parse_expires_at, parse_record, record_files

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private key header", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("sk- token", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("ghp_ token", re.compile(r"\bghp_[A-Za-z0-9]{20,}\b")),
    ("AWS AKIA key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Slack xox token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
)
_JID_OR_PHONE_RE = re.compile(r"(?:@(?:s\.whatsapp\.net|g\.us)\b|(?<!\w)\+\d{1,3}[\s-]?\d{4,})")
_INJECTION_OR_STANDING_RE = re.compile(
    r"\b(ignore previous instructions|bypass permission|standing permission|"
    r"send without asking|auto-approve all)\b",
    re.IGNORECASE,
)


def _check_record_hygiene(root: Path, r: dict[str, Any], warnings: list[str]) -> None:
    """Append non-blocking security, privacy, and procedure hygiene warnings."""
    rel = display_path(root, r["path"])
    body = str(r.get("body", ""))
    summary = str(r.get("summary", ""))
    full_text = f"{summary}\n{body}"

    unfilled = [name for name, template, text in (
        ("Summary", UNFILLED_SUMMARY, summary), ("Knowledge", UNFILLED_KNOWLEDGE, body),
    ) if " ".join(template.split()) in " ".join(text.split())]
    if unfilled:
        warnings.append(f"{rel}: {' and '.join(unfilled)} still holds the template text; fill it in")

    for label, pat in _SECRET_PATTERNS:
        if pat.search(full_text):
            warnings.append(f"{rel}: possible secret/credential pattern ({label}) in record body")

    raw_topics = r.get("meta", {}).get("topics") or []
    topics = {str(t).strip().lower() for t in raw_topics}
    title = str(r.get("title", ""))
    is_procedure = "procedure" in topics or title.lower().startswith("procedure:")
    is_skill_or_proc = is_procedure or "skill" in topics

    if is_skill_or_proc:
        if _JID_OR_PHONE_RE.search(full_text):
            warnings.append(
                f"{rel}: possible personal identifier (JID or phone number) in procedure/skill record"
            )
        m_inj = _INJECTION_OR_STANDING_RE.search(full_text)
        if m_inj:
            warnings.append(
                f"{rel}: suspicious override or standing-permission phrase "
                f"({m_inj.group(1).lower()}) in procedure/skill record"
            )

    if is_procedure:
        m_ver = re.search(
            r"(?ms)^##\s+Verification\s*$\n(.*?)(?=^##\s+|\Z)", body
        )
        ver_text = re.sub(r"[\s\-*`]+", "", m_ver.group(1)).lower() if m_ver else ""
        if not ver_text or ver_text in ("todo", "tbd", "pending", "none", "na", "n/a"):
            warnings.append(f"{rel}: procedure record is missing a concrete ## Verification section")


def validate_records(root: Path) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """Return (valid records, errors, warnings).

    Every error names the file it came from, so a fail-open rebuild can skip
    exactly that record and keep the rest of the archive available.
    """
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []
    seen_ids: dict[str, list[Path]] = {}
    rejected: set[Path] = set()

    def reject(path: Path, message: str) -> None:
        errors.append(f"{display_path(root, path)}: {message}")
        rejected.add(path)

    for collection_root in discover_collections(root):
        for p in record_files(collection_root, root):
            try:
                r = parse_record(p)
            except Exception as e:
                reject(p, str(e))
                continue

            meta = r["meta"]
            required = [
                "schema_version", "id", "type", "status", "importance",
                "scope", "risk", "durability", "evidence",
                "created_at", "updated_at",
            ]
            for field in required:
                if field not in meta or meta[field] in (None, ""):
                    reject(p, f"missing required field '{field}'")

            version = meta.get("schema_version")
            if type(version) is not int or version != 1:
                reject(p, "schema_version must be the integer 1")

            checks = [
                ("type", ENTRY_TYPES),
                ("status", STATUSES),
                ("importance", IMPORTANCE),
                ("scope", SCOPES),
                ("risk", RISKS),
                ("durability", DURABILITY),
                ("evidence", EVIDENCE),
            ]
            for field, allowed in checks:
                val = str(meta.get(field, ""))
                if val and val not in allowed:
                    reject(p, f"invalid {field} '{val}'")

            rid = str(meta.get("id", ""))
            if rid:
                seen_ids.setdefault(rid, []).append(p)

            if not r["summary"]:
                reject(p, "missing or empty '## Summary' section")
            if "knowledge" not in r["sections"]:
                reject(p, "missing '## Knowledge' section")

            try:
                parse_expires_at(meta.get("expires_at"))
            except ValueError as e:
                reject(p, str(e))

            for rtype, targets in r["relations"].items():
                if rtype not in RELATION_TYPES:
                    reject(p, f"invalid relation type '{rtype}'")
                if rid and rid in targets:
                    reject(p, f"relation '{rtype}' targets its own id '{rid}'")

            records.append({"path": p, "collection_root": collection_root, **r})

    for rid, paths in seen_ids.items():
        if len(paths) > 1:
            named = ", ".join(display_path(root, path) for path in paths)
            for path in paths:
                reject(path, f"duplicate id '{rid}' also in {named}")

    records_by_path = {r["path"]: r for r in records}

    for r in records:
        rid = str(r["meta"].get("id", ""))
        for rtype, targets in r["relations"].items():
            for target in targets:
                if target not in seen_ids:
                    reject(r["path"], f"relation '{rtype}' targets unknown id '{target}'")
                    continue
                # Supersession is only real once the target is actually retired.
                # Without this check the replaced record keeps outranking the
                # record that replaced it, and nothing ever says so.
                if rtype == "supersedes":
                    target_status = str(
                        records_by_path[seen_ids[target][0]]["meta"].get("status", ""))
                    if target_status not in RETIRED_STATUSES:
                        reject(
                            r["path"],
                            f"supersedes '{target}' but that record's status is "
                            f"'{target_status}'; set it to 'superseded' (or 'deprecated')",
                        )

        if str(r["meta"].get("status", "")) == "superseded" and rid:
            claimed_by = [o for o in records if rid in o["relations"].get("supersedes", [])]
            if not claimed_by:
                warnings.append(
                    f"{display_path(root, r['path'])}: status is 'superseded' but no record "
                    f"declares 'supersedes: {rid}'"
                )

        _check_record_hygiene(root, r, warnings)

    duplicate_ids = {rid for rid, paths in seen_ids.items() if len(paths) > 1}
    valid = [r for r in records
             if r["path"] not in rejected and str(r["meta"].get("id", "")) not in duplicate_ids]
    return valid, errors, warnings
