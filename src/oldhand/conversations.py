"""Oldhand: private opt-in conversation archive, active state, checkpoints, and erasure."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import threading
import time
from typing import Any, Iterator

if os.name == "nt":
    import msvcrt
else:
    import fcntl


DEFAULT_RETENTION_DAYS = 30
CONV_SCHEMA_VERSION = 1

_LOCK_GUARD = threading.Lock()
_THREAD_RLOCKS: dict[Path, threading.RLock] = {}
_ACTIVE_LOCKS: dict[tuple[Path, int], list[Any]] = {}

_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{12,}"), "Bearer [REDACTED_TOKEN]"),
    (re.compile(r"\b(sk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_\-]{12,})\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(AIza[0-9A-Za-z_\-]{20,})\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\b(AKIA[0-9A-Z]{16})\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{16,})\b"), "[REDACTED_GITHUB_TOKEN]"),
    (
        re.compile(
            r"(?i)\b(password|passwd|secret|api_key|apikey|access_token|auth_token)\s*([:=])\s*(['\"]?)([^\s'\"]{6,})\3"
        ),
        r"\1\2\3[REDACTED]\3",
    ),
]


class ConversationError(Exception):
    """Base error with machine-readable error_code."""

    error_code = "conversation_error"

    def __init__(self, message: str, *, error_code: str | None = None) -> None:
        super().__init__(message)
        if error_code:
            self.error_code = error_code


class ConsentRequiredError(ConversationError):
    error_code = "consent_required"


class AccessDeniedError(ConversationError):
    error_code = "access_denied"


class StaleRevisionError(ConversationError):
    error_code = "stale_revision"


class NotFoundError(ConversationError):
    error_code = "not_found"


class CorruptedStoreError(ConversationError):
    error_code = "corrupted_store"


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().isoformat()


def _ensure_dir_0700(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass


def _ensure_file_0600(path: Path) -> None:
    if os.name != "nt" and path.exists():
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def resolve_conv_store_dir(store_dir: Path | str | None = None) -> Path:
    """Return private conversation store directory outside tracked repo content."""
    if store_dir is not None:
        base = Path(store_dir).expanduser().resolve()
    else:
        env = os.environ.get("OLDHAND_CONVERSATIONS_DIR", "").strip()
        if env:
            base = Path(env).expanduser().resolve()
        else:
            base = (Path.home() / ".local" / "share" / "oldhand" / "conversations").resolve()
    _ensure_dir_0700(base)
    _ensure_dir_0700(base / "events")
    return base


@contextmanager
def _store_lock(store_dir: Path) -> Iterator[None]:
    _ensure_dir_0700(store_dir)
    lock_path = (store_dir / "store.lock").resolve()
    with _LOCK_GUARD:
        rlock = _THREAD_RLOCKS.get(lock_path)
        if rlock is None:
            rlock = threading.RLock()
            _THREAD_RLOCKS[lock_path] = rlock
    rlock.acquire()
    key = (lock_path, threading.get_ident())
    try:
        entry = _ACTIVE_LOCKS.get(key)
        if entry is not None:
            entry[1] += 1
        else:
            fh = lock_path.open("a+b")
            _ensure_file_0600(lock_path)
            try:
                if os.name == "nt":
                    fh.seek(0, os.SEEK_END)
                    if fh.tell() == 0:
                        fh.write(b"\0")
                        fh.flush()
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                else:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            except BaseException:
                fh.close()
                raise
            _ACTIVE_LOCKS[key] = [fh, 1]
        yield
    finally:
        try:
            entry = _ACTIVE_LOCKS.get(key)
            if entry is not None:
                entry[1] -= 1
                if entry[1] <= 0:
                    fh = entry[0]
                    _ACTIVE_LOCKS.pop(key, None)
                    try:
                        if os.name == "nt":
                            fh.seek(0)
                            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                        else:
                            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                    finally:
                        fh.close()
        finally:
            rlock.release()


def _connect_sqlite(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    _ensure_file_0600(db_path)
    return conn


def _init_meta_db(store_dir: Path) -> sqlite3.Connection:
    db_path = store_dir / "meta.db"
    conn = _connect_sqlite(db_path)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS scopes (
            scope_id TEXT PRIMARY KEY,
            principal TEXT NOT NULL,
            workspace_root TEXT NOT NULL,
            branch TEXT NOT NULL,
            capture_enabled INTEGER NOT NULL DEFAULT 0,
            allowed_destinations_json TEXT NOT NULL DEFAULT '[]',
            exclusions_json TEXT NOT NULL DEFAULT '[]',
            retention_days INTEGER NOT NULL DEFAULT 30,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS conversations (
            conv_id TEXT PRIMARY KEY,
            scope_id TEXT NOT NULL REFERENCES scopes(scope_id) ON DELETE CASCADE,
            title TEXT NOT NULL DEFAULT '',
            parent_conv_id TEXT,
            fork_event_id TEXT,
            revision INTEGER NOT NULL DEFAULT 0,
            pinned INTEGER NOT NULL DEFAULT 0,
            retention_days INTEGER NOT NULL DEFAULT 30,
            created_at TEXT NOT NULL,
            last_activity_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS physical_sessions (
            session_id TEXT PRIMARY KEY,
            conv_id TEXT NOT NULL REFERENCES conversations(conv_id) ON DELETE CASCADE,
            scope_id TEXT NOT NULL REFERENCES scopes(scope_id) ON DELETE CASCADE,
            host TEXT NOT NULL,
            host_version TEXT NOT NULL DEFAULT '',
            native_session_id TEXT NOT NULL DEFAULT '',
            adapter_version TEXT NOT NULL DEFAULT '1',
            continuation_parent TEXT,
            source_cursor TEXT NOT NULL DEFAULT '',
            last_ack_event_id TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS event_refs (
            event_id TEXT PRIMARY KEY,
            conv_id TEXT NOT NULL REFERENCES conversations(conv_id) ON DELETE CASCADE,
            scope_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            host TEXT NOT NULL,
            native_session_id TEXT NOT NULL,
            source_event_key TEXT NOT NULL,
            seq INTEGER NOT NULL,
            ts_utc TEXT NOT NULL,
            speaker TEXT NOT NULL,
            kind TEXT NOT NULL,
            capture_status TEXT NOT NULL DEFAULT 'retained',
            content_sha256 TEXT NOT NULL,
            UNIQUE(scope_id, host, native_session_id, source_event_key)
        );

        CREATE TABLE IF NOT EXISTS coverage_gaps (
            gap_id TEXT PRIMARY KEY,
            conv_id TEXT NOT NULL REFERENCES conversations(conv_id) ON DELETE CASCADE,
            scope_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            after_seq INTEGER NOT NULL,
            before_seq INTEGER NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS active_items (
            item_id TEXT PRIMARY KEY,
            conv_id TEXT NOT NULL REFERENCES conversations(conv_id) ON DELETE CASCADE,
            scope_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            original_wording TEXT NOT NULL,
            source_event_id TEXT NOT NULL,
            authority TEXT NOT NULL DEFAULT 'user',
            status TEXT NOT NULL DEFAULT 'active',
            replaced_by_item_id TEXT,
            resolution_event_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS checkpoints (
            checkpoint_id TEXT PRIMARY KEY,
            conv_id TEXT NOT NULL REFERENCES conversations(conv_id) ON DELETE CASCADE,
            scope_id TEXT NOT NULL,
            last_seq INTEGER NOT NULL,
            payload_json TEXT NOT NULL,
            integrity_sha256 TEXT NOT NULL,
            destination_ack TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS receipts (
            receipt_id TEXT PRIMARY KEY,
            conv_id TEXT NOT NULL,
            scope_id TEXT NOT NULL,
            mode TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS tombstones (
            tombstone_id TEXT PRIMARY KEY,
            scope_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            digest TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(scope_id, kind, digest)
        );
        """
    )
    conn.commit()
    return conn


