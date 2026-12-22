"""Oldhand: harness layer. Split out of the former single-file CLI."""

from __future__ import annotations

from . import experience
from datetime import datetime
from pathlib import Path
from typing import Any
import argparse
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

from .constants import (
    DIRECT_STATUSES,
    DREAM_COMMAND_GUIDANCE,
    FRONTMATTER_RE,
    RECORD_ID_RE,
    RETIRED_STATUSES,
    SETUP_ACTIVE_GUIDANCE,
    SETUP_END,
    SETUP_GUIDANCE,
    SETUP_START,
    SLUG_STRIP_RE,
    TYPE_DIRS,
    UNFILLED_KNOWLEDGE,
    UNFILLED_SUMMARY,
    yaml,
)
from .workspace import _atomic_write, archive_lock, collection_name, discover_collections, display_path, workspace_root
from .records import normalize_anchors, parse_expires_at, record_files
from .validation import validate_records
from .indexing import rebuild


def _setup_target(root: Path, harness: str) -> tuple[Path, str, bool]:
    """Return target, file prefix, and whether an existing file is required."""
    if harness == "claude":
        return root / ".claude" / "rules" / "oldhand.md", "", False
    if harness == "antigravity":
        return root / ".agents" / "rules" / "oldhand.md", "", False
    if harness == "cursor":
        return (root / ".cursor" / "rules" / "oldhand.mdc",
                "---\n"
                "description: Consult local Oldhand records for prior engineering constraints and decisions.\n"
                "---\n\n", False)
    # The research established no isolated project target for either of these
    # harnesses.  Never invent one or create a shared instruction file.
    return root / "AGENTS.md", "", True


def _setup_block(guidance: str = SETUP_GUIDANCE) -> str:
    return f"{SETUP_START}\n{guidance}{SETUP_END}\n"


def _safe_setup_path(root: Path, path: Path) -> bool:
    """Reject a setup target that reaches outside --root through a symlink."""
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        print(f"Refusing setup path outside repository root: {path}", file=sys.stderr)
        return False


def _owned_setup_range(content: str) -> tuple[int, int] | None:
    starts = [match.start() for match in re.finditer(re.escape(SETUP_START), content)]
    ends = [match.start() for match in re.finditer(re.escape(SETUP_END), content)]
    if not starts and not ends:
        return None
    if len(starts) != 1 or len(ends) != 1 or ends[0] < starts[0]:
        raise ValueError("malformed Oldhand setup ownership markers")
    end = ends[0] + len(SETUP_END)
    if end < len(content) and content[end:end + 1] == "\n":
        end += 1
    return starts[0], end


def _setup_diff(path: Path, before: str, after: str) -> None:
    for line in difflib.unified_diff(
        before.splitlines(keepends=True), after.splitlines(keepends=True),
        fromfile=f"a/{path.as_posix()}", tofile=f"b/{path.as_posix()}",
    ):
        print(line, end="")


def _plan_marked_file(
    root: Path,
    target: Path,
    prefix: str,
    requires_existing: bool,
    guidance: str,
    *,
    undo: bool,
    missing_undo_ok: bool = False,
) -> tuple[bool, tuple[Path, str, str, bool] | None]:
    """Compute a non-mutating before/after plan for a marked Markdown rule/skill file."""
    if not _safe_setup_path(root, target):
        return False, None
    exists = target.exists()
    if exists and not target.is_file():
        print(f"Refusing setup target that is not a regular file: {target}", file=sys.stderr)
        return False, None
    if requires_existing and not exists:
        return False, None
    if undo and not exists and missing_undo_ok:
        return True, (target, "", "", False)
    try:
        before = target.read_text(encoding="utf-8") if exists else ""
    except (OSError, UnicodeError) as error:
        print(f"Could not read setup target {target}: {error}", file=sys.stderr)
        return False, None
    try:
        owned = _owned_setup_range(before)
    except ValueError as error:
        print(f"Refusing setup change in {target}: {error}.", file=sys.stderr)
        return False, None

    block = _setup_block(guidance)
    rendered = prefix + block
    if undo:
        if owned is None:
            return True, (target, before, before, False)
        after = before[:owned[0]] + before[owned[1]:]
        delete_target = (
            not requires_existing
            and before[:owned[0]] == prefix
            and before[owned[1]:] == ""
        )
        if delete_target:
            after = ""
    else:
        if owned is not None:
            after = before[:owned[0]] + block + before[owned[1]:]
        elif exists and not requires_existing and before.strip():
            print(f"Refusing to overwrite existing dedicated setup file: {target}. "
                  "Add Oldhand's marked block manually or use --undo only for content "
                  "owned by Oldhand.", file=sys.stderr)
            return False, None
        elif exists:
            after = before + ("" if not before or before.endswith("\n") else "\n") + block
        else:
            after = rendered
        delete_target = False
    return True, (target, before, after, delete_target)


_WORD = r'(?:"(?:[^"\\]|\\.)*"|[^\s"]+)'
# The commands Oldhand writes: the portable `oldhand hook ...`, and the pinned
# form with full paths, either to the `oldhand` script or to Python and this
# package, and `--root`.
_CLAUDE_HOOK_RE = re.compile(
    rf'^(?P<exe>{_WORD})(?: (?P<package>(?!--root |hook ){_WORD}))?(?: --root {_WORD})? hook '
    r'(?:session-start|post-tool|stop|prompt)\b'
)


