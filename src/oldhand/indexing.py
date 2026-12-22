"""Oldhand: indexing layer. Split out of the former single-file CLI."""

from __future__ import annotations

from . import __version__ as OLDHAND_VERSION
from datetime import datetime
from pathlib import Path
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import uuid

from .constants import (
    ATTRIBUTION_WINDOW_SECONDS,
    INDEX_LAYOUT_VERSION,
    LEGACY_TOKENIZER_SIGNATURE,
    RELATION_TYPES,
    RETRIEVAL_PROFILES,
    SECTION_MARKER,
    TOKENIZER_SIGNATURE,
)
from .workspace import (
    archive_lock,
    collection_id,
    collection_name,
    db_path,
    discover_collections,
    display_path,
    schema_path,
)
from .ignore import ignore_file, load_ignore
from .records import record_files
from .validation import validate_records


def resolve_retrieval_profile(profile: str | None = None, *, default_if_unset: str | None = "default") -> str | None:
    """Resolve retrieval profile from explicit arg, OLDHAND_RETRIEVAL_PROFILE, or default."""
    raw = profile if profile is not None else os.environ.get("OLDHAND_RETRIEVAL_PROFILE")
    if raw is None or not str(raw).strip():
        return default_if_unset
    normalized = str(raw).strip().lower()
    if normalized not in RETRIEVAL_PROFILES:
        raise ValueError(
            f"Unknown retrieval profile: {raw!r}. Expected one of: {', '.join(RETRIEVAL_PROFILES)}"
        )
    return normalized


def connect(root: Path) -> sqlite3.Connection:
    db = db_path(root)
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    return con


def token_estimate(text: str) -> int:
    # Deliberately deterministic, dependency-free approximation.
    return max(1, round(len(text) / 4))


_STRUCTURAL_HEADING = re.compile(
    r"^(context|changes|links|summary|from the summary|risks|testing|"
    r"follow.?up|rollback|verification|references|knowledge|what changed"
    r"( and why it mattered)?|background|overview)\b",
    re.I)


_MIN_SECTION_CHARS = 200


def split_sections(body: str) -> list[tuple[str, str]]:
    """Split a record body into (heading, passage) pairs worth indexing.

    Only sections that name something. Structural headings are skipped, as are
    passages too short to carry a finding, so a small record produces no extra
    rows at all and the index stays close to one row per record.
    """
    parts = re.split(r"^(#{2,4})\s+(.+?)\s*$", body, flags=re.M)
    if len(parts) < 4:
        return []
    out: list[tuple[str, str]] = []
    # re.split with two groups yields: [pre, hashes, heading, text, hashes, ...]
    for i in range(1, len(parts) - 2, 3):
        heading = parts[i + 1].strip()
        passage = parts[i + 2].strip()
        if _STRUCTURAL_HEADING.match(heading):
            continue
        if len(passage) < _MIN_SECTION_CHARS:
            continue
        out.append((heading, passage))
    return out


_LEGACY_IDENT = re.compile(r"\b(?=\w*[a-z])(?=\w*[A-Z_.])[A-Za-z][A-Za-z0-9_.]{2,}\b")


_IDENT = re.compile(
    r"\b(?:(?=\w*[a-z])(?=\w*[A-Z_.])|(?=\w*[A-Z])(?=\w*[_.]))[A-Za-z][A-Za-z0-9_.]{2,}\b"
)


_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z0-9]+|[A-Z]+")


def expand_identifiers(text: str, *, legacy: bool = False) -> str:
    """Component words of every identifier in `text`, space separated.

    Returns only the added terms, never the original, so callers decide where
    to append them. An empty string when there is nothing identifier-shaped,
    which is the common case for prose.
    """
    if not text:
        return ""
    pattern = _LEGACY_IDENT if legacy else _IDENT
    out: list[str] = []
    seen: set[str] = set()
    for match in pattern.finditer(text):
        token = match.group(0)
        parts = [w for chunk in token.replace(".", "_").split("_") if chunk
                 for w in _CAMEL.findall(chunk)]
        parts = [w.lower() for w in parts if len(w) > 1]
        # One part means the split found nothing the tokenizer had not already.
        if len(parts) < 2:
            continue
        for w in parts:
            if w not in seen:
                seen.add(w)
                out.append(w)
    return " ".join(out)


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def archive_fingerprint(root: Path) -> str:
    """Cheap staleness signal: which files exist and what each contains."""
    digest = hashlib.sha256()
    count = 0
    for collection_root in discover_collections(root):
        for p in record_files(collection_root, root):
            count += 1
            digest.update(str(p.relative_to(root)).encode("utf-8"))
            digest.update(b"\0")
            try:
                digest.update(p.read_bytes())
            except OSError:
                pass
            digest.update(b"\0")
    ignore_path = ignore_file(root)
    if ignore_path.is_file():
        # Only present files contribute, so archives without one keep their
        # existing fingerprint; editing the file forces a rebuild.
        try:
            digest.update(b"\0oldhandignore\0" + ignore_path.read_bytes())
        except OSError:
            pass
    return f"{count}:{digest.hexdigest()[:16]}"


