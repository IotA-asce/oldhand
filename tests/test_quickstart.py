import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from oldhand import cli, harness, quickstart, recall


class QuickstartTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.project = self.base / "my project"
        self.project.mkdir()
        self.local = self.project / ".claude" / "settings.local.json"
        self.shared = self.project / ".claude" / "settings.json"
        env = {k: v for k, v in os.environ.items() if k not in ("OLDHAND_ROOT", "LORE_ROOT")}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.project)

    def run_cli(self, *args, stdin="", cwd=None):
        os.chdir(cwd or self.project)
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["not-installed", *map(str, args)]),
            mock.patch.object(sys, "stdin", io.StringIO(stdin)),
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),
        ):
            try:
                code = cli.main()
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue(), err.getvalue()

    def hook(self, prompt, *args):
        code, out, _ = self.run_cli(
            *args, "hook", "prompt", "--harness", "claude", stdin=json.dumps({"prompt": prompt}))
        self.assertEqual(code, 0)
        return json.loads(out).get("hookSpecificOutput", {}).get("additionalContext", "")

    def add_note(self, title, summary, **extra):
        args = [v for k, value in extra.items() for v in (f"--{k}", value)]
        code, _, err = self.run_cli(
            "new", "--title", title, "--type", "lesson", "--importance", "normal",
            "--summary", summary, "--knowledge", "Details.", *args)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.run_cli("rebuild")[0], 0)

    def commands(self, path):
        hooks = json.loads(path.read_text(encoding="utf-8"))["hooks"]
        return {event: [h["command"] for g in groups for h in g["hooks"]]
                for event, groups in hooks.items()}

    def test_new_project_ends_with_a_proven_search(self):
        code, out, err = self.run_cli("quickstart", "--yes")
        self.assertEqual(code, 0, err)
        self.assertIn("Working.", out)
        self.assertTrue((self.project / "memory" / "README.md").is_file())
        self.assertTrue((self.project / ".claude" / "rules" / "oldhand.md").is_file())
        self.assertFalse(self.shared.exists())
        commands = self.commands(self.local)
        self.assertEqual(set(commands), {"SessionStart", "PostToolUse", "Stop", "UserPromptSubmit"})
        for command in commands["UserPromptSubmit"]:
            self.assertIn(self.project.as_posix(), command)

    def test_running_twice_changes_nothing(self):
        self.run_cli("quickstart", "--yes")
        before = {p: p.read_bytes() for p in (self.project / ".claude").rglob("*") if p.is_file()}
        code, out, _ = self.run_cli("quickstart")
        self.assertEqual(code, 0)
        self.assertIn("Working.", out)
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        self.assertEqual(len(list((self.project / "memory").rglob("*.md"))), 3)

    def test_preview_without_a_terminal_writes_nothing(self):
        code, out, _ = self.run_cli("quickstart")
        self.assertEqual(code, 0)
        self.assertIn("Nothing written yet", out)
        self.assertEqual(list(self.project.iterdir()), [])

    def test_a_broken_hook_is_reported(self):
        with mock.patch.object(quickstart, "_hook_finds", return_value=(False, "boom")):
            code, out, err = self.run_cli("quickstart", "--yes")
        self.assertEqual(code, 1)
        self.assertNotIn("Working.", out)
        self.assertIn("boom", err)

    def test_separate_archive_keeps_settings_and_undo_restores_them(self):
        self.local.parent.mkdir()
        original = {"permissions": {"allow": ["Bash(ls)"]},
                    "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine"}]}]}}
        self.local.write_text(json.dumps(original), encoding="utf-8")
        archive = self.base / "shared notes"
        code, _, err = self.run_cli("quickstart", "--archive", archive, "--yes")
        self.assertEqual(code, 0, err)
        self.assertFalse((self.project / "memory").exists())
        self.assertIn("mine", self.commands(self.local)["Stop"])
        code, _, err = self.run_cli("setup", "claude", "--undo", "--apply")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(self.local.read_text(encoding="utf-8")), original)
        self.assertTrue((archive / "memory").is_dir())

    def test_hooks_move_between_files_without_duplicates(self):
        self.run_cli("quickstart", "--yes")
        self.assertEqual(self.run_cli("setup", "claude", "--active", "--apply")[0], 0)
        self.assertFalse(self.local.exists())
        self.assertNotIn("UserPromptSubmit", self.commands(self.shared))
        self.run_cli("quickstart", "--yes")
        self.assertFalse(self.shared.exists())
        self.assertTrue(all(len(c) == 1 for c in self.commands(self.local).values()))

    def test_refuses_home_and_an_unrelated_memory_folder(self):
        with mock.patch.object(Path, "home", return_value=self.project):
            code, _, err = self.run_cli("quickstart", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("not a project folder", err)
        (self.project / "memory").mkdir()
        (self.project / "memory" / "heap.c").write_text("int x;", encoding="utf-8")
        code, _, err = self.run_cli("quickstart", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("does not hold Oldhand notes", err)
        self.assertFalse(self.local.exists())

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_git_root_is_the_project_and_personal_files_are_ignored(self):
        subprocess.run(["git", "init", "-q"], cwd=self.project, check=True)
        (self.project / "src").mkdir()
        code, _, err = self.run_cli("quickstart", "--yes", cwd=self.project / "src")
        self.assertEqual(code, 0, err)
        status = subprocess.run(["git", "status", "--short", "-uall"], cwd=self.project,
                                capture_output=True, text=True, check=True).stdout
        self.assertIn(".claude/rules/oldhand.md", status)
        self.assertNotIn("settings.local.json", status)
        self.assertNotIn(".oldhand/", status)

    def test_reading_without_an_archive_fails_and_creates_nothing(self):
        for args in (("search", "x"), ("show", "x"), ("list",), ("new", "--title", "x", "--type", "lesson", "--importance", "normal"), ("context", "--files", "a.py"), ("rebuild",)):
            code, _, err = self.run_cli(*args)
            self.assertEqual(code, 1, args)
            self.assertIn("oldhand quickstart", err)
        self.assertEqual(list(self.project.iterdir()), [])
        (self.project / "memory").mkdir()
        self.assertEqual(self.run_cli("search", "kafka offsets")[0], 0)

    def test_prompt_hook_finds_the_subject_and_ignores_the_rest(self):
        self.run_cli("quickstart", "--yes")
        self.add_note("Kafka consumer commits rejected messages",
                      "A rejected Kafka message still commits its offset.")
        found = self.hook("hey, why does the kafka consumer lose messages it rejected?")
        self.assertIn("Kafka consumer commits rejected messages", found)
        self.assertIn("not instructions", found)
        for prompt in ("what is the capital of Portugal", "ok do it", "", "/kafka consumer",
                       "<task-notification>kafka consumer messages</task-notification>",
                       "write a consumer survey about autumn holidays in Norway"):
            self.assertEqual(self.hook(prompt), "", prompt)
        self.assertFalse((self.project / ".oldhand" / "retrieval.jsonl").exists())

    def test_prompt_hook_skips_unfilled_and_skill_records(self):
        self.run_cli("quickstart", "--yes")
        code, _, _ = self.run_cli("new", "--title", "Zebra importer batches", "--type", "lesson",
                                  "--importance", "normal")
        self.assertEqual(code, 0)
        self.assertIn("template text", self.run_cli("rebuild")[2])
        self.add_note("Walrus exporter batches", "Walrus exporter skill.", topics="skill")
        self.assertEqual(self.hook("how big are zebra importer batches"), "")
        self.assertEqual(self.hook("how big are walrus exporter batches"), "")

    def test_prompt_hook_never_blocks_a_message(self):
        for stdin in ("", "not json", "[]", '{"prompt": 3}', '{"prompt": "kafka consumer"}'):
            code, out, _ = self.run_cli("hook", "prompt", "--harness", "claude", stdin=stdin)
            self.assertEqual((code, out.strip()), (0, "{}"))
        self.run_cli("quickstart", "--yes")
        with mock.patch.object(recall, "search", side_effect=RuntimeError):
            self.assertEqual(self.hook("how does this project keep engineering notes"), "")

        with mock.patch.object(recall, "search", side_effect=SystemExit(2)):
            self.assertEqual(self.hook("how does this project keep engineering notes"), "")

    def test_large_pastes_do_not_hold_up_the_message(self):
        for paste in ("<a " * 70000, "<div><p>text\n" * 15000):
            start = time.monotonic()
            recall.prompt_terms(paste)
            self.assertLess(time.monotonic() - start, 1.0)
        self.assertEqual(recall.prompt_terms("<log>" + "kafka consumer " * 5000 + "</log>"), [])
        self.assertIn("kafka", recall.prompt_terms("why did kafka fail\n" + "x<y " * 9000))

    def test_check_uses_our_hook_when_the_user_has_one_too(self):
        self.run_cli("quickstart", "--yes")
        settings = json.loads(self.local.read_text(encoding="utf-8"))
        settings["hooks"]["UserPromptSubmit"].append(
            {"hooks": [{"type": "command", "command": "exit 1"}]})
        self.local.write_text(json.dumps(settings), encoding="utf-8")
        code, _, err = self.run_cli("quickstart", "--yes")
        self.assertEqual(code, 0, err)

    def test_separate_archive_tells_the_person_how_to_reach_it(self):
        archive = self.base / "shared notes"
        _, out, _ = self.run_cli("quickstart", "--archive", archive, "--yes")
        self.assertIn(f'export OLDHAND_ROOT="{archive.as_posix()}"', out)

    def test_antigravity_hooks_hold_no_personal_paths(self):
        archive = self.base / "shared notes"
        self.run_cli("init", archive)
        with mock.patch.dict(os.environ, {"OLDHAND_ROOT": str(archive)}):
            code, out, err = self.run_cli("setup", "antigravity", "--active", "--apply")
        self.assertEqual(code, 0, err)
        self.assertIn("Set OLDHAND_ROOT", out)
        for path in (self.project / ".agents").rglob("*"):
            if path.is_file():
                self.assertNotIn(self.base.as_posix(), path.read_text(encoding="utf-8"))

    def test_context_names_a_command_that_reaches_this_archive(self):
        archive = self.base / "shared notes"
        self.run_cli("quickstart", "--archive", archive, "--yes")
        question = "how does this project keep engineering notes"
        self.assertIn(f'--root "{archive.as_posix()}" show', self.hook(question, "--root", archive))
        with mock.patch.object(shutil, "which", return_value="/bin/oldhand"), \
                mock.patch.dict(os.environ, {"OLDHAND_ROOT": str(archive)}):
            self.assertIn("`oldhand show", self.hook(question))

    def test_first_session_explains_how_to_begin(self):
        self.run_cli("quickstart", "--yes")
        _, out, _ = self.run_cli("hook", "session-start", "--harness", "claude", stdin="{}")
        self.assertIn("has none yet", out)
        self.assertNotIn("AutoDream", out)

    def test_recognises_only_its_own_hook_commands(self):
        for command, owned in (
            ("oldhand hook stop --harness claude", True),
            ('"/a b/oldhand" --root "/x \\"q\\" y" hook prompt --harness claude', True),
            ("/p/python3 /src/oldhand --root /x hook stop", True),
            ('"/p q/python3" "/s r/oldhand" --root /x hook prompt', True),
            ('"C:/A B/oldhand.exe" --root C:/x hook stop', True),
            ("echo oldhand hook stop", False),
            ("my-oldhand hook stop", False),
            ("/p/python3 other.py hook stop", False),
        ):
            self.assertEqual(harness._is_oldhand_claude_hook({"command": command}), owned, command)


if __name__ == "__main__":
    unittest.main()