def _claude_hook_match(entry: Any) -> re.Match[str] | None:
    if not isinstance(entry, dict) or not isinstance(entry.get("command"), str):
        return None
    match = _CLAUDE_HOOK_RE.match(entry["command"].strip())
    if match is None:
        return None

    def name(word: str) -> str:
        return word.strip('"').replace("\\", "/").rsplit("/", 1)[-1].lower()

    if match["package"]:
        ours = name(match["exe"]).startswith(("python", "pypy")) and name(match["package"]) == "oldhand"
    else:
        ours = name(match["exe"]) in ("oldhand", "oldhand.exe")
    return match if ours else None


def _is_oldhand_claude_hook(entry: Any) -> bool:
    return _claude_hook_match(entry) is not None


def shell_word(value: str) -> str:
    """Quote one word for the POSIX-style shell that runs harness hooks."""
    if re.fullmatch(r"[\w./:+,@%=~-]+", value):
        return value
    return '"' + re.sub(r'([\\"$`])', r"\\\1", value) + '"'


def pinned_command(archive: Path) -> str:
    """This installation and this archive, needing no PATH or OLDHAND_ROOT.

    It must be the running installation: another `oldhand` on PATH may be older
    and not know the hook, and Claude Code blocks the message when a prompt
    hook exits with argparse's status 2.
    """
    script = Path(os.path.abspath(sys.argv[0]))
    if os.name == "nt" and script.suffix.lower() != ".exe":
        script = script.with_name(script.name + ".exe")
    if script.stem.lower() == "oldhand" and script.is_file():
        command = shell_word(script.as_posix())
    else:
        # A path, not `-m`: a source launcher sets PYTHONPATH, which hooks lack.
        package = Path(__file__).resolve().parent.as_posix()
        command = f"{shell_word(Path(sys.executable).as_posix())} {shell_word(package)}"
    return f"{command} --root {shell_word(archive.as_posix())}"


def _plan_claude_settings(
    root: Path,
    *,
    undo: bool,
    name: str = "settings.json",
    archive: Path | None = None,
) -> tuple[bool, tuple[Path, str, str, bool] | None]:
    """Plan one Claude settings file. `archive` pins hooks to it, for the
    personal settings.local.json; without it the hooks are portable."""
    target = root / ".claude" / name
    if not _safe_setup_path(root, target):
        return False, None
    exists = target.exists()
    if exists and not target.is_file():
        print(f"Refusing setup target that is not a regular file: {target}", file=sys.stderr)
        return False, None
    if undo and not exists:
        return True, (target, "", "", False)
    before = ""
    if exists:
        try:
            before = target.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            print(f"Could not read {target}: {error}", file=sys.stderr)
            return False, None
    try:
        data = json.loads(before) if before.strip() else {}
    except ValueError as error:
        print(f"Refusing invalid JSON in {target}: {error}", file=sys.stderr)
        return False, None
    if not isinstance(data, dict):
        print(f"Refusing non-object JSON in {target}.", file=sys.stderr)
        return False, None

    hooks_raw = data.get("hooks")
    if hooks_raw is not None and not isinstance(hooks_raw, dict):
        print(f"Refusing non-object `hooks` field in {target}.", file=sys.stderr)
        return False, None

    command = pinned_command(archive) if archive else "oldhand"
    desired_specs = [
        ("SessionStart", None, f"{command} hook session-start --harness claude"),
        ("PostToolUse", "*", f"{command} hook post-tool --harness claude"),
        ("Stop", None, f"{command} hook stop --harness claude"),
    ]
    # Never in the shared file: a teammate's older Oldhand would reject the
    # event with status 2, and Claude Code would block every message they send.
    if archive:
        desired_specs.append(
            ("UserPromptSubmit", None, f"{command} hook prompt --harness claude"))

    updated = json.loads(json.dumps(data))
    hooks_obj = updated.get("hooks")
    if hooks_obj is None:
        hooks_obj = {}

    removed_any = False
    for event_name in list(hooks_obj.keys()):
        entries = hooks_obj.get(event_name)
        if not isinstance(entries, list):
            if not undo:
                print(f"Refusing non-list `hooks.{event_name}` in {target}.", file=sys.stderr)
                return False, None
            continue
        cleaned_wrappers = []
        for wrapper in entries:
            if not isinstance(wrapper, dict):
                cleaned_wrappers.append(wrapper)
                continue
            inner = wrapper.get("hooks")
            if isinstance(inner, list):
                kept_inner = [h for h in inner if not _is_oldhand_claude_hook(h)]
                if len(kept_inner) != len(inner):
                    removed_any = True
                    if not kept_inner:
                        continue
                    new_wrap = dict(wrapper)
                    new_wrap["hooks"] = kept_inner
                    cleaned_wrappers.append(new_wrap)
                    continue
            cleaned_wrappers.append(wrapper)
        if cleaned_wrappers:
            hooks_obj[event_name] = cleaned_wrappers
        else:
            hooks_obj.pop(event_name, None)

    if undo:
        if not removed_any:
            return True, (target, before, before, False)
        if hooks_obj:
            updated["hooks"] = hooks_obj
        else:
            updated.pop("hooks", None)
        if not updated:
            return True, (target, before, "", True)
        after = json.dumps(updated, ensure_ascii=False, indent=2) + "\n"
        return True, (target, before, after, False)

    for event_name, matcher, cmd in desired_specs:
        event_list = hooks_obj.setdefault(event_name, [])
        if not isinstance(event_list, list):
            print(f"Refusing non-list `hooks.{event_name}` in {target}.", file=sys.stderr)
            return False, None
        wrapper: dict[str, Any] = {}
        if matcher is not None:
            wrapper["matcher"] = matcher
        wrapper["hooks"] = [{"type": "command", "command": cmd}]
        event_list.append(wrapper)

    updated["hooks"] = hooks_obj
    if exists and data == updated:
        return True, (target, before, before, False)
    after = json.dumps(updated, ensure_ascii=False, indent=2) + "\n"
    return True, (target, before, after, False)