def _init_index_db(store_dir: Path) -> sqlite3.Connection:
    db_path = store_dir / "index.db"
    conn = _connect_sqlite(db_path)
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(
            event_id UNINDEXED,
            conv_id UNINDEXED,
            scope_id UNINDEXED,
            seq UNINDEXED,
            ts_utc UNINDEXED,
            speaker UNINDEXED,
            kind UNINDEXED,
            content
        )
        """
    )
    conn.commit()
    return conn


def redact_secrets(text: str, extra_patterns: list[str] | None = None) -> tuple[str, int]:
    """Scrub credentials/tokens before persisting or indexing text."""
    if not text:
        return text, 0
    cleaned = text
    total = 0
    for pattern, repl in _SECRET_PATTERNS:
        cleaned, n = pattern.subn(repl, cleaned)
        total += n
    for raw_pat in extra_patterns or []:
        if not raw_pat:
            continue
        cleaned, n = re.subn(re.escape(raw_pat), "[REDACTED_EXCLUSION]", cleaned)
        total += n
    return cleaned, total


def _detect_git_branch(root: Path) -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=2,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        pass
    return "default"


def resolve_scope_identity(
    root: Path | str,
    *,
    principal: str | None = None,
    branch: str | None = None,
) -> dict[str, str]:
    """Compute a deterministic scope identity from principal, resolved root, and branch/worktree."""
    resolved_root = str(Path(root).resolve())
    user = principal or getpass.getuser()
    br = branch if branch is not None else _detect_git_branch(Path(resolved_root))
    raw = f"{user}\0{resolved_root}\0{br}".encode("utf-8")
    scope_id = "scp_" + hashlib.sha256(raw).hexdigest()[:16]
    return {
        "scope_id": scope_id,
        "principal": user,
        "workspace_root": resolved_root,
        "branch": br,
    }


def _row_to_scope(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "scope_id": row["scope_id"],
        "principal": row["principal"],
        "workspace_root": row["workspace_root"],
        "branch": row["branch"],
        "capture_enabled": bool(row["capture_enabled"]),
        "allowed_destinations": json.loads(row["allowed_destinations_json"]),
        "exclusions": json.loads(row["exclusions_json"]),
        "retention_days": int(row["retention_days"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def get_or_register_scope(
    root: Path | str,
    *,
    principal: str | None = None,
    branch: str | None = None,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Return existing scope or register a disabled-by-default scope."""
    sdir = resolve_conv_store_dir(store_dir)
    ident = resolve_scope_identity(root, principal=principal, branch=branch)
    with _store_lock(sdir):
        conn = _init_meta_db(sdir)
        try:
            row = conn.execute(
                "SELECT * FROM scopes WHERE scope_id = ?", (ident["scope_id"],)
            ).fetchone()
            if row is not None:
                return _row_to_scope(row)
            now = _now_iso()
            conn.execute(
                """
                INSERT INTO scopes (
                    scope_id, principal, workspace_root, branch, capture_enabled,
                    allowed_destinations_json, exclusions_json, retention_days,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, 0, '[]', '[]', ?, ?, ?)
                """,
                (
                    ident["scope_id"],
                    ident["principal"],
                    ident["workspace_root"],
                    ident["branch"],
                    DEFAULT_RETENTION_DAYS,
                    now,
                    now,
                ),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM scopes WHERE scope_id = ?", (ident["scope_id"],)
            ).fetchone()
            return _row_to_scope(row)
        finally:
            conn.close()


