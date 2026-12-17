import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from oldhand.ignore import IgnoreRules, load_ignore, parse_patterns  # noqa: E402


class IgnorePatternTests(unittest.TestCase):
    def rules(self, text):
        return IgnoreRules(Path("/archive"), parse_patterns(text))

    def test_comments_blanks_negation_and_slashes_are_normalised(self):
        self.assertEqual(
            parse_patterns("# note\n\n/Secret/\n./backups/\n!keep\n  scratch  \n.\n/\nlogs/\n"),
            ("/Secret", "/backups", "scratch", "logs"))

    def test_leading_slash_anchors_a_single_name_to_the_root(self):
        rules = self.rules("/tool\n")
        self.assertTrue(rules.matches_relative("tool"))
        self.assertTrue(rules.matches_relative("tool/memory/a.md"))
        self.assertFalse(rules.matches_relative("memory/tool/a.md"))
        unanchored = self.rules("tool/\n")
        self.assertTrue(unanchored.matches_relative("memory/tool/a.md"))

    def test_slash_pattern_matches_path_and_descendants_only_from_root(self):
        rules = self.rules("projects/private\n")
        self.assertTrue(rules.matches_relative("projects/private"))
        self.assertTrue(rules.matches_relative("projects/private/memory/a.md"))
        self.assertFalse(rules.matches_relative("other/projects/private"))
        self.assertFalse(rules.matches_relative("projects/private-two"))

    def test_bare_name_matches_any_component_and_globs_work(self):
        rules = self.rules("drafts\nbackup-*\n")
        self.assertTrue(rules.matches_relative("memory/lessons/drafts/x.md"))
        self.assertTrue(rules.matches_relative("backup-2026/memory"))
        self.assertFalse(rules.matches_relative("memory/draftsman.md"))

    def test_empty_rules_and_paths_outside_root_never_match(self):
        self.assertFalse(IgnoreRules(Path("/archive")).matches(Path("/archive/x")))
        rules = self.rules("*\n")
        self.assertFalse(rules.matches(Path("/elsewhere/x")))
        self.assertFalse(rules.matches_relative(""))

    def test_missing_or_undecodable_file_means_no_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse(load_ignore(root))
            (root / ".oldhandignore").write_bytes(b"\xff\xfe\x00bad")
            self.assertFalse(load_ignore(root))


class IgnoreCliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "archive"
        (self.root / "memory").mkdir(parents=True)
        self.env = {k: v for k, v in os.environ.items() if k != "OLDHAND_ROOT"}
        self.env["HOME"] = str(self.root.parent / "home")
        Path(self.env["HOME"]).mkdir()
        self.env["USERPROFILE"] = self.env["HOME"]
        self.env["PYTHONDONTWRITEBYTECODE"] = "1"
        self.env["PYTHONPATH"] = str(REPO / "src")

    def oldhand(self, *args):
        return subprocess.run(
            [sys.executable, "-B", "-m", "oldhand.cli", "--root", str(self.root), *args],
            capture_output=True, text=True, encoding="utf-8", env=self.env)

    def record(self, directory, name, **changes):
        meta = dict(schema_version=1, id=name, type="lesson", status="current",
                    importance="normal", scope="repository", risk="low",
                    durability="long_lived", evidence="verified", topics=["testing"],
                    created_at="2026-09-17T00:00:00+00:00",
                    updated_at="2026-09-17T00:00:00+00:00", relations={})
        meta.update(changes)
        path = directory / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("---\n" + yaml.safe_dump(meta) + "---\n\n# " + name +
                        "\n\n## Summary\n\n" + name + " summary about gateway retries.\n\n"
                        "## Knowledge\n\n" + name + " knowledge about gateway retries.\n",
                        encoding="utf-8")
        return path

    def test_ignored_collection_is_not_discovered_validated_or_searched(self):
        self.record(self.root / "memory", "keeper")
        hidden = self.root / "private" / "memory"
        self.record(hidden, "hidden_good")
        self.record(hidden, "hidden_bad", schema_version="v1")

        result = self.oldhand("validate")
        self.assertEqual(result.returncode, 1)
        self.assertIn("hidden_bad", result.stdout)

        (self.root / ".oldhandignore").write_text("# excluded project\nprivate/\n", encoding="utf-8")
        result = self.oldhand("validate")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("hidden", result.stdout)

        result = self.oldhand("collections")
        self.assertNotIn("private", result.stdout)
        result = self.oldhand("search", "gateway retries")
        self.assertIn("keeper", result.stdout)
        self.assertNotIn("hidden_good", result.stdout)

    def test_write_commands_work_when_the_only_invalid_record_is_ignored(self):
        self.record(self.root / "memory", "keeper")
        self.record(self.root / "private" / "memory", "hidden_bad", schema_version="v1")
        self.assertNotEqual(self.oldhand("status", "keeper", "historical").returncode, 0)

        (self.root / ".oldhandignore").write_text("private\n", encoding="utf-8")
        result = self.oldhand("status", "keeper", "historical")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("status: historical", (self.root / "memory" / "keeper.md").read_text(encoding="utf-8"))

    def test_ignored_folder_inside_root_memory_and_index_refreshes_on_edit(self):
        self.record(self.root / "memory", "keeper")
        self.record(self.root / "memory" / "scratch", "draft_note")
        self.assertEqual(self.oldhand("rebuild").returncode, 0)
        self.assertIn("draft_note", self.oldhand("search", "gateway retries").stdout)

        # No rebuild in between: the changed ignore file alone must make the
        # index stale so the next search no longer returns the ignored record.
        (self.root / ".oldhandignore").write_text("memory/scratch\n", encoding="utf-8")
        result = self.oldhand("search", "gateway retries")
        self.assertIn("keeper", result.stdout)
        self.assertNotIn("draft_note", result.stdout)

        (self.root / ".oldhandignore").unlink()
        self.assertIn("draft_note", self.oldhand("search", "gateway retries").stdout)

    def test_backup_copy_of_memory_is_skipped_by_glob(self):
        self.record(self.root / "memory", "keeper")
        self.record(self.root / "backups" / "copy-2026" / "memory", "keeper")
        self.assertEqual(self.oldhand("validate").returncode, 1)  # duplicate id

        (self.root / ".oldhandignore").write_text("backups/*\n", encoding="utf-8")
        result = self.oldhand("validate")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