_SKIP_RECORD_NAMES = frozenset({"README.md", "SCHEMA.md", "MEMORY_INDEX.md"})


def stat_fast_path_is_sufficient() -> bool:
    """Whether a matching stat fingerprint alone proves the archive is unchanged.

    On POSIX, `st_ctime` is the inode change time and moves on every write,
    even when a tool restores `st_mtime` and the size is unchanged. On Windows
    `st_ctime` is the creation time, so such an edit leaves every stat field
    unchanged; there the content fingerprint must still be checked.
    """
    return os.name != "nt"


def archive_stat_fingerprint(root: Path) -> str:
    """Fast staleness pre-check using os.scandir stat metadata without reading file bodies.

    Sufficient on its own only where `stat_fast_path_is_sufficient()` is true.
    """
    items: list[tuple[str, int, int, int, int]] = []
    root_str = str(root)
    root_prefix = root_str if root_str.endswith(os.sep) else root_str + os.sep
    ignore = load_ignore(root)
    for collection_root in discover_collections(root):
        mem_dir = os.path.join(str(collection_root), "memory")
        if not os.path.isdir(mem_dir):
            continue
        stack = [mem_dir]
        while stack:
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        name = entry.name
                        if entry.is_dir(follow_symlinks=True):
                            if name != "examples" and not (ignore and ignore.matches(Path(entry.path))):
                                stack.append(entry.path)
                        elif name.endswith(".md") and name not in _SKIP_RECORD_NAMES:
                            if ignore and ignore.matches(Path(entry.path)):
                                continue
                            try:
                                st = entry.stat(follow_symlinks=True)
                                rel = entry.path[len(root_prefix):] if entry.path.startswith(root_prefix) else entry.path
                                items.append((rel, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino))
                            except OSError:
                                pass
            except OSError:
                pass
    ignore_path = ignore_file(root)
    if ignore_path.is_file():
        try:
            st = ignore_path.stat()
            items.append(("\0oldhandignore", st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino))
        except OSError:
            pass
    items.sort(key=lambda x: x[0])
    digest = hashlib.sha256()
    for rel, size, mtime_ns, ctime_ns, ino in items:
        digest.update(f"{rel}\0{size}:{mtime_ns}:{ctime_ns}:{ino}\0".encode("utf-8"))
    return f"{len(items)}:{digest.hexdigest()[:16]}"


