"""Oldhand: one command from an installed package to working project memory."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

from .authoring import init_archive
from .harness import (
    SetupPlan, _is_oldhand_claude_hook, keep_out_of_git, new_record, pinned_command, plan_setup, shell_word,
    write_setup,
)
from .indexing import rebuild
from .recall import prompt_matches
from .records import record_files
from .validation import validate_records
from .workspace import discover_collections, workspace_root

STARTER_ID = "oldhand_quickstart"
STARTER_TITLE = "How this project keeps engineering notes in Oldhand"
_INIT_README_MARK = "Canonical Oldhand records"


def has_notes(root: Path, at_least: int = 1) -> bool:
    """Whether the archive holds this many notes besides the starter note."""
    count = 0
    for collection in discover_collections(root):
        for path in record_files(collection, root):
            try:
                starter = f"\nid: {STARTER_ID}\n" in path.read_text(encoding="utf-8")[:400]
            except (OSError, UnicodeError):
                starter = False
            count += not starter
            if count >= at_least:
                return True
    return False


def project_dir(explicit: str | None = None) -> Path | None:
    """The project to connect: --project, else the Git root, else this folder."""
    if explicit:
        project = Path(explicit).expanduser().resolve()
        if not project.is_dir():
            print(f"Project folder not found: {project}", file=sys.stderr)
            return None
    else:
        project = Path.cwd().resolve()
        try:
            top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=project,
                                 capture_output=True, text=True, encoding="utf-8",
                                 stdin=subprocess.DEVNULL)
            if top.returncode == 0 and top.stdout.strip():
                project = Path(top.stdout.strip()).resolve()
        except OSError:
            pass
    # ~/.claude/settings.json applies to every project, so a "project" setup
    # there would change the user's global configuration.
    if project == Path.home().resolve() or project == Path(project.anchor):
        print(f"{project} is not a project folder. Change to your project, or pass "
              "--project DIR.", file=sys.stderr)
        return None
    return project


def _is_oldhand_memory(root: Path) -> bool:
    memory = root / "memory"
    if not memory.is_dir():
        return False
    if (root / ".oldhand").is_dir() or not any(memory.iterdir()):
        return True
    readme = memory / "README.md"
    try:
        if readme.is_file() and _INIT_README_MARK in readme.read_text(encoding="utf-8"):
            return True
    except (OSError, UnicodeError):
        pass
    return bool(validate_records(root)[0])


def _choose_archive(explicit: str | None, project: Path) -> tuple[Path, str] | None:
    chosen, why = explicit, "you chose it"
    if not chosen:
        chosen, why = os.environ.get("OLDHAND_ROOT") or os.environ.get("LORE_ROOT"), "OLDHAND_ROOT"
    if chosen:
        archive = Path(chosen).expanduser().resolve()
    else:
        archive, why = project, ""
        for folder in [project, *project.parents]:
            if _is_oldhand_memory(folder):
                archive, why = folder, "found here"
                break
            if folder == Path.home().resolve():
                break
    if (archive / "memory").exists() and not _is_oldhand_memory(archive):
        print(f"{archive / 'memory'} already exists and does not hold Oldhand notes. "
              "Choose another folder with --archive DIR.", file=sys.stderr)
        return None
    return archive, why


def _write_starter(archive: Path) -> None:
    args = argparse.Namespace(
        collection=None, id=STARTER_ID, title=STARTER_TITLE, type="reference",
        status="current", importance="low", scope="repository", risk="low",
        durability="long_lived", evidence="verified", topics="oldhand", anchors=None,
        expires_at=None, dry_run=False, json_output=True,
        summary="Engineering notes for this project are Markdown files under memory/, "
                "searched with Oldhand. Save what would be expensive to find out again.",
        knowledge="- Find: `oldhand search \"<question>\"`, then `oldhand show <id>`.\n"
                  "- Save: `oldhand new --title \"...\" --type lesson --importance normal`, "
                  "fill in the file, then `oldhand rebuild`.\n"
                  "- Writing advice: `oldhand guide writing`.\n\n"
                  "Delete this note once the project has its own.",
        verification="Created by `oldhand quickstart`, which searched for it afterwards.",
        references="-",
    )
    with redirect_stdout(StringIO()):
        new_record(archive, args)
        rebuild(archive, quiet=True)


def _probe(archive: Path) -> tuple[str, str] | None:
    """A question the archive can answer, and the id of the note that answers it."""
    records = [r for r in validate_records(archive)[0]
               if str(r["meta"].get("status")) not in ("superseded", "deprecated")]
    records.sort(key=lambda r: str(r["meta"].get("updated_at", "")), reverse=True)
    for record in records[:20]:
        rid = str(record["meta"]["id"])
        if any(hit["id"] == rid for hit in prompt_matches(archive, record["title"])):
            return record["title"], rid
    return None


def _installed_prompt_hook(project: Path) -> str | None:
    try:
        settings = json.loads(
            (project / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
        for group in settings["hooks"]["UserPromptSubmit"]:
            for hook in group["hooks"]:
                if _is_oldhand_claude_hook(hook):
                    return hook["command"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _hook_finds(project: Path, question: str, record_id: str) -> tuple[bool, str]:
    """Run the hook exactly as saved, without the variables that could hide a fault."""
    command = _installed_prompt_hook(project)
    if not command:
        return False, "the search hook is missing from .claude/settings.local.json"
    env = {k: v for k, v in os.environ.items() 
           if k not in ("OLDHAND_ROOT", "LORE_ROOT", "PYTHONPATH")}
    # cmd.exe is not what runs hooks on Windows, so skip the shell there.
    argv = shlex.split(command) if os.name == "nt" else command
    try:
        done = subprocess.run(
            argv, shell=os.name != "nt", cwd=project, env=env, capture_output=True,
            text=True, encoding="utf-8", timeout=30, input=json.dumps({"prompt": question}))
    except (OSError, subprocess.SubprocessError) as error:
        return False, str(error)
    if done.returncode == 0 and f"[{record_id}]" in done.stdout:
        return True, ""
    return False, (done.stderr or done.stdout or f"exit {done.returncode}").strip()


def _needs_root_variable(project: Path, archive: Path) -> bool:
    """Whether plain `oldhand` typed in the project would use another archive."""
    before = Path.cwd()
    try:
        os.chdir(project)
        return workspace_root(None) != archive
    finally:
        os.chdir(before)


def _shown(path: Path, project: Path) -> str:
    try:
        return path.relative_to(project).as_posix()
    except ValueError:
        return str(path)


def quickstart(archive_arg: str | None, project_arg: str | None, yes: bool = False) -> int:
    """Create or reuse an archive, connect Claude Code to it, and prove it works."""
    project = project_dir(project_arg)
    if project is None:
        return 1
    chosen = _choose_archive(archive_arg, project)
    if chosen is None:
        return 1
    archive, why = chosen
    if archive != project and archive == Path.home().resolve():
        print("The home folder cannot be the archive. Use a folder inside it, such as "
              "--archive ~/knowledge.", file=sys.stderr)
        return 1
    creating = not (archive / "memory").is_dir()

    # Everything that can be refused is refused here, before anything is written.
    plans = plan_setup(project, "claude", active=True, archive=archive)
    if plans is None:
        return 1
    changes: list[SetupPlan] = [p for p in plans if p[1] != p[2] or p[3]]

    print(f"Project: {project}")
    print(f"Archive: {archive} " + ("(new)" if creating else f"({why})" if why else ""))
    if creating:
        print(f"  create  {_shown(archive / 'memory', project)}/  your notes, as Markdown, "
              "with one starter note")
    if creating or not (archive / ".oldhand").is_dir():
        print(f"  create  {_shown(archive / '.oldhand', project)}/  search index, rebuilt "
              "whenever needed")
    for target, before, _after, gone in changes:
        verb = "remove" if gone else "update" if before else "create"
        note = "  automatic search, only for you" if target.name == "settings.local.json" else ""
        print(f"  {verb}  {_shown(target, project)}{note}")

    if (creating or changes) and not yes:
        if not (sys.stdin and sys.stdin.isatty()):
            print("Nothing written yet. Run `oldhand quickstart --yes` to go ahead.")
            return 0
        try:
            answer = input("Set this up? [Y/n] ").strip().lower()
        except EOFError:
            answer = "n"
        if answer not in ("", "y", "yes"):
            print("Nothing written.")
            return 0

    if creating:
        with redirect_stdout(StringIO()):
            if init_archive(archive) != 0:
                return 1
    if not any(record_files(c, archive) for c in discover_collections(archive)):
        _write_starter(archive)
    if write_setup(project, plans) is None:
        return 1
    # The index and usage counts are local to this machine.
    keep_out_of_git(archive, [".oldhand/", "metrics/daily.jsonl"])

    probe = _probe(archive)
    if probe is None:
        print("Set up, but not proven: no note in this archive could be found by its own "
              "title. Run `oldhand doctor`.", file=sys.stderr)
        return 1
    question, record_id = probe
    works, problem = _hook_finds(project, question, record_id)
    if not works:
        print(f"Set up, but the automatic search did not work: {problem}\n"
              f"Command: {pinned_command(archive)} hook prompt --harness claude", file=sys.stderr)
        return 1
    print(f"\nWorking. Asked \"{question}\" and the automatic search found it.")
    print("Next: start a new Claude Code session in this project and ask it something.")
    if _needs_root_variable(project, archive):
        print("Before using oldhand in your own terminal here, point it at this archive:\n"
              f"  export OLDHAND_ROOT={shell_word(archive.as_posix())}")
    print("To undo: oldhand setup claude --undo --apply (your notes stay).")
    return 0