def get_scope_by_id(scope_id: str, *, store_dir: Path | str | None = None) -> dict[str, Any]:
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        conn = _init_meta_db(sdir)
        try:
            row = conn.execute("SELECT * FROM scopes WHERE scope_id = ?", (scope_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Scope not found: {scope_id}")
            return _row_to_scope(row)
        finally:
            conn.close()


def set_consent(
    root: Path | str,
    *,
    enabled: bool,
    allowed_destinations: list[str] | None = None,
    retention_days: int | None = None,
    exclusions: list[str] | None = None,
    principal: str | None = None,
    branch: str | None = None,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Explicitly opt in or pause capture for a scope."""
    sdir = resolve_conv_store_dir(store_dir)
    scope = get_or_register_scope(root, principal=principal, branch=branch, store_dir=sdir)
    dests = sorted(set(allowed_destinations)) if allowed_destinations is not None else scope["allowed_destinations"]
    excl = list(exclusions) if exclusions is not None else scope["exclusions"]
    ret = int(retention_days) if retention_days is not None else scope["retention_days"]
    now = _now_iso()
    with _store_lock(sdir):
        conn = _init_meta_db(sdir)
        try:
            conn.execute(
                """
                UPDATE scopes
                SET capture_enabled = ?, allowed_destinations_json = ?,
                    exclusions_json = ?, retention_days = ?, updated_at = ?
                WHERE scope_id = ?
                """,
                (1 if enabled else 0, json.dumps(dests), json.dumps(excl), ret, now, scope["scope_id"]),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM scopes WHERE scope_id = ?", (scope["scope_id"],)).fetchone()
            return _row_to_scope(row)
        finally:
            conn.close()


def authorize_destination(
    scope_id: str, dest_host: str, *, store_dir: Path | str | None = None
) -> dict[str, Any]:
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        conn = _init_meta_db(sdir)
        try:
            row = conn.execute("SELECT * FROM scopes WHERE scope_id = ?", (scope_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Scope not found: {scope_id}")
            scope = _row_to_scope(row)
            dests = sorted(set(scope["allowed_destinations"]) | {dest_host})
            conn.execute(
                "UPDATE scopes SET allowed_destinations_json = ?, updated_at = ? WHERE scope_id = ?",
                (json.dumps(dests), _now_iso(), scope_id),
            )
            conn.commit()
            return _row_to_scope(conn.execute("SELECT * FROM scopes WHERE scope_id = ?", (scope_id,)).fetchone())
        finally:
            conn.close()


def revoke_destination(
    scope_id: str, dest_host: str, *, store_dir: Path | str | None = None
) -> dict[str, Any]:
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        conn = _init_meta_db(sdir)
        try:
            row = conn.execute("SELECT * FROM scopes WHERE scope_id = ?", (scope_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Scope not found: {scope_id}")
            scope = _row_to_scope(row)
            dests = sorted(d for d in scope["allowed_destinations"] if d != dest_host)
            conn.execute(
                "UPDATE scopes SET allowed_destinations_json = ?, updated_at = ? WHERE scope_id = ?",
                (json.dumps(dests), _now_iso(), scope_id),
            )
            conn.commit()
            return _row_to_scope(conn.execute("SELECT * FROM scopes WHERE scope_id = ?", (scope_id,)).fetchone())
        finally:
            conn.close()


def _new_id(prefix: str, seed: str) -> str:
    digest = hashlib.sha256(f"{seed}\0{time.time_ns()}\0{os.urandom(8).hex()}".encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}"


def create_conversation(
    scope_id: str,
    *,
    title: str = "",
    parent_conv_id: str | None = None,
    fork_event_id: str | None = None,
    pinned: bool = False,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        conn = _init_meta_db(sdir)
        try:
            srow = conn.execute("SELECT * FROM scopes WHERE scope_id = ?", (scope_id,)).fetchone()
            if srow is None:
                raise NotFoundError(f"Scope not found: {scope_id}")
            if not srow["capture_enabled"]:
                raise ConsentRequiredError(f"Capture is disabled for scope {scope_id}; opt in first.")
            conv_id = _new_id("conv", scope_id + title)
            now = _now_iso()
            conn.execute(
                """
                INSERT INTO conversations (
                    conv_id, scope_id, title, parent_conv_id, fork_event_id,
                    revision, pinned, retention_days, created_at, last_activity_at
                ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                """,
                (conv_id, scope_id, title, parent_conv_id, fork_event_id, 1 if pinned else 0, srow["retention_days"], now, now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM conversations WHERE conv_id = ?", (conv_id,)).fetchone()
            return dict(row)
        finally:
            conn.close()


def fork_conversation(
    parent_conv_id: str,
    fork_event_id: str,
    *,
    title: str = "",
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Create a child conversation retaining parent ancestry without mutating parent."""
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        conn = _init_meta_db(sdir)
        try:
            prow = conn.execute("SELECT * FROM conversations WHERE conv_id = ?", (parent_conv_id,)).fetchone()
            if prow is None:
                raise NotFoundError(f"Parent conversation not found: {parent_conv_id}")
            erow = conn.execute(
                "SELECT * FROM event_refs WHERE event_id = ? AND conv_id = ?",
                (fork_event_id, parent_conv_id),
            ).fetchone()
            if erow is None:
                raise NotFoundError(f"Fork event {fork_event_id} not in {parent_conv_id}")
        finally:
            conn.close()
    return create_conversation(
        prow["scope_id"],
        title=title or f"Fork of {prow['title'] or parent_conv_id}",
        parent_conv_id=parent_conv_id,
        fork_event_id=fork_event_id,
        store_dir=sdir,
    )


def start_physical_session(
    conv_id: str,
    *,
    host: str,
    host_version: str = "",
    native_session_id: str = "",
    adapter_version: str = "1",
    continuation_parent: str | None = None,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        conn = _init_meta_db(sdir)
        try:
            crow = conn.execute("SELECT * FROM conversations WHERE conv_id = ?", (conv_id,)).fetchone()
            if crow is None:
                raise NotFoundError(f"Conversation not found: {conv_id}")
            srow = conn.execute("SELECT * FROM scopes WHERE scope_id = ?", (crow["scope_id"],)).fetchone()
            if not srow["capture_enabled"]:
                raise ConsentRequiredError(f"Capture is disabled for scope {crow['scope_id']}")
            sid = _new_id("sess", f"{conv_id}:{host}:{native_session_id}")
            now = _now_iso()
            conn.execute(
                """
                INSERT INTO physical_sessions (
                    session_id, conv_id, scope_id, host, host_version, native_session_id,
                    adapter_version, continuation_parent, source_cursor, last_ack_event_id,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', '', ?, ?)
                """,
                (sid, conv_id, crow["scope_id"], host, host_version, native_session_id, adapter_version, continuation_parent, now, now),
            )
            conn.commit()
            return dict(conn.execute("SELECT * FROM physical_sessions WHERE session_id = ?", (sid,)).fetchone())
        finally:
            conn.close()


def _content_hash(scope_id: str, text: str) -> str:
    return hashlib.sha256(f"{scope_id}\0{text}".encode("utf-8")).hexdigest()


def _source_key_hash(scope_id: str, host: str, native_session_id: str, source_event_key: str) -> str:
    return hashlib.sha256(f"{scope_id}\0{host}\0{native_session_id}\0{source_event_key}".encode("utf-8")).hexdigest()


def _read_jsonl_events(jsonl_path: Path) -> tuple[list[dict[str, Any]], int]:
    """Read valid JSONL event lines; return (events, truncated_trailing_bytes)."""
    if not jsonl_path.exists():
        return [], 0
    events: list[dict[str, Any]] = []
    truncated = 0
    raw_lines = jsonl_path.read_bytes().splitlines(keepends=True)
    for idx, raw_line in enumerate(raw_lines):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped.decode("utf-8"))
            if isinstance(obj, dict):
                events.append(obj)
        except (UnicodeDecodeError, json.JSONDecodeError):
            if idx == len(raw_lines) - 1:
                truncated = len(raw_line)
            else:
                raise CorruptedStoreError(f"Corrupted JSONL line {idx + 1} in {jsonl_path.name}")
    return events, truncated


def _append_jsonl_atomic(jsonl_path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    # If a prior crash left a partial trailing line without newline, quarantine it first.
    if jsonl_path.exists():
        _, truncated = _read_jsonl_events(jsonl_path)
        if truncated > 0:
            data = jsonl_path.read_bytes()
            jsonl_path.write_bytes(data[:-truncated])
    with jsonl_path.open("a", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    _ensure_file_0600(jsonl_path)


def ingest_events_batch(
    session_id: str,
    events: list[dict[str, Any]],
    *,
    new_cursor: str | None = None,
    expected_revision: int | None = None,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Atomically redact, deduplicate, persist, and index a batch of events."""
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        idx = _init_index_db(sdir)
        try:
            sess = meta.execute("SELECT * FROM physical_sessions WHERE session_id = ?", (session_id,)).fetchone()
            if sess is None:
                raise NotFoundError(f"Physical session not found: {session_id}")
            conv = meta.execute("SELECT * FROM conversations WHERE conv_id = ?", (sess["conv_id"],)).fetchone()
            scope = meta.execute("SELECT * FROM scopes WHERE scope_id = ?", (sess["scope_id"],)).fetchone()
            if not scope["capture_enabled"]:
                raise ConsentRequiredError(f"Capture is disabled for scope {scope['scope_id']}")
            if expected_revision is not None and int(conv["revision"]) != int(expected_revision):
                raise StaleRevisionError(
                    f"Expected revision {expected_revision}, actual {conv['revision']} for {conv['conv_id']}"
                )

            exclusions = json.loads(scope["exclusions_json"])
            max_seq_row = meta.execute(
                "SELECT COALESCE(MAX(seq), 0) AS m FROM event_refs WHERE conv_id = ?", (conv["conv_id"],)
            ).fetchone()
            next_seq = int(max_seq_row["m"]) + 1

            inserted: list[dict[str, Any]] = []
            skipped_duplicates = 0
            skipped_tombstoned = 0
            redacted_total = 0

            for ev in events:
                src_key = str(ev.get("source_event_key") or ev.get("event_id") or "")
                if not src_key:
                    src_key = _new_id("src", json.dumps(ev, sort_keys=True))
                sk_hash = _source_key_hash(scope["scope_id"], sess["host"], sess["native_session_id"], src_key)
                raw_content = str(ev.get("content") or "")
                cleaned_content, rcount = redact_secrets(raw_content, extra_patterns=exclusions)
                redacted_total += rcount
                c_hash = _content_hash(scope["scope_id"], cleaned_content)

                tomb = meta.execute(
                    "SELECT 1 FROM tombstones WHERE scope_id = ? AND ((kind = 'source_key' AND digest = ?) OR (kind = 'content' AND digest = ?))",
                    (scope["scope_id"], sk_hash, c_hash),
                ).fetchone()
                if tomb is not None:
                    skipped_tombstoned += 1
                    continue

                dup = meta.execute(
                    "SELECT 1 FROM event_refs WHERE scope_id = ? AND host = ? AND native_session_id = ? AND source_event_key = ?",
                    (scope["scope_id"], sess["host"], sess["native_session_id"], src_key),
                ).fetchone()
                if dup is not None:
                    skipped_duplicates += 1
                    continue

                seq = int(ev.get("seq")) if ev.get("seq") is not None else next_seq
                if seq >= next_seq:
                    next_seq = seq + 1
                event_id = str(ev.get("event_id") or _new_id("evt", f"{conv['conv_id']}:{seq}:{src_key}"))
                ts_utc = str(ev.get("ts_utc") or _now_iso())
                speaker = str(ev.get("speaker") or "user")
                kind = str(ev.get("kind") or "message")
                status = "redacted" if rcount > 0 else str(ev.get("capture_status") or "retained")

                record = {
                    "schema_version": CONV_SCHEMA_VERSION,
                    "event_id": event_id,
                    "conv_id": conv["conv_id"],
                    "scope_id": scope["scope_id"],
                    "session_id": session_id,
                    "host": sess["host"],
                    "native_session_id": sess["native_session_id"],
                    "source_event_key": src_key,
                    "seq": seq,
                    "ts_utc": ts_utc,
                    "speaker": speaker,
                    "kind": kind,
                    "parent_event_id": ev.get("parent_event_id"),
                    "tool_pair_id": ev.get("tool_pair_id"),
                    "usage": ev.get("usage"),
                    "capture_status": status,
                    "content": cleaned_content,
                }
                inserted.append(record)

            jsonl_path = sdir / "events" / f"{conv['conv_id']}.jsonl"
            _append_jsonl_atomic(jsonl_path, inserted)

            now = _now_iso()
            for rec in inserted:
                c_hash = _content_hash(rec["scope_id"], rec["content"])
                meta.execute(
                    """
                    INSERT INTO event_refs (
                        event_id, conv_id, scope_id, session_id, host, native_session_id,
                        source_event_key, seq, ts_utc, speaker, kind, capture_status, content_sha256
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rec["event_id"], rec["conv_id"], rec["scope_id"], rec["session_id"],
                        rec["host"], rec["native_session_id"], rec["source_event_key"],
                        rec["seq"], rec["ts_utc"], rec["speaker"], rec["kind"],
                        rec["capture_status"], c_hash,
                    ),
                )
                idx.execute(
                    """
                    INSERT INTO events_fts (
                        event_id, conv_id, scope_id, seq, ts_utc, speaker, kind, content
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rec["event_id"], rec["conv_id"], rec["scope_id"],
                        rec["seq"], rec["ts_utc"], rec["speaker"], rec["kind"], rec["content"],
                    ),
                )

            new_rev = int(conv["revision"]) + (1 if inserted else 0)
            meta.execute(
                "UPDATE conversations SET revision = ?, last_activity_at = ? WHERE conv_id = ?",
                (new_rev, now, conv["conv_id"]),
            )
            cursor_val = new_cursor if new_cursor is not None else sess["source_cursor"]
            last_evt = inserted[-1]["event_id"] if inserted else sess["last_ack_event_id"]
            meta.execute(
                "UPDATE physical_sessions SET source_cursor = ?, last_ack_event_id = ?, updated_at = ? WHERE session_id = ?",
                (cursor_val, last_evt, now, session_id),
            )
            meta.commit()
            idx.commit()
            return {
                "conv_id": conv["conv_id"],
                "session_id": session_id,
                "revision": new_rev,
                "inserted_count": len(inserted),
                "inserted_event_ids": [r["event_id"] for r in inserted],
                "skipped_duplicates": skipped_duplicates,
                "skipped_tombstoned": skipped_tombstoned,
                "redacted_secrets": redacted_total,
                "source_cursor": cursor_val,
            }
        finally:
            idx.close()
            meta.close()


def append_event(
    session_id: str,
    *,
    speaker: str,
    content: str,
    kind: str = "message",
    source_event_key: str | None = None,
    ts_utc: str | None = None,
    seq: int | None = None,
    parent_event_id: str | None = None,
    tool_pair_id: str | None = None,
    usage: dict[str, Any] | None = None,
    expected_revision: int | None = None,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    return ingest_events_batch(
        session_id,
        [
            {
                "speaker": speaker,
                "content": content,
                "kind": kind,
                "source_event_key": source_event_key,
                "ts_utc": ts_utc,
                "seq": seq,
                "parent_event_id": parent_event_id,
                "tool_pair_id": tool_pair_id,
                "usage": usage,
            }
        ],
        expected_revision=expected_revision,
        store_dir=store_dir,
    )


def get_event(
    scope_id: str,
    event_id: str,
    *,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Fetch exact retained event from canonical JSONL after verifying scope."""
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        try:
            ref = meta.execute("SELECT * FROM event_refs WHERE event_id = ?", (event_id,)).fetchone()
            if ref is None:
                raise NotFoundError(f"Event not found: {event_id}")
            if ref["scope_id"] != scope_id:
                raise AccessDeniedError(f"Event {event_id} does not belong to scope {scope_id}")
            jsonl_path = sdir / "events" / f"{ref['conv_id']}.jsonl"
            events, _ = _read_jsonl_events(jsonl_path)
            for ev in events:
                if ev.get("event_id") == event_id:
                    return ev
            raise CorruptedStoreError(f"Event {event_id} missing from canonical log {jsonl_path.name}")
        finally:
            meta.close()


def record_coverage_gap(
    conv_id: str,
    session_id: str,
    *,
    after_seq: int,
    before_seq: int,
    reason: str,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        try:
            conv = meta.execute("SELECT * FROM conversations WHERE conv_id = ?", (conv_id,)).fetchone()
            if conv is None:
                raise NotFoundError(f"Conversation not found: {conv_id}")
            gap_id = _new_id("gap", f"{conv_id}:{after_seq}:{before_seq}")
            now = _now_iso()
            meta.execute(
                """
                INSERT INTO coverage_gaps (gap_id, conv_id, scope_id, session_id, after_seq, before_seq, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (gap_id, conv_id, conv["scope_id"], session_id, after_seq, before_seq, reason, now),
            )
            meta.commit()
            return dict(meta.execute("SELECT * FROM coverage_gaps WHERE gap_id = ?", (gap_id,)).fetchone())
        finally:
            meta.close()


def list_coverage_gaps(scope_id: str, *, conv_id: str | None = None, store_dir: Path | str | None = None) -> list[dict[str, Any]]:
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        try:
            if conv_id:
                rows = meta.execute(
                    "SELECT * FROM coverage_gaps WHERE scope_id = ? AND conv_id = ? ORDER BY after_seq ASC",
                    (scope_id, conv_id),
                ).fetchall()
            else:
                rows = meta.execute(
                    "SELECT * FROM coverage_gaps WHERE scope_id = ? ORDER BY created_at ASC",
                    (scope_id,),
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            meta.close()


def rebuild_index(*, store_dir: Path | str | None = None) -> dict[str, Any]:
    """Discard and rebuild disposable index.db from canonical events/*.jsonl + meta.db."""
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        idx_path = sdir / "index.db"
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(idx_path) + suffix)
            if p.exists():
                p.unlink()
        meta = _init_meta_db(sdir)
        idx = _init_index_db(sdir)
        try:
            indexed = 0
            quarantined_bytes = 0
            convs = meta.execute("SELECT conv_id, scope_id FROM conversations").fetchall()
            for crow in convs:
                jsonl_path = sdir / "events" / f"{crow['conv_id']}.jsonl"
                events, trunc = _read_jsonl_events(jsonl_path)
                quarantined_bytes += trunc
                for ev in events:
                    if ev.get("scope_id") != crow["scope_id"]:
                        continue
                    idx.execute(
                        """
                        INSERT INTO events_fts (
                            event_id, conv_id, scope_id, seq, ts_utc, speaker, kind, content
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ev["event_id"], ev["conv_id"], ev["scope_id"],
                            int(ev["seq"]), ev["ts_utc"], ev["speaker"], ev["kind"], ev["content"],
                        ),
                    )
                    indexed += 1
            idx.commit()
            return {"indexed_events": indexed, "quarantined_trailing_bytes": quarantined_bytes}
        finally:
            idx.close()
            meta.close()


# ---------------------------------------------------------------------------
# D10: Active State (Decisions, Supersession, Pending Work, Revocations)
# ---------------------------------------------------------------------------

def record_active_item(
    conv_id: str,
    scope_id: str,
    *,
    kind: str,
    original_wording: str,
    source_event_id: str,
    authority: str = "user",
    supersedes_id: str | None = None,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        try:
            ref = meta.execute("SELECT * FROM event_refs WHERE event_id = ?", (source_event_id,)).fetchone()
            if ref is None or ref["scope_id"] != scope_id:
                raise NotFoundError(f"Source event {source_event_id} not found in scope {scope_id}")
            item_id = _new_id("act", f"{conv_id}:{kind}:{source_event_id}")
            now = _now_iso()
            meta.execute(
                """
                INSERT INTO active_items (
                    item_id, conv_id, scope_id, kind, original_wording, source_event_id,
                    authority, status, replaced_by_item_id, resolution_event_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', NULL, NULL, ?, ?)
                """,
                (item_id, conv_id, scope_id, kind, original_wording, source_event_id, authority, now, now),
            )
            if supersedes_id:
                meta.execute(
                    """
                    UPDATE active_items
                    SET status = 'superseded', replaced_by_item_id = ?, updated_at = ?
                    WHERE item_id = ? AND scope_id = ?
                    """,
                    (item_id, now, supersedes_id, scope_id),
                )
            meta.commit()
            return dict(meta.execute("SELECT * FROM active_items WHERE item_id = ?", (item_id,)).fetchone())
        finally:
            meta.close()


def revoke_active_item(
    item_id: str,
    scope_id: str,
    *,
    reason_event_id: str,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        try:
            row = meta.execute("SELECT * FROM active_items WHERE item_id = ? AND scope_id = ?", (item_id, scope_id)).fetchone()
            if row is None:
                raise NotFoundError(f"Active item not found: {item_id}")
            meta.execute(
                "UPDATE active_items SET status = 'revoked', resolution_event_id = ?, updated_at = ? WHERE item_id = ?",
                (reason_event_id, _now_iso(), item_id),
            )
            meta.commit()
            return dict(meta.execute("SELECT * FROM active_items WHERE item_id = ?", (item_id,)).fetchone())
        finally:
            meta.close()


def complete_pending_item(
    item_id: str,
    scope_id: str,
    *,
    completion_event_id: str,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        try:
            row = meta.execute("SELECT * FROM active_items WHERE item_id = ? AND scope_id = ?", (item_id, scope_id)).fetchone()
            if row is None:
                raise NotFoundError(f"Active item not found: {item_id}")
            meta.execute(
                "UPDATE active_items SET status = 'completed', resolution_event_id = ?, updated_at = ? WHERE item_id = ?",
                (completion_event_id, _now_iso(), item_id),
            )
            meta.commit()
            return dict(meta.execute("SELECT * FROM active_items WHERE item_id = ?", (item_id,)).fetchone())
        finally:
            meta.close()


def get_active_state(
    scope_id: str,
    *,
    conv_id: str | None = None,
    include_history: bool = True,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        try:
            if conv_id:
                rows = meta.execute(
                    "SELECT * FROM active_items WHERE scope_id = ? AND conv_id = ? ORDER BY created_at ASC",
                    (scope_id, conv_id),
                ).fetchall()
            else:
                rows = meta.execute(
                    "SELECT * FROM active_items WHERE scope_id = ? ORDER BY created_at ASC",
                    (scope_id,),
                ).fetchall()
            items = [dict(r) for r in rows]
            active = [i for i in items if i["status"] == "active"]
            out: dict[str, Any] = {
                "scope_id": scope_id,
                "conv_id": conv_id,
                "active": active,
                "prohibitions": [i for i in active if i["kind"] == "prohibition"],
                "decisions": [i for i in active if i["kind"] == "decision"],
                "pending": [i for i in active if i["kind"] == "pending"],
            }
            if include_history:
                out["history"] = [i for i in items if i["status"] != "active"]
            return out
        finally:
            meta.close()


def extract_active_items_from_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deterministic rule-based extractor for explicit decisions, prohibitions, and pending items."""
    extracted: list[dict[str, Any]] = []
    for ev in events:
        if ev.get("speaker") != "user":
            continue
        text = str(ev.get("content") or "").strip()
        if not text:
            continue
        lower = text.lower()
        if any(tok in lower for tok in ("never ", "do not ", "don't ", "prohibit", "forbid")):
            extracted.append({
                "kind": "prohibition",
                "original_wording": text,
                "source_event_id": ev["event_id"],
                "authority": "user",
                "is_correction": any(tok in lower for tok in ("correction", "supersedes", "reversal", "instead")),
            })
        elif any(tok in lower for tok in ("correction", "supersedes", "reversal", "decided:", "decision:")):
            extracted.append({
                "kind": "decision",
                "original_wording": text,
                "source_event_id": ev["event_id"],
                "authority": "user",
                "is_correction": True,
            })
        elif any(tok in lower for tok in ("todo:", "pending:", "pending task")):
            extracted.append({
                "kind": "pending",
                "original_wording": text,
                "source_event_id": ev["event_id"],
                "authority": "user",
                "is_correction": False,
            })
    return extracted


# ---------------------------------------------------------------------------
# D11: Checkpoints, Erasure (Forget / Purge / Expiry), and Export
# ---------------------------------------------------------------------------

def _checkpoint_digest(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def create_checkpoint(
    conv_id: str,
    scope_id: str,
    *,
    open_tools: list[str] | None = None,
    task_progress: str = "",
    branch: str = "",
    commit: str = "",
    dirty_files: dict[str, str] | None = None,
    budget_policy: dict[str, Any] | None = None,
    destination_ack: str = "",
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        try:
            conv = meta.execute("SELECT * FROM conversations WHERE conv_id = ?", (conv_id,)).fetchone()
            if conv is None:
                raise NotFoundError(f"Conversation not found: {conv_id}")
            if conv["scope_id"] != scope_id:
                raise AccessDeniedError(f"Scope mismatch for {conv_id}")
            max_seq = int(
                meta.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM event_refs WHERE conv_id = ?", (conv_id,)).fetchone()["m"]
            )
            active = [
                dict(r)
                for r in meta.execute(
                    "SELECT item_id, kind, original_wording, source_event_id, authority FROM active_items WHERE conv_id = ? AND status = 'active' ORDER BY created_at ASC",
                    (conv_id,),
                ).fetchall()
            ]
            payload = {
                "schema_version": CONV_SCHEMA_VERSION,
                "conv_id": conv_id,
                "scope_id": scope_id,
                "revision": int(conv["revision"]),
                "last_seq": max_seq,
                "active_items": active,
                "open_tools": list(open_tools or []),
                "task_progress": task_progress,
                "branch": branch,
                "commit": commit,
                "dirty_files": dict(dirty_files or {}),
                "budget_policy": dict(budget_policy or {"history_cap_tokens": 12000}),
            }
            digest = _checkpoint_digest(payload)
            cp_id = _new_id("cp", f"{conv_id}:{max_seq}")
            now = _now_iso()
            meta.execute(
                """
                INSERT INTO checkpoints (
                    checkpoint_id, conv_id, scope_id, last_seq, payload_json,
                    integrity_sha256, destination_ack, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (cp_id, conv_id, scope_id, max_seq, json.dumps(payload, sort_keys=True), digest, destination_ack, now),
            )
            meta.commit()
            return {
                "checkpoint_id": cp_id,
                "conv_id": conv_id,
                "scope_id": scope_id,
                "last_seq": max_seq,
                "payload": payload,
                "integrity_sha256": digest,
                "destination_ack": destination_ack,
                "created_at": now,
            }
        finally:
            meta.close()


def load_checkpoint(
    checkpoint_id: str,
    scope_id: str,
    *,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        try:
            row = meta.execute("SELECT * FROM checkpoints WHERE checkpoint_id = ?", (checkpoint_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"Checkpoint not found: {checkpoint_id}")
            if row["scope_id"] != scope_id:
                raise AccessDeniedError(f"Checkpoint {checkpoint_id} does not belong to {scope_id}")
            payload = json.loads(row["payload_json"])
            expected = _checkpoint_digest(payload)
            if expected != row["integrity_sha256"]:
                raise CorruptedStoreError(f"Checkpoint {checkpoint_id} failed integrity check")
            return {
                "checkpoint_id": row["checkpoint_id"],
                "conv_id": row["conv_id"],
                "scope_id": row["scope_id"],
                "last_seq": int(row["last_seq"]),
                "payload": payload,
                "integrity_sha256": row["integrity_sha256"],
                "destination_ack": row["destination_ack"],
                "created_at": row["created_at"],
            }
        finally:
            meta.close()


def _vacuum_and_clear_wal(db_path: Path) -> None:
    conn = _connect_sqlite(db_path)
    try:
        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.commit()
    finally:
        conn.close()


def forget_conversation(
    conv_id: str,
    scope_id: str,
    *,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Erase a conversation's source, derived state, index rows, and add anti-resurrection tombstones."""
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        idx = _init_index_db(sdir)
        try:
            conv = meta.execute("SELECT * FROM conversations WHERE conv_id = ?", (conv_id,)).fetchone()
            if conv is None:
                raise NotFoundError(f"Conversation not found: {conv_id}")
            if conv["scope_id"] != scope_id:
                raise AccessDeniedError(f"Conversation {conv_id} does not belong to {scope_id}")

            refs = meta.execute("SELECT * FROM event_refs WHERE conv_id = ?", (conv_id,)).fetchall()
            now = _now_iso()
            tomb_count = 0
            for ref in refs:
                sk_hash = _source_key_hash(scope_id, ref["host"], ref["native_session_id"], ref["source_event_key"])
                for kind, digest in (("source_key", sk_hash), ("content", ref["content_sha256"])):
                    tid = _new_id("tmb", digest)
                    meta.execute(
                        "INSERT OR IGNORE INTO tombstones (tombstone_id, scope_id, kind, digest, created_at) VALUES (?, ?, ?, ?, ?)",
                        (tid, scope_id, kind, digest, now),
                    )
                    tomb_count += 1

            meta.execute("DELETE FROM receipts WHERE conv_id = ?", (conv_id,))
            meta.execute("DELETE FROM conversations WHERE conv_id = ?", (conv_id,))
            idx.execute("DELETE FROM events_fts WHERE conv_id = ?", (conv_id,))
            meta.commit()
            idx.commit()

            jsonl_path = sdir / "events" / f"{conv_id}.jsonl"
            if jsonl_path.exists():
                jsonl_path.unlink()
        finally:
            idx.close()
            meta.close()

        _vacuum_and_clear_wal(sdir / "meta.db")
        _vacuum_and_clear_wal(sdir / "index.db")
        return {"conv_id": conv_id, "erased_events": len(refs), "tombstones_added": tomb_count}


def purge_scope(scope_id: str, *, store_dir: Path | str | None = None) -> dict[str, Any]:
    """Erase all conversations, derived state, index entries, and scope metadata."""
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        idx = _init_index_db(sdir)
        try:
            convs = meta.execute("SELECT conv_id FROM conversations WHERE scope_id = ?", (scope_id,)).fetchall()
            conv_ids = [r["conv_id"] for r in convs]
            meta.execute("DELETE FROM tombstones WHERE scope_id = ?", (scope_id,))
            meta.execute("DELETE FROM receipts WHERE scope_id = ?", (scope_id,))
            meta.execute("DELETE FROM scopes WHERE scope_id = ?", (scope_id,))
            idx.execute("DELETE FROM events_fts WHERE scope_id = ?", (scope_id,))
            meta.commit()
            idx.commit()
            for cid in conv_ids:
                jp = sdir / "events" / f"{cid}.jsonl"
                if jp.exists():
                    jp.unlink()
        finally:
            idx.close()
            meta.close()

        _vacuum_and_clear_wal(sdir / "meta.db")
        _vacuum_and_clear_wal(sdir / "index.db")
        return {"scope_id": scope_id, "purged_conversations": len(conv_ids)}


def expire_inactive_conversations(
    scope_id: str,
    *,
    now_utc: datetime | None = None,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Expire unpinned conversations whose inactivity exceeds retention_days."""
    sdir = resolve_conv_store_dir(store_dir)
    ref_now = now_utc or _now_utc()
    expired_ids: list[str] = []
    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        try:
            rows = meta.execute(
                "SELECT conv_id, pinned, retention_days, last_activity_at FROM conversations WHERE scope_id = ?",
                (scope_id,),
            ).fetchall()
            for r in rows:
                if r["pinned"]:
                    continue
                last_dt = datetime.fromisoformat(r["last_activity_at"])
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=timezone.utc)
                if ref_now - last_dt > timedelta(days=int(r["retention_days"])):
                    expired_ids.append(r["conv_id"])
        finally:
            meta.close()

    for cid in expired_ids:
        forget_conversation(cid, scope_id, store_dir=sdir)
    return {"scope_id": scope_id, "expired_conversations": expired_ids}


def export_scope(
    scope_id: str,
    out_path: Path | str,
    *,
    store_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Export scope conversations and active state with a versioned SHA-256 manifest."""
    sdir = resolve_conv_store_dir(store_dir)
    with _store_lock(sdir):
        meta = _init_meta_db(sdir)
        try:
            srow = meta.execute("SELECT * FROM scopes WHERE scope_id = ?", (scope_id,)).fetchone()
            if srow is None:
                raise NotFoundError(f"Scope not found: {scope_id}")
            scope = _row_to_scope(srow)
            convs = [dict(r) for r in meta.execute("SELECT * FROM conversations WHERE scope_id = ? ORDER BY created_at ASC", (scope_id,)).fetchall()]
            conv_bundles = []
            for c in convs:
                evs, _ = _read_jsonl_events(sdir / "events" / f"{c['conv_id']}.jsonl")
                items = [dict(r) for r in meta.execute("SELECT * FROM active_items WHERE conv_id = ? ORDER BY created_at ASC", (c["conv_id"],)).fetchall()]
                gaps = [dict(r) for r in meta.execute("SELECT * FROM coverage_gaps WHERE conv_id = ? ORDER BY after_seq ASC", (c["conv_id"],)).fetchall()]
                conv_bundles.append({"conversation": c, "events": evs, "active_items": items, "coverage_gaps": gaps})
        finally:
            meta.close()

    body = {"schema_version": CONV_SCHEMA_VERSION, "exported_at": _now_iso(), "scope": scope, "conversations": conv_bundles}
    payload_sha = _checkpoint_digest({"scope": scope, "conversations": conv_bundles})
    body["manifest"] = {"algorithm": "sha256", "payload_sha256": payload_sha, "conversation_count": len(conv_bundles)}
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    _ensure_file_0600(dest)
    return {"out_path": str(dest), "manifest": body["manifest"]}