def _plan_antigravity_hooks(
    root: Path,
    *,
    undo: bool,
) -> tuple[bool, tuple[Path, str, str, bool] | None]:
    target = root / ".agents" / "hooks.json"
    if not _safe_setup_path(root, target):
        return False, None
    exists = target.exists()
    if exists and not target.is_file():
        print(f"Refusing setup target that is not a regular file: {target}", file=sys.stderr)
        return False, None
    if undo and not exists:
        return True, (target, "", "", False)
    before = ""
    if exists:
        try:
            before = target.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            print(f"Could not read {target}: {error}", file=sys.stderr)
            return False, None
    try:
        data = json.loads(before) if before.strip() else {}
    except ValueError as error:
        print(f"Refusing invalid JSON in {target}: {error}", file=sys.stderr)
        return False, None
    if not isinstance(data, dict):
        print(f"Refusing non-object JSON in {target}.", file=sys.stderr)
        return False, None

    group = {
        "SessionStart": [
            {
                "type": "command",
                "command": "oldhand hook session-start --harness antigravity",
                "timeout": 5,
            }
        ],
        "PostToolUse": [
            {
                "matcher": "*",
                "hooks": [
                    {
                        "type": "command",
                        "command": "oldhand hook post-tool --harness antigravity",
                        "timeout": 5,
                    }
                ],
            }
        ],
        "Stop": [
            {
                "type": "command",
                "command": "oldhand hook stop --harness antigravity",
                "timeout": 5,
            }
        ],
    }

    updated = json.loads(json.dumps(data))
    if undo:
        if "oldhand-active" not in updated:
            return True, (target, before, before, False)
        updated.pop("oldhand-active", None)
        if not updated:
            return True, (target, before, "", True)
        after = json.dumps(updated, ensure_ascii=False, indent=2) + "\n"
        return True, (target, before, after, False)

    updated["oldhand-active"] = group
    if exists and data == updated:
        return True, (target, before, before, False)
    after = json.dumps(updated, ensure_ascii=False, indent=2) + "\n"
    return True, (target, before, after, False)


def agent_command(archive: Path) -> str:
    """What an agent should type here to reach this archive.

    Plain `oldhand` when it resolves to the same archive. Otherwise the pinned
    command: Claude Code keeps an OLDHAND_ROOT the user already exports, so a
    value written to project settings cannot be relied on to redirect it.
    """
    if shutil.which("oldhand") and workspace_root(None) == archive.resolve():
        return "oldhand"
    return pinned_command(archive)


SetupPlan = tuple[Path, str, str, bool]


def plan_setup(root: Path, harness: str, *, undo: bool = False, active: bool = False,
               archive: Path | None = None) -> list[SetupPlan] | None:
    """Work out every file change without writing. None means setup is refused.

    `root` is the project that receives the files. Pass `archive` when an agent
    working there would not find the archive by itself; hooks are then pinned to
    it, and for Claude they go in the personal settings.local.json.
    """
    target, prefix, requires_existing = _setup_target(root, harness)
    if requires_existing and not target.exists():
        if not _safe_setup_path(root, target):
            return None
        print(f"{harness} uses a repository AGENTS.md. None exists at {root}; "
              "Oldhand will not create one. Add the Oldhand guidance manually or create "
              "AGENTS.md for your own project instructions first.", file=sys.stderr)
        return None

    rule_guidance = SETUP_ACTIVE_GUIDANCE if (active and not undo) else SETUP_GUIDANCE
    plans: list[tuple[Path, str, str, bool]] = []

    ok, main_plan = _plan_marked_file(
        root, target, prefix, requires_existing, rule_guidance, undo=undo,
    )
    if not ok or main_plan is None:
        return None
    plans.append(main_plan)

    if active or undo:
        if harness == "claude":
            # Hooks live in one of the two files; clear them from the other.
            for name, personal in (("settings.json", False), ("settings.local.json", True)):
                wanted = active and not undo and personal == bool(archive)
                ok_s, s_plan = _plan_claude_settings(
                    root, undo=not wanted, name=name, archive=archive if personal else None)
                if not ok_s or s_plan is None:
                    return None
                if s_plan[1] != s_plan[2] or wanted:
                    plans.append(s_plan)

            cmd_target = root / ".claude" / "commands" / "oldhand-dream.md"
            ok_c, c_plan = _plan_marked_file(
                root, cmd_target, "", False, DREAM_COMMAND_GUIDANCE,
                undo=undo, missing_undo_ok=True,
            )
            if not ok_c or c_plan is None:
                return None
            if c_plan[1] != c_plan[2] or active:
                plans.append(c_plan)

        elif harness == "antigravity":
            ok_h, h_plan = _plan_antigravity_hooks(root, undo=undo)
            if not ok_h or h_plan is None:
                return None
            if h_plan[1] != h_plan[2] or active:
                plans.append(h_plan)

            skill_target = root / ".agents" / "skills" / "oldhand-dream" / "SKILL.md"
            skill_prefix = (
                "---\n"
                "name: oldhand-dream\n"
                "description: Run Oldhand AutoDream offline memory distillation and consolidation.\n"
                "---\n\n"
            )
            ok_k, k_plan = _plan_marked_file(
                root, skill_target, skill_prefix, False, DREAM_COMMAND_GUIDANCE,
                undo=undo, missing_undo_ok=True,
            )
            if not ok_k or k_plan is None:
                return None
            if k_plan[1] != k_plan[2] or active:
                plans.append(k_plan)

        elif harness == "cursor":
            dream_rule = root / ".cursor" / "rules" / "oldhand-dream.mdc"
            dream_prefix = (
                "---\n"
                "description: Run Oldhand AutoDream offline memory distillation and consolidation.\n"
                "---\n\n"
            )
            ok_d, d_plan = _plan_marked_file(
                root, dream_rule, dream_prefix, False, DREAM_COMMAND_GUIDANCE,
                undo=undo, missing_undo_ok=True,
            )
            if not ok_d or d_plan is None:
                return None
            if d_plan[1] != d_plan[2] or active:
                plans.append(d_plan)

    return plans


