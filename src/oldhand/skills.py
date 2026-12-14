"""Safe on-demand SKILL.md importer with plugin discovery, symlink guard, and trust provenance."""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .constants import yaml
from .indexing import rebuild


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return s[:48] or "skill"


def _parse_skill_md(path: Path) -> tuple[str, str, str]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    name = path.parent.name
    desc = ""
    body = raw
    if raw.startswith("---\n"):
        parts = raw.split("\n---\n", 1)
        if len(parts) == 2:
            fm_text, body = parts[0][4:], parts[1].strip()
            try:
                fm = yaml.safe_load(fm_text)
            except Exception:
                fm = None
            if isinstance(fm, dict):
                if fm.get("name"):
                    name = str(fm["name"]).strip()
                if fm.get("description"):
                    desc = " ".join(str(fm["description"]).split())
            else:
                m_name = re.search(r"^name:\s*(.+)$", fm_text, re.MULTILINE)
                if m_name:
                    name = m_name.group(1).strip().strip('"').strip("'")
                m_desc = re.search(r"^description:\s*(.+)$", fm_text, re.MULTILINE)
                if m_desc:
                    desc = m_desc.group(1).strip().strip('"').strip("'")
    if not desc:
        for line in body.splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                desc = s[:280]
                break
    return name, desc, body


def _normalize_headings(md: str) -> str:
    """Demote # / ## headings to ### outside fenced code blocks."""
    out: list[str] = []
    in_fence = False
    for line in md.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            out.append(line)
            continue
        if not in_fence and re.match(r"^#{1,2}\s+", line):
            out.append("### " + re.sub(r"^#{1,2}\s+", "", line))
        else:
            out.append(line)
    return "\n".join(out).strip()


def _discover_skill_files(source_roots: list[Path]) -> tuple[list[tuple[Path, Path]], list[dict[str, str]]]:
    """Return ([(source_root, skill_md), ...], skipped_symlinks)."""
    discovered: list[tuple[Path, Path]] = []
    skipped_symlinks: list[dict[str, str]] = []
    for raw_root in source_roots:
        if not raw_root.exists():
            continue
        resolved_root = raw_root.resolve()
        candidates = sorted(
            set(raw_root.glob("*/SKILL.md")) | set(raw_root.glob("*/skills/*/SKILL.md"))
        )
        for cand in candidates:
            real_file = cand.resolve()
            real_parent = cand.parent.resolve()
            if not (real_file.is_relative_to(resolved_root) and real_parent.is_relative_to(resolved_root)):
                skipped_symlinks.append({
                    "source": str(resolved_root),
                    "path": str(cand),
                    "resolved": str(real_file),
                })
                continue
            discovered.append((resolved_root, real_file))
    return discovered, skipped_symlinks


def sync_skills(
    root: Path,
    sources: list[Path],
    output: str = "skills",
    trust: str = "local",
    dry_run: bool = False,
    json_output: bool = False,
) -> int:
    """Sync SKILL.md files from flat and plugin roots into memory/<output>/ as searchable records."""
    if trust not in ("local", "repo"):
        raise ValueError("trust must be 'local' or 'repo'")
    clean_output = output.strip().strip("/\\")
    if not clean_output or ".." in Path(clean_output).parts:
        raise ValueError("output must be a safe relative directory name under memory/")

    discovered, skipped_symlinks = _discover_skill_files(sources)
    seen: dict[str, tuple[Path, Path, str, str, str]] = {}
    for src_root, skill_md in discovered:
        name, desc, body = _parse_skill_md(skill_md)
        key = name.strip().lower()
        if key not in seen:
            seen[key] = (src_root, skill_md, name, desc, body)

    dest_dir = root / "memory" / clean_output
    now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    synced: list[dict[str, str]] = []
    unchanged: list[str] = []

    for key in sorted(seen):
        src_root, skill_md, name, desc, body = seen[key]
        slug = _slugify(name)
        rec_id = f"skill_{slug}"
        topic_tokens = [t for t in re.split(r"[^a-z0-9]+", name.lower()) if len(t) >= 2]
        topics = ["skill", f"trust-{trust}"] + list(dict.fromkeys(topic_tokens))[:6]
        topics_yaml = "\n".join(f"- {t}" for t in topics)
        norm_body = _normalize_headings(body)
        target_path = dest_dir / f"{slug}.md"

        # Preserve created_at if updating an existing record so timestamps stay stable
        created_at = now_iso
        if target_path.exists():
            existing = target_path.read_text(encoding="utf-8", errors="replace")
            m_created = re.search(r"^created_at:\s*(.+)$", existing, re.MULTILINE)
            if m_created:
                created_at = m_created.group(1).strip()

        content = f"""---
schema_version: 1
id: {rec_id}
type: reference
status: current
importance: normal
scope: subsystem
risk: low
durability: long_lived
evidence: documented
topics:
{topics_yaml}
created_at: {created_at}
updated_at: {now_iso}
expires_at: null
relations: {{}}
---

# Skill: {name}

## Summary

{desc}

## Knowledge

{norm_body}

## Verification

- Synced from `{skill_md}` (trust=`{trust}`, source_root=`{src_root}`).

## References

- `{skill_md}`
"""
        if target_path.exists():
            existing = target_path.read_text(encoding="utf-8", errors="replace")
            # Compare ignoring updated_at line for idempotency
            strip_ts = lambda s: re.sub(r"^updated_at:.*$", "", s, flags=re.MULTILINE)
            if strip_ts(existing) == strip_ts(content):
                unchanged.append(rec_id)
                continue

        synced.append({"id": rec_id, "path": str(target_path), "source": str(skill_md)})
        if not dry_run:
            dest_dir.mkdir(parents=True, exist_ok=True)
            target_path.write_text(content, encoding="utf-8")

    if not dry_run and synced:
        if json_output:
            with redirect_stdout(io.StringIO()):
                rebuild(root)
        else:
            rebuild(root)

    payload: dict[str, Any] = {
        "dry_run": dry_run,
        "trust": trust,
        "output_dir": f"memory/{clean_output}",
        "source_roots": [str(s) for s in sources],
        "synced_count": len(synced),
        "unchanged_count": len(unchanged),
        "skipped_symlinks_count": len(skipped_symlinks),
        "synced": synced,
        "unchanged": unchanged,
        "skipped_symlinks": skipped_symlinks,
    }
    if json_output:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        mode = " [dry-run]" if dry_run else ""
        print(
            f"sync-skills{mode}: {len(synced)} synced, {len(unchanged)} unchanged, "
            f"{len(skipped_symlinks)} skipped symlink(s) -> memory/{clean_output}/"
        )
        for item in skipped_symlinks:
            print(f"  skipped symlink outside source root: {item['path']} -> {item['resolved']}")
    return 0