def _serialize_expires_at(value: object) -> str | None:
    if value is None or value == "":
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _insert_record_rows(con: sqlite3.Connection, r: dict, cid: str,
                        topic_ids: dict[tuple[str, str], int],
                        *, legacy_layout: bool = False) -> None:
    meta = r["meta"]
    rid = str(meta["id"])
    rel_path = r["path"].relative_to(r["collection_root"]).as_posix()
    expires = _serialize_expires_at(meta.get("expires_at"))

    con.execute(
        """INSERT INTO entries(
            id, collection_id, path, schema_version, title, entry_type,
            status, importance, scope, risk, durability, evidence,
            created_at, updated_at, expires_at, summary, body,
            content_hash, token_estimate
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            rid, cid, rel_path, int(meta.get("schema_version", 1)),
            r["title"], str(meta["type"]), str(meta["status"]),
            str(meta["importance"]), str(meta["scope"]), str(meta["risk"]),
            str(meta["durability"]), str(meta["evidence"]),
            str(meta["created_at"]), str(meta["updated_at"]), expires,
            r["summary"], r["body"], content_hash(r["text"]),
            token_estimate(r["body"]),
        ),
    )

    for topic in r["topics"]:
        key = topic.lower().strip().replace(" ", "-")
        cache_key = (cid, key)
        if cache_key not in topic_ids:
            con.execute(
                """INSERT OR IGNORE INTO topics(collection_id, topic_key, display_name)
                   VALUES (?,?,?)""",
                (cid, key, topic),
            )
            row = con.execute(
                "SELECT id FROM topics WHERE collection_id=? AND topic_key=?",
                (cid, key),
            ).fetchone()
            topic_ids[cache_key] = int(row["id"])
        con.execute(
            "INSERT OR IGNORE INTO entry_topics(entry_id, topic_id) VALUES (?,?)",
            (rid, topic_ids[cache_key]),
        )

    for anchor_path in r.get("anchors", ()):
        con.execute(
            "INSERT OR IGNORE INTO entry_anchors(entry_id, anchor_path) VALUES (?,?)",
            (rid, anchor_path),
        )

    # Identifier expansions go in the column they came from, so a name
    # in a title keeps title weight instead of being demoted to body.
    con.execute(
        "INSERT INTO entry_fts(entry_id, title, summary, body, topics) VALUES (?,?,?,?,?)",
        (rid,
         r["title"] + " " + expand_identifiers(r["title"], legacy=legacy_layout),
         r["summary"] + " " + expand_identifiers(r["summary"], legacy=legacy_layout),
         r["body"] + " " + expand_identifiers(r["body"], legacy=legacy_layout),
         " ".join(r["topics"])),
    )

    # One extra row per section, all carrying this record's id. Search
    # deduplicates by id, so these add reachability without adding
    # results: the record surfaces when any one of its findings
    # matches, instead of only when the document as a whole does.
    for heading, passage in split_sections(r["body"]):
        if legacy_layout:
            sec_title = f'{r["title"]} {heading} {expand_identifiers(heading, legacy=True)}'
            sec_summary = ""
        else:
            sec_title = ""
            sec_summary = f"{heading} {expand_identifiers(heading)}".strip()
        con.execute(
            "INSERT INTO entry_fts(entry_id, title, summary, body, topics)"
            " VALUES (?,?,?,?,?)",
            (rid,
             sec_title,
             sec_summary,
             passage + " " + expand_identifiers(passage, legacy=legacy_layout),
             " ".join(r["topics"]) + " " + SECTION_MARKER),
        )


def rebuild(root: Path, strict: bool = False, quiet: bool = False,
            profile: str | None = None) -> int:
    """Build the index from every valid record.

    Fail-open by design: one malformed record is skipped and reported, it does
    not take the rest of the archive offline. Use `validate` (or --strict) when
    a hard gate is wanted.
    """
    with archive_lock(root, "index"):
        # Refresh opted-in native links before taking the indexed snapshot. A
        # navigation conflict must not take searchable memory offline.
        from .obsidian import sync_graph
        try:
            sync_graph(root)
        except (OSError, ValueError, UnicodeError) as error:
            print(f"warning: Obsidian graph refresh failed: {error}. "
                  "Resolve it and run `oldhand obsidian` again.", file=sys.stderr)
        # Fingerprint the same source snapshot that validation is about to parse.
        # If a file changes during the build, the stored value intentionally stays
        # old so ensure_db() detects the mismatch and repairs it on the next read.
        source_fingerprint = archive_fingerprint(root)
        source_stat_fingerprint = archive_stat_fingerprint(root)
        records, errors, warnings = validate_records(root)

        resolved_profile = resolve_retrieval_profile(profile) or "default"
        is_legacy = resolved_profile == "legacy"
        tok_sig = LEGACY_TOKENIZER_SIGNATURE if is_legacy else TOKENIZER_SIGNATURE

        db = db_path(root)
        db.parent.mkdir(parents=True, exist_ok=True)
        fd, staging_name = tempfile.mkstemp(prefix=db.name + ".building.", dir=db.parent)
        os.close(fd)
        staging = Path(staging_name)

        collections = discover_collections(root)
        con = None
        try:
            con = sqlite3.connect(staging)
            con.row_factory = sqlite3.Row
            con.executescript(schema_path().read_text(encoding="utf-8"))
            if is_legacy:
                con.execute("DROP TABLE IF EXISTS entry_fts")
                con.execute(
                    """CREATE VIRTUAL TABLE entry_fts USING fts5(
                        entry_id UNINDEXED,
                        title,
                        summary,
                        body,
                        topics,
                        tokenize = 'unicode61 remove_diacritics 2'
                    )"""
                )

            multi = len(collections) > 1
            col_ids: dict[Path, str] = {}
            for collection_root in collections:
                cid = collection_id(root, collection_root)
                col_ids[collection_root] = cid
                kind = "workspace" if (multi and collection_root == root) else "repository"
                con.execute(
                    "INSERT INTO collections(id, kind, name, root_path) VALUES (?,?,?,?)",
                    (cid, kind, collection_name(root, collection_root), str(collection_root)),
                )

            topic_ids: dict[tuple[str, str], int] = {}
            for r in records:
                _insert_record_rows(con, r, col_ids[r["collection_root"]], topic_ids, legacy_layout=is_legacy)

            # Relations are inserted after every entry exists, so file ordering
            # cannot cause a spurious foreign-key failure. Targets that were skipped
            # as invalid are dropped rather than aborting the build.
            indexed_ids = {str(r["meta"]["id"]) for r in records}
            for r in records:
                rid = str(r["meta"]["id"])
                for rtype, targets in r["relations"].items():
                    if rtype not in RELATION_TYPES:
                        continue
                    for target in targets:
                        if target not in indexed_ids:
                            continue
                        con.execute(
                            """INSERT OR IGNORE INTO relations(
                                   source_entry_id, target_entry_id, relation_type)
                               VALUES (?,?,?)""",
                            (rid, target, rtype),
                        )

            # Link topic summaries where their first topic matches the topic key.
            for r in records:
                if str(r["meta"].get("type")) == "topic_summary" and r["topics"]:
                    key = r["topics"][0].lower().strip().replace(" ", "-")
                    con.execute(
                        """UPDATE topics SET summary_entry_id=?
                           WHERE collection_id=? AND topic_key=?""",
                        (str(r["meta"]["id"]), col_ids[r["collection_root"]], key),
                    )

            for key, value in (
                ("schema", "1"),
                ("index_layout", INDEX_LAYOUT_VERSION),
                ("oldhand_version", OLDHAND_VERSION),
                ("tokenizer", tok_sig),
                ("retrieval_profile", resolved_profile),
                ("skipped_count", str(len(errors))),
                ("indexed_count", str(len(records))),
                ("fingerprint", source_fingerprint),
                ("stat_fingerprint", source_stat_fingerprint),
                ("built_at", datetime.now().astimezone().replace(microsecond=0).isoformat()),
            ):
                con.execute("INSERT OR REPLACE INTO index_meta(key, value) VALUES (?,?)", (key, value))

            con.commit()
            for collection_root in collections:
                generate_index(root, con, col_ids[collection_root], collection_root)
            con.close()
            os.replace(staging, db)
        except BaseException:
            if con is not None:
                con.close()
            try:
                staging.unlink()
            except OSError:
                pass
            raise

    if not quiet:
        print(f"Rebuilt {display_path(root, db_path(root))} from {len(records)} "
              f"record(s) across {len(collections)} collection(s).")
    if errors:
        print(f"Skipped {len(errors)} invalid record(s); they are NOT searchable:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        print("Run `oldhand validate` to gate on these.", file=sys.stderr)
    if warnings and not quiet:
        for w in warnings:
            print(f"warning: {w}", file=sys.stderr)

    return 1 if (strict and errors) else 0


def generate_index(root: Path, con: sqlite3.Connection, cid: str, collection_root: Path) -> None:
    rows = con.execute(
        """SELECT id,title,entry_type,status,importance,path
           FROM entries
           WHERE collection_id=? AND status NOT IN ('superseded','deprecated')
           ORDER BY
             CASE importance WHEN 'critical' THEN 0 WHEN 'high' THEN 1
                             WHEN 'normal' THEN 2 ELSE 3 END,
             title COLLATE NOCASE""",
        (cid,),
    ).fetchall()
    topics = con.execute(
        """SELECT t.display_name, e.path AS summary_path
           FROM topics t
           LEFT JOIN entries e ON e.id=t.summary_entry_id
           WHERE t.collection_id=?
           ORDER BY t.display_name COLLATE NOCASE""",
        (cid,),
    ).fetchall()

    out = [
        "# Memory Index",
        "",
        "> Generated by `oldhand rebuild`. Do not edit manually.",
        "",
        "## Topics",
        "",
    ]
    if topics:
        for t in topics:
            if t["summary_path"]:
                out.append(f"- {t['display_name']} → `{t['summary_path']}`")
            else:
                out.append(f"- {t['display_name']}")
    else:
        out.append("- No indexed topics yet.")

    out += ["", "## Critical / High Current Knowledge", ""]
    important = [r for r in rows if r["importance"] in ("critical", "high")]
    if important:
        for r in important:
            out.append(f"- **{r['importance'].upper()}** - {r['title']} → `{r['path']}` (`{r['id']}`)")
    else:
        out.append("- No critical or high-priority records yet.")

    out += [
        "",
        "## Retrieval",
        "",
        "Search first; read full records selectively:",
        "",
        "```bash",
        'python tools/oldhand/oldhand.py search "<query>"',
        "python tools/oldhand/oldhand.py show <record-id>",
        "```",
        "",
    ]
    (collection_root / "memory" / "MEMORY_INDEX.md").write_text(
        "\n".join(out), encoding="utf-8", newline="\n")


def _try_incremental_sync(root: Path, con: sqlite3.Connection, source_fingerprint: str,
                          *, profile: str = "default") -> bool:
    """Apply delta updates to an existing healthy index when safe; return False to rebuild."""
    if (root / "_topics" / ".oldhand.json").exists():
        return False
    if read_meta(con, "skipped_count", "0") not in ("", "0"):
        return False
    try:
        with archive_lock(root, "index"):
            collections = discover_collections(root)
            col_ids = {c: collection_id(root, c) for c in collections}
            expected_cols = {(cid, str(c)) for c, cid in col_ids.items()}
            existing_cols = {
                (str(row["id"]), str(row["root_path"]))
                for row in con.execute("SELECT id, root_path FROM collections").fetchall()
            }
            if existing_cols != expected_cols:
                return False

            # Refresh the snapshot inside the lock so concurrent edits cannot be missed.
            fresh_fingerprint = archive_fingerprint(root)
            fresh_stat_fingerprint = archive_stat_fingerprint(root)
            records, errors, _warnings = validate_records(root)
            if errors:
                return False

            existing = {
                str(row["id"]): (str(row["collection_id"]), str(row["path"]), str(row["content_hash"]))
                for row in con.execute("SELECT id, collection_id, path, content_hash FROM entries").fetchall()
            }
            incoming: dict[str, tuple[str, str, str, dict]] = {}
            for r in records:
                rid = str(r["meta"]["id"])
                cid = col_ids[r["collection_root"]]
                rel_path = r["path"].relative_to(r["collection_root"]).as_posix()
                incoming[rid] = (cid, rel_path, content_hash(r["text"]), r)

            deleted_ids = set(existing) - set(incoming)
            changed_ids = {
                rid for rid, (cid, rel_path, chash, _r) in incoming.items()
                if existing.get(rid) != (cid, rel_path, chash)
            }
            removed_or_changed = deleted_ids | changed_ids

            if not removed_or_changed:
                con.execute("INSERT OR REPLACE INTO index_meta(key, value) VALUES (?,?)",
                            ("fingerprint", fresh_fingerprint))
                con.execute("INSERT OR REPLACE INTO index_meta(key, value) VALUES (?,?)",
                            ("built_at", datetime.now().astimezone().replace(microsecond=0).isoformat()))
                con.commit()
                return True

            affected_cids = {existing[rid][0] for rid in deleted_ids if rid in existing}
            affected_cids.update(incoming[rid][0] for rid in changed_ids)
            affected_cids.update(existing[rid][0] for rid in changed_ids if rid in existing)

            if con.in_transaction:
                con.commit()
            con.execute("BEGIN IMMEDIATE")
            for rid in removed_or_changed:
                con.execute("DELETE FROM entry_fts WHERE entry_id=?", (rid,))
                con.execute("DELETE FROM entries WHERE id=?", (rid,))

            topic_ids = {
                (str(row["collection_id"]), str(row["topic_key"])): int(row["id"])
                for row in con.execute("SELECT id, collection_id, topic_key FROM topics").fetchall()
            }
            for rid in changed_ids:
                cid, _rel_path, _chash, r = incoming[rid]
                _insert_record_rows(con, r, cid, topic_ids, legacy_layout=(profile == "legacy"))

            indexed_ids = set(incoming)
            for rid, (_cid, _rel_path, _chash, r) in incoming.items():
                for rtype, targets in r["relations"].items():
                    if rtype not in RELATION_TYPES:
                        continue
                    for target in targets:
                        if target not in indexed_ids:
                            continue
                        if rid in changed_ids or target in changed_ids:
                            con.execute(
                                """INSERT OR IGNORE INTO relations(
                                       source_entry_id, target_entry_id, relation_type)
                                   VALUES (?,?,?)""",
                                (rid, target, rtype),
                            )

            con.execute("UPDATE topics SET summary_entry_id = NULL")
            for r in records:
                if str(r["meta"].get("type")) == "topic_summary" and r["topics"]:
                    key = r["topics"][0].lower().strip().replace(" ", "-")
                    con.execute(
                        """UPDATE topics SET summary_entry_id=?
                           WHERE collection_id=? AND topic_key=?""",
                        (str(r["meta"]["id"]), col_ids[r["collection_root"]], key),
                    )
            con.execute("DELETE FROM topics WHERE id NOT IN (SELECT DISTINCT topic_id FROM entry_topics)")

            for key, value in (
                ("indexed_count", str(len(records))),
                ("fingerprint", fresh_fingerprint),
                ("stat_fingerprint", fresh_stat_fingerprint),
                ("built_at", datetime.now().astimezone().replace(microsecond=0).isoformat()),
            ):
                con.execute("INSERT OR REPLACE INTO index_meta(key, value) VALUES (?,?)", (key, value))
            con.commit()

            for collection_root, cid in col_ids.items():
                if cid in affected_cids:
                    generate_index(root, con, cid, collection_root)
            return True
    except Exception:
        try:
            con.rollback()
        except sqlite3.Error:
            pass
        return False


def ensure_db(root: Path, profile: str | None = None) -> sqlite3.Connection:
    """Open the index, building it if absent or stale.

    A validation problem never reaches the caller as a failure: rebuild skips
    the offending record and the remaining archive stays queryable.

    Staleness triggers an incremental sync when safe or a full rebuild rather
    than a warning. A stale index answers "No matching record", which reads
    exactly like "this knowledge does not exist" - the one wrong answer a
    memory system must never give.
    """
    requested_profile = resolve_retrieval_profile(profile, default_if_unset=None)
    if not db_path(root).exists():
        resolved_profile = requested_profile or "default"
        if resolved_profile == "default":
            rebuild(root, strict=False, quiet=True)
        else:
            rebuild(root, strict=False, quiet=True, profile=resolved_profile)
        return connect(root)

    con = connect(root)
    stored = read_meta(con, "fingerprint")
    stored_stat = read_meta(con, "stat_fingerprint")
    schema = read_meta(con, "schema")
    built_by = read_meta(con, "oldhand_version") or read_meta(con, "lore_version")
    tokenizer = read_meta(con, "tokenizer")
    stored_profile = read_meta(con, "retrieval_profile", "default")
    if stored_profile not in RETRIEVAL_PROFILES:
        stored_profile = "default"
    resolved_profile = requested_profile or stored_profile
    expected_tokenizer = (
        LEGACY_TOKENIZER_SIGNATURE if resolved_profile == "legacy" else TOKENIZER_SIGNATURE
    )
    index_layout = read_meta(con, "index_layout")
    has_anchors_table = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='entry_anchors'"
    ).fetchone() is not None
    if (
        schema != "1"
        or built_by != OLDHAND_VERSION
        or tokenizer != expected_tokenizer
        or stored_profile != resolved_profile
        or index_layout != INDEX_LAYOUT_VERSION
        or not has_anchors_table
        or not stored
    ):
        con.close()
        if built_by and built_by != OLDHAND_VERSION:
            print(f"note: index was built by oldhand {built_by}; reindexing.",
                  file=sys.stderr)
        elif stored_profile != resolved_profile:
            print(f"note: switching retrieval profile ({stored_profile} -> {resolved_profile}); reindexing.",
                  file=sys.stderr)
        if resolved_profile == "default":
            rebuild(root, strict=False, quiet=True)
        else:
            rebuild(root, strict=False, quiet=True, profile=resolved_profile)
        return connect(root)
    if (stored_stat and stat_fast_path_is_sufficient()
            and stored_stat == archive_stat_fingerprint(root)):
        return con
    current = archive_fingerprint(root)
    if stored != current:
        if _try_incremental_sync(root, con, current, profile=resolved_profile):
            return con
        con.close()
        print("note: memory Markdown changed since the last build; reindexing.",
              file=sys.stderr)
        if resolved_profile == "default":
            rebuild(root, strict=False, quiet=True)
        else:
            rebuild(root, strict=False, quiet=True, profile=resolved_profile)
        return connect(root)
    # Stat metadata drifted without content change (e.g. touch); refresh stat_fingerprint.
    try:
        con.execute(
            "INSERT OR REPLACE INTO index_meta(key, value) VALUES (?,?)",
            ("stat_fingerprint", archive_stat_fingerprint(root)),
        )
        con.commit()
    except sqlite3.Error:
        pass
    return con


def read_meta(con: sqlite3.Connection, key: str, default: str = "") -> str:
    try:
        row = con.execute("SELECT value FROM index_meta WHERE key=?", (key,)).fetchone()
    except sqlite3.Error:
        return default
    return str(row["value"]) if row else default


def new_event_id() -> str:
    """Return a unique local identifier for a retrieval event."""
    return f"ev-{uuid.uuid4().hex[:12]}"


def find_recent_search_event(
    root: Path,
    record_id: str,
    max_age_seconds: int = ATTRIBUTION_WINDOW_SECONDS,
) -> str | None:
    """Return the latest recent search event id that surfaced `record_id`, if any."""
    path = root / ".oldhand" / "retrieval.jsonl"
    if not path.exists():
        return None
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    now = datetime.now().astimezone()
    for line in reversed(lines):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        if rec.get("action") != "search":
            continue
        eid = rec.get("event_id")
        returned = rec.get("returned")
        at = rec.get("at")
        if (
            not isinstance(eid, str)
            or not eid
            or not isinstance(returned, list)
            or record_id not in returned
            or not isinstance(at, str)
        ):
            continue
        normalized = at[:-1] + "+00:00" if at.endswith("Z") else at
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            continue
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            continue
        delta = (now - parsed).total_seconds()
        if -60 <= delta <= max_age_seconds:
            return eid
    return None


def log_retrieval(
    root: Path,
    action: str,
    query: str,
    returned: list[str],
    *,
    event_id: str | None = None,
    output_tokens: int | None = None,
    budget: int | None = None,
    truncated: bool = False,
    partial: bool = False,
    from_event_id: str | None = None,
    linked: list[str] | None = None,
) -> str | None:
    """Append one line per retrieval to .oldhand/retrieval.jsonl.

    Without this there is no way to answer the questions the migration plan
    says to measure: which records are ever returned, which returned records
    are ever opened, and how often a search finds nothing. An archive's
    characteristic failure is accumulating records nothing ever retrieves, and
    that failure is invisible unless retrieval is recorded.

    Local, derived, gitignored with the rest of `.oldhand/`, and never allowed
    to break a search: any failure here is silently ignored.
    """
    eid = event_id or new_event_id()
    try:
        line = json.dumps({
            "schema": 2,
            "event_id": eid,
            "at": datetime.now().astimezone().replace(microsecond=0).isoformat(),
            "action": action,
            "query": query,
            "returned": returned,
            "output_tokens": output_tokens,
            "budget": budget,
            "truncated": bool(truncated),
            "partial": bool(partial),
            "from_event_id": from_event_id,
            # Kept apart from `returned`: these were tied to a result, not found.
            **({"linked": linked} if linked else {}),
        }, ensure_ascii=False)
        path = root / ".oldhand" / "retrieval.jsonl"
        with archive_lock(root, "retrieval"):
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line + chr(10))
        return eid
    except OSError:
        return None


def warn_index_state(root: Path, con: sqlite3.Connection) -> None:
    """Fail-open must not mean fail-silent: say what is missing from the index.

    Staleness is handled by `ensure_db`, which reindexes rather than warning.
    What remains reportable is the records that are present on disk but could
    not be indexed, since a query will never return them.
    """
    skipped = read_meta(con, "skipped_count", "0")
    if skipped not in ("", "0"):
        print(
            f"note: {skipped} record(s) were excluded from this index because they are "
            f"invalid. Run `oldhand validate` to see them.",
            file=sys.stderr,
        )