def write_setup(root: Path, plans: list[SetupPlan]) -> list[SetupPlan] | None:
    """Write the changed files. Returns them, or None if one could not be written."""
    changed = [item for item in plans if item[1] != item[2] or item[3]]
    item_target = root
    try:
        for item_target, _before, after, delete_target in changed:
            if not _safe_setup_path(root, item_target):
                return None
            if delete_target:
                item_target.unlink()
            else:
                item_target.parent.mkdir(parents=True, exist_ok=True)
                _atomic_write(item_target, after.encode("utf-8"))
    except OSError as error:
        print(f"Could not write setup target {item_target}: {error}", file=sys.stderr)
        return None
    if any(t.name == "settings.local.json" and not gone for t, _b, _a, gone in changed):
        keep_out_of_git(root, [".claude/settings.local.json"])
    return changed


def keep_out_of_git(project: Path, paths: list[str]) -> None:
    """Ignore personal files through .git/info/exclude, which is never committed."""
    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-C", str(project), *args], capture_output=True,
                              text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    try:
        found = git("rev-parse", "--show-prefix", "--git-path", "info/exclude")
        if found.returncode:
            return
        prefix, exclude_path = found.stdout.split("\n")[:2]
        missing = [p for p in paths if git("check-ignore", "-q", p).returncode == 1]
        if not missing:
            return
        exclude = Path(exclude_path)
        exclude = exclude if exclude.is_absolute() else project / exclude
        before = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with exclude.open("a", encoding="utf-8") as handle:
            handle.write("" if not before or before.endswith("\n") else "\n")
            handle.writelines(f"/{prefix}{p}\n" for p in missing)
    except (OSError, ValueError) as error:
        print(f"note: could not tell Git to ignore {', '.join(paths)}: {error}", file=sys.stderr)


def setup_harness(root: Path, harness: str, apply: bool = False,
                  undo: bool = False, active: bool = False,
                  archive: Path | None = None) -> int:
    """Preview or apply a minimal, owned harness instruction change.

    Without `--active`, this writes only the conservative owned guidance rule/block
    after previewing a diff.  With `--active`, it also configures project-scoped
    lifecycle hooks and the AutoDream workflow command/skill for supported harnesses.
    """
    root = root.resolve()
    plans = plan_setup(root, harness, undo=undo, active=active, archive=archive)
    if plans is None:
        return 1
    target = plans[0][0]
    changed = [item for item in plans if item[1] != item[2] or item[3]]
    if not changed:
        if undo and not active:
            print(f"No Oldhand-owned setup content found in {target}.")
        else:
            print(f"Oldhand setup for {harness} is already up to date: {target}")
        return 0

    for item_target, before, after, _delete in changed:
        _setup_diff(item_target.relative_to(root), before, after)

    if not apply:
        print("Dry run only. Re-run with --apply to write this change.")
        return 0

    if write_setup(root, plans) is None:
        return 1
    for item_target, _before, _after, delete_target in changed:
        if delete_target:
            print(f"Removed Oldhand-owned setup file: {item_target}")
        else:
            print(f"Applied Oldhand setup for {harness}: {item_target}")

    if archive and not undo and not (active and harness == "claude"):
        print(f"Note: this project's archive is {archive}. Set OLDHAND_ROOT to that path "
              "wherever the agent runs, or it will not find it.")
    if active and not undo:
        if harness == "cursor":
            print(
                "Note: Cursor project hooks are not auto-installed; run `oldhand dream` "
                "or trigger the `oldhand-dream` rule between tasks."
            )
        elif harness in ("codex", "opencode"):
            print(
                f"Note: {harness} has no standardized project hook schema; invoke "
                "`oldhand context --git-diff` and `oldhand dream` manually or on a schedule."
            )
    return 0


def _records_for_mutation(root: Path) -> dict[str, dict[str, Any]] | None:
    records, errors, _ = validate_records(root)
    if errors:
        print("Refusing to modify an invalid archive. Run `oldhand validate`:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return None
    return {str(record["meta"]["id"]): record for record in records}


def _render_record(record: dict[str, Any], meta: dict[str, Any]) -> str:
    frontmatter = yaml.safe_dump(
        meta, sort_keys=False, allow_unicode=True, default_flow_style=False
    ).rstrip()
    return f"---\n{frontmatter}\n---\n\n{record['body'].rstrip()}\n"




def _publish_record_updates(root: Path, records: dict[str, dict[str, Any]],
                            updates: dict[str, dict[str, Any]]) -> bool:
    with archive_lock(root, "archive"):
        originals = {rid: records[rid]["path"].read_bytes() for rid in updates}
        try:
            for rid, meta in updates.items():
                rendered = _render_record(records[rid], meta).encode("utf-8")
                _atomic_write(records[rid]["path"], rendered)
            _, errors, _ = validate_records(root)
            if errors:
                raise ValueError("; ".join(errors))
        except BaseException as error:
            for rid, data in originals.items():
                _atomic_write(records[rid]["path"], data)
            print(f"Record update failed and was rolled back: {error}", file=sys.stderr)
            return False
        rebuild(root, strict=True, quiet=True)
        return True


def rename_record_id(root: Path, old_id: str, new_id: str) -> int:
    """Rename an id and rewrite every incoming relation atomically."""
    if not RECORD_ID_RE.fullmatch(new_id):
        print("Invalid id: use 1-128 letters, digits, dots, underscores, or hyphens; start with a letter or digit.",
              file=sys.stderr)
        return 2
    records = _records_for_mutation(root)
    if records is None:
        return 1
    if old_id not in records:
        print(f"Unknown record id: {old_id}", file=sys.stderr)
        return 1
    if old_id == new_id:
        print(f"Record already has id {old_id}")
        return 0
    if new_id in records:
        print(f"Record id already exists: {new_id}", file=sys.stderr)
        return 1

    now = datetime.now().astimezone().replace(microsecond=0).isoformat()
    updates: dict[str, dict[str, Any]] = {}
    renamed = dict(records[old_id]["meta"])
    renamed["id"] = new_id
    renamed["updated_at"] = now
    updates[old_id] = renamed
    for rid, record in records.items():
        if rid == old_id:
            continue
        changed = False
        relations = {key: list(values) for key, values in record["relations"].items()}
        for relation_type, targets in relations.items():
            if old_id in targets:
                relations[relation_type] = sorted(set(
                    new_id if target == old_id else target for target in targets
                ))
                changed = True
        if changed:
            meta = dict(record["meta"])
            meta["relations"] = relations
            meta["updated_at"] = now
            updates[rid] = meta
    if not _publish_record_updates(root, records, updates):
        return 1
    print(f"Renamed {old_id} -> {new_id}; updated {len(updates) - 1} backlink record(s)")
    return 0


def curate_topic(root: Path, record_id: str, add: str | None = None,
                 remove: str | None = None) -> int:
    records = _records_for_mutation(root)
    if records is None:
        return 1
    if record_id not in records:
        print(f"Unknown record id: {record_id}", file=sys.stderr)
        return 1
    topic = (add or remove or "").strip()
    if not topic:
        print("Topic cannot be empty.", file=sys.stderr)
        return 2
    meta = dict(records[record_id]["meta"])
    raw_topics = meta.get("topics", [])
    topics = [str(raw_topics)] if isinstance(raw_topics, str) else list(raw_topics)
    key = topic.casefold().replace(" ", "-")
    keys = [str(item).casefold().replace(" ", "-") for item in topics]
    if add is not None:
        if key in keys:
            print(f"Record {record_id} already has topic {topic}")
            return 0
        topics.append(topic)
        action = "Added"
    else:
        if key not in keys:
            print(f"Record {record_id} does not have topic {topic}", file=sys.stderr)
            return 1
        if len(topics) == 1:
            print("A record must retain at least one topic.", file=sys.stderr)
            return 1
        topics.pop(keys.index(key))
        action = "Removed"
    meta["topics"] = topics
    meta["updated_at"] = datetime.now().astimezone().replace(microsecond=0).isoformat()
    if not _publish_record_updates(root, records, {record_id: meta}):
        return 1
    print(f"{action} topic {topic} {'to' if add is not None else 'from'} {record_id}")
    return 0


def curate_anchor(root: Path, record_id: str, add: str | None = None,
                  remove: str | None = None) -> int:
    records = _records_for_mutation(root)
    if records is None:
        return 1
    if record_id not in records:
        print(f"Unknown record id: {record_id}", file=sys.stderr)
        return 1
    raw = (add or remove or "").strip()
    try:
        normalized = normalize_anchors([raw])
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    anchor = normalized[0]
    meta = dict(records[record_id]["meta"])
    anchors = list(records[record_id]["anchors"])
    if add is not None:
        if anchor in anchors:
            print(f"Record {record_id} already has anchor {anchor}")
            return 0
        anchors.append(anchor)
        action = "Added"
    else:
        if anchor not in anchors:
            print(f"Record {record_id} does not have anchor {anchor}", file=sys.stderr)
            return 1
        anchors.remove(anchor)
        action = "Removed"
    if anchors:
        meta["anchors"] = anchors
    else:
        meta.pop("anchors", None)
    meta["updated_at"] = datetime.now().astimezone().replace(microsecond=0).isoformat()
    if not _publish_record_updates(root, records, {record_id: meta}):
        return 1
    print(f"{action} anchor {anchor} {'to' if add is not None else 'from'} {record_id}")
    return 0


def classify_record(root: Path, record_id: str, **changes: str | None) -> int:
    selected = {key: value for key, value in changes.items() if value is not None}
    if not selected:
        print("Provide at least one classification option.", file=sys.stderr)
        return 2
    records = _records_for_mutation(root)
    if records is None:
        return 1
    if record_id not in records:
        print(f"Unknown record id: {record_id}", file=sys.stderr)
        return 1
    meta = dict(records[record_id]["meta"])
    meta.update(selected)
    meta["updated_at"] = datetime.now().astimezone().replace(microsecond=0).isoformat()
    if not _publish_record_updates(root, records, {record_id: meta}):
        return 1
    rendered = ", ".join(f"{key}={value}" for key, value in selected.items())
    print(f"Classified {record_id}: {rendered}")
    return 0


def compact_records(root: Path, target_id: str, source_ids: list[str],
                    dry_run: bool = False, json_output: bool = False) -> int:
    """Retire several records into an already-prepared canonical target."""
    records = _records_for_mutation(root)
    if records is None:
        return 1
    sources = list(dict.fromkeys(source_ids))
    if target_id not in records:
        print(f"Unknown target record id: {target_id}", file=sys.stderr)
        return 1
    if str(records[target_id]["meta"].get("status")) in RETIRED_STATUSES:
        print(f"Target record '{target_id}' is retired.", file=sys.stderr)
        return 1
    for source_id in sources:
        if source_id == target_id:
            print("Target cannot also be a source.", file=sys.stderr)
            return 1
        if source_id not in records:
            print(f"Unknown source record id: {source_id}", file=sys.stderr)
            return 1
        if str(records[source_id]["meta"].get("status")) in RETIRED_STATUSES:
            print(f"Source record '{source_id}' is already retired.", file=sys.stderr)
            return 1

    plan = {
        "target": target_id, "sources": sources, "dry_run": dry_run,
        "changes": {
            target_id: {"add_relation": {"supersedes": sources}},
            **{source_id: {"status": "superseded"} for source_id in sources},
        },
    }
    if dry_run:
        if json_output:
            print(json.dumps(plan, ensure_ascii=False, indent=2))
        else:
            print(f"Would compact {', '.join(sources)} into {target_id}")
            print("No record bodies would be changed.")
        return 0

    now = datetime.now().astimezone().replace(microsecond=0).isoformat()
    updates: dict[str, dict[str, Any]] = {}
    target_meta = dict(records[target_id]["meta"])
    relations = {key: list(values) for key, values in records[target_id]["relations"].items()}
    relations["supersedes"] = sorted(set(relations.get("supersedes", [])) | set(sources))
    target_meta["relations"] = relations
    target_meta["updated_at"] = now
    updates[target_id] = target_meta
    for source_id in sources:
        meta = dict(records[source_id]["meta"])
        meta["status"] = "superseded"
        meta["updated_at"] = now
        updates[source_id] = meta
    if not _publish_record_updates(root, records, updates):
        return 1
    plan["dry_run"] = False
    if json_output:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
    else:
        print(f"Compacted {', '.join(sources)} into {target_id}")
        print("Canonical bodies were preserved; sources are now superseded.")
    return 0


def relate(root: Path, source_id: str, relation_type: str, target_id: str) -> int:
    records = _records_for_mutation(root)
    if records is None:
        return 1
    if source_id not in records:
        print(f"Unknown source record id: {source_id}", file=sys.stderr)
        return 1
    if target_id not in records:
        print(f"Unknown target record id: {target_id}", file=sys.stderr)
        return 1
    if source_id == target_id:
        print("A record cannot relate to itself.", file=sys.stderr)
        return 1
    if relation_type == "supersedes" and str(
        records[target_id]["meta"].get("status")
    ) not in RETIRED_STATUSES:
        print(
            f"Cannot supersede active record '{target_id}'; use `oldhand supersede`.",
            file=sys.stderr,
        )
        return 1

    meta = dict(records[source_id]["meta"])
    relations = {key: list(values) for key, values in records[source_id]["relations"].items()}
    targets = relations.setdefault(relation_type, [])
    if target_id in targets:
        print(f"Relation already exists: {source_id} {relation_type} {target_id}")
        return 0
    targets.append(target_id)
    targets.sort()
    meta["relations"] = relations
    meta["updated_at"] = datetime.now().astimezone().replace(microsecond=0).isoformat()
    if not _publish_record_updates(root, records, {source_id: meta}):
        return 1
    print(f"Related {source_id} {relation_type} {target_id}")
    return 0


def unrelate(root: Path, source_id: str, relation_type: str, target_id: str) -> int:
    records = _records_for_mutation(root)
    if records is None:
        return 1
    if source_id not in records:
        print(f"Unknown source record id: {source_id}", file=sys.stderr)
        return 1
    if target_id not in records:
        print(f"Unknown target record id: {target_id}", file=sys.stderr)
        return 1
    relations = {key: list(values) for key, values in records[source_id]["relations"].items()}
    targets = relations.get(relation_type, [])
    if target_id not in targets:
        print(
            f"Relation does not exist: {source_id} {relation_type} {target_id}",
            file=sys.stderr,
        )
        return 1
    targets.remove(target_id)
    if targets:
        relations[relation_type] = targets
    else:
        relations.pop(relation_type, None)
    meta = dict(records[source_id]["meta"])
    meta["relations"] = relations
    meta["updated_at"] = datetime.now().astimezone().replace(microsecond=0).isoformat()
    if not _publish_record_updates(root, records, {source_id: meta}):
        return 1
    print(f"Removed relation {source_id} {relation_type} {target_id}")
    return 0


def supersede_record(root: Path, old_id: str, new_id: str) -> int:
    records = _records_for_mutation(root)
    if records is None:
        return 1
    if old_id not in records:
        print(f"Unknown old record id: {old_id}", file=sys.stderr)
        return 1
    if new_id not in records:
        print(f"Unknown replacement record id: {new_id}", file=sys.stderr)
        return 1
    if old_id == new_id:
        print("A record cannot supersede itself.", file=sys.stderr)
        return 1
    if str(records[new_id]["meta"].get("status")) in RETIRED_STATUSES:
        print(f"Replacement record '{new_id}' is retired.", file=sys.stderr)
        return 1

    new_relations = {
        key: list(values) for key, values in records[new_id]["relations"].items()
    }
    superseded = new_relations.setdefault("supersedes", [])
    already_complete = (
        str(records[old_id]["meta"].get("status")) == "superseded"
        and old_id in superseded
    )
    if already_complete:
        print(f"Supersession already exists: {new_id} supersedes {old_id}")
        return 0
    if old_id not in superseded:
        superseded.append(old_id)
        superseded.sort()

    now = datetime.now().astimezone().replace(microsecond=0).isoformat()
    old_meta = dict(records[old_id]["meta"])
    old_meta["status"] = "superseded"
    old_meta["updated_at"] = now
    new_meta = dict(records[new_id]["meta"])
    new_meta["relations"] = new_relations
    new_meta["updated_at"] = now
    if not _publish_record_updates(
        root, records, {old_id: old_meta, new_id: new_meta}
    ):
        return 1
    print(f"Superseded {old_id} with {new_id}")
    return 0


def set_record_status(root: Path, record_id: str, status: str) -> int:
    if status not in DIRECT_STATUSES:
        print(
            "Status 'superseded' requires `oldhand supersede OLD --by NEW`.",
            file=sys.stderr,
        )
        return 1
    records = _records_for_mutation(root)
    if records is None:
        return 1
    if record_id not in records:
        print(f"Unknown record id: {record_id}", file=sys.stderr)
        return 1
    current = str(records[record_id]["meta"].get("status"))
    if current == status:
        print(f"Record {record_id} already has status {status}")
        return 0
    meta = dict(records[record_id]["meta"])
    meta["status"] = status
    meta["updated_at"] = datetime.now().astimezone().replace(microsecond=0).isoformat()
    if not _publish_record_updates(root, records, {record_id: meta}):
        return 1
    print(f"Changed {record_id}: {current} -> {status}")
    return 0


def slugify(text: str, max_len: int = 48) -> str:
    s = SLUG_STRIP_RE.sub("-", text.lower()).strip("-")
    if len(s) > max_len:
        s = s[:max_len].rstrip("-")
    return s or "record"


def existing_ids(root: Path) -> set[str]:
    ids: set[str] = set()
    for collection_root in discover_collections(root):
        for p in record_files(collection_root, root):
            try:
                m = FRONTMATTER_RE.match(p.read_text(encoding="utf-8"))
                if not m:
                    continue
                meta = yaml.safe_load(m.group(1)) or {}
                if isinstance(meta, dict) and meta.get("id"):
                    ids.add(str(meta["id"]))
            except Exception:
                continue
    return ids


def resolve_target_collection(root: Path, name: str | None) -> Path:
    collections = discover_collections(root)
    if not name:
        if root in collections or not collections:
            return root
        return collections[0]
    for c in collections:
        if collection_name(root, c) == name:
            return c
    known = ", ".join(collection_name(root, c) for c in collections) or "none"
    print(f"Unknown collection '{name}'. Known collections: {known}", file=sys.stderr)
    raise SystemExit(2)


def new_record(root: Path, args: argparse.Namespace) -> int:
    """Write a well-formed record skeleton.

    Bookkeeping (id, timestamps, file location, section headings) is generated
    here so the model only has to supply knowledge. Hand-written frontmatter was
    the main source of records that failed validation.
    """
    target_root = resolve_target_collection(root, args.collection)
    topics = [t.strip() for t in (args.topics or "").split(",") if t.strip()]

    taken = existing_ids(root)
    explicit_id = getattr(args, "id", None)
    if explicit_id:
        if not RECORD_ID_RE.fullmatch(explicit_id):
            print(
                "Invalid record id. Use 1-128 letters, numbers, dots, underscores, or hyphens; "
                "start with a letter or number.",
                file=sys.stderr,
            )
            return 2
        if explicit_id in taken:
            print(f"Record id already exists: {explicit_id}", file=sys.stderr)
            return 1
        rid = explicit_id
    else:
        base = "lore_" + slugify(args.title).replace("-", "_")
        rid = base
        while rid in taken:
            suffix = hashlib.sha1(f"{rid}:{datetime.now().isoformat()}".encode()).hexdigest()[:4]
            rid = f"{base}_{suffix}"

    now = datetime.now().astimezone().replace(microsecond=0).isoformat()
    directory = target_root / "memory" / TYPE_DIRS[args.type]
    path = directory / f"{slugify(args.title)}.md"
    if path.exists():
        print(f"Refusing to overwrite existing file: {display_path(root, path)}", file=sys.stderr)
        return 1

    topic_lines = yaml.safe_dump(
        topics or ["untriaged"], default_flow_style=False,
        allow_unicode=True).strip()
    summary = args.summary or UNFILLED_SUMMARY
    knowledge = args.knowledge or UNFILLED_KNOWLEDGE
    verification = args.verification or "How this was established, and what was not verified."
    references = getattr(args, "references", None) or "-"
    expires_raw = getattr(args, "expires_at", None)
    if expires_raw:
        try:
            parse_expires_at(expires_raw)
        except ValueError as error:
            print(str(error), file=sys.stderr)
            return 2
        expires_line = json.dumps(str(expires_raw).strip(), ensure_ascii=False)
    else:
        expires_line = "null"

    anchors_raw = getattr(args, "anchors", None)
    anchors_list: list[str] = []
    if anchors_raw:
        raw_items = [part.strip() for part in str(anchors_raw).split(",") if part.strip()]
        try:
            anchors_list = normalize_anchors(raw_items)
        except ValueError as error:
            print(str(error), file=sys.stderr)
            return 2
    anchors_block = ""
    if anchors_list:
        dumped_anchors = yaml.safe_dump(
            anchors_list, default_flow_style=False, allow_unicode=True
        ).strip()
        anchors_block = f"\nanchors:\n{dumped_anchors}"

    content = f"""---
schema_version: 1
id: {rid}
type: {args.type}
status: {args.status}
importance: {args.importance}
scope: {args.scope}
risk: {args.risk}
durability: {args.durability}
evidence: {args.evidence}
topics:
{topic_lines}
created_at: {now}
updated_at: {now}
expires_at: {expires_line}
relations: {{}}{anchors_block}
---

# {args.title}

## Summary

{summary}

## Knowledge

{knowledge}

## Verification

{verification}

## References

{references}
"""
    if getattr(args, "dry_run", False):
        if getattr(args, "json_output", False):
            print(json.dumps({
                "created": False, "dry_run": True, "id": rid,
                "path": display_path(root, path),
                "collection": collection_name(root, target_root),
                "content": content,
            }, ensure_ascii=False, indent=2))
        else:
            print(content, end="")
        return 0

    directory.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")

    if getattr(args, "json_output", False):
        print(json.dumps({
            "created": True, "dry_run": False, "id": rid,
            "path": display_path(root, path),
            "collection": collection_name(root, target_root),
        }, ensure_ascii=False, indent=2))
    else:
        print(f"Created {display_path(root, path)}")
        print(f"id: {rid}")
        print("Fill in Summary, Knowledge, Verification and References,")
        print("then run: oldhand rebuild")
    return 0


def distill_run(root: Path, args: argparse.Namespace) -> int:
    valid, errors = experience.validate_runs(root, args.run_id)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    run = valid[0]
    if run.get("status") != "completed":
        print("Distillation requires a completed discovery run.", file=sys.stderr)
        return 1
    node = next((item for item in run["nodes"] if item["id"] == args.node_id), None)
    if node is None:
        print(f"Unknown attempt: {args.node_id}", file=sys.stderr)
        return 1
    evaluation = node.get("evaluation")
    if not evaluation:
        print(f"Attempt is not evaluated: {args.node_id}", file=sys.stderr)
        return 1
    state = "correct" if evaluation["correct"] else "incorrect"
    summary = args.summary or (
        f"Discovery attempt '{node['proposal']}' evaluated {state} with score "
        f"{evaluation['score']:g} under {run['evaluator']}."
    )
    knowledge = (
        f"Proposal: {node['proposal']}\n\n"
        f"Recorded outcome: {evaluation['outcome']}. Score: {evaluation['score']:g}. "
        f"Recorded cost: {evaluation['cost']}."
    )
    if node.get("artifact_ref"):
        knowledge += f"\n\nArtifact: {node['artifact_ref']}"
    verification = (
        f"Evaluator: {run['evaluator']}. Correctness: {state}. "
        f"Duration: {evaluation['duration_ms']} ms."
    )
    if evaluation.get("diagnostics_ref"):
        verification += f" Diagnostics: {evaluation['diagnostics_ref']}."
    record_args = argparse.Namespace(
        id=args.id, title=args.title, type=args.entry_type,
        importance=args.importance, topics=args.topics,
        status="current", scope=args.scope, risk=args.risk,
        durability=args.durability,
        evidence="verified" if evaluation["correct"] else "observed",
        summary=summary, knowledge=knowledge, verification=verification,
        references=f"- experience/runs/{run['id']}.json (attempt `{node['id']}`)",
        collection=args.collection, json_output=args.json_output,
        dry_run=args.dry_run,
    )
    return new_record(root, record_args)
