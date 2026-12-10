import contextlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import yaml

REPO = Path(__file__).resolve().parents[1]
CLI = ["-m", "oldhand.cli"]
INSTALL_PY = REPO / "tools" / "install.py"


class E2ETestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.archive = self.root / "archive"
        (self.archive / "memory").mkdir(parents=True)
        self.env = {k: v for k, v in os.environ.items() if k != "OLDHAND_ROOT"}
        self.env["HOME"] = str(self.root / "home")
        Path(self.env["HOME"]).mkdir()
        if os.name == "posix":
            self.env["PATH"] = "/usr/bin:/bin"
            self.env["SHELL"] = "/bin/zsh"
        self.env["USERPROFILE"] = self.env["HOME"]
        self.env["PYTHONDONTWRITEBYTECODE"] = "1"

    def oldhand(self, *args):
        return subprocess.run(
            [sys.executable, "-B", *CLI, "--root", str(self.archive), *args],
            capture_output=True, text=True, encoding="utf-8", env=self.env)

    def record(self, name, **changes):
        meta = dict(schema_version=1, id=name, type="lesson", status="current",
                    importance="normal", scope="repository", risk="low",
                    durability="long_lived", evidence="verified", topics=["testing"],
                    created_at="2026-09-17T00:00:00+00:00",
                    updated_at="2026-09-17T00:00:00+00:00", relations={})
        meta.update(changes)
        path = self.archive / "memory" / f"{name}.md"
        path.write_text("---\n" + yaml.safe_dump(meta) + "---\n\n# " + name +
                        "\n\n## Summary\n\n" + name + " summary about database retries.\n\n"
                        "## Knowledge\n\n" + name + " knowledge: the gateway retries and 认证.\n",
                        encoding="utf-8")
        return path


class EvalCliTests(E2ETestCase):
    def setUp(self):
        super().setUp()
        self.target = self.record("gateway")
        self.record("searchable")
        self.assertEqual(self.oldhand("rebuild").returncode, 0)
        self.queries = self.archive / "eval/queries.jsonl"
        self.queries.parent.mkdir()
        self.baseline = self.archive / "eval/runs/baseline.json"

    def save_baseline(self):
        result = self.oldhand("eval", "--save", "baseline")
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(self.baseline.read_text(encoding="utf-8"))

    def test_equivalent_set_survives_reordering_and_formatting(self):
        self.queries.write_text(
            '{"q":"gateway","expect":["absent"]}\n'
            '{"q":"gateway","expect":"gateway"}\n', encoding="utf-8")
        baseline = self.save_baseline()
        self.assertRegex(baseline["eval_set_sha256"], r"^[0-9a-f]{64}$")

        self.queries.write_bytes(
            b'# comment\r\n{ "expect": ["gateway"], "q": "gateway" }\r\n'
            b'\r\n{ "q": "gateway", "expect": ["absent"] }\r\n')
        result = self.oldhand("eval", "--against", "baseline", "--save", "reordered")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("vs 'baseline'", result.stdout)
        saved = json.loads(self.baseline.with_name("reordered.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["eval_set_sha256"], baseline["eval_set_sha256"])
        self.assertFalse((self.archive / ".oldhand/retrieval.jsonl").exists())

    def test_changed_questions_and_answer_keys_block_comparison(self):
        self.queries.write_text('{"q":"gateway","expect":"gateway"}\n', encoding="utf-8")
        self.save_baseline()
        original = self.baseline.read_bytes()
        for case in ({"q": "searchable", "expect": "gateway"},
                     {"q": "gateway", "expect": "searchable"}):
            with self.subTest(case=case):
                self.queries.write_text(json.dumps(case) + "\n", encoding="utf-8")
                result = self.oldhand("eval", "--against", "baseline", "--save", "baseline")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("evaluation set differs", result.stderr.lower())
                self.assertNotIn("vs 'baseline'", result.stdout)
                self.assertEqual(self.baseline.read_bytes(), original)

    def test_matching_and_legacy_sets_still_report_regressions(self):
        self.queries.write_text('{"q":"gateway","expect":"gateway"}\n', encoding="utf-8")
        baseline = self.save_baseline()
        self.target.unlink()
        self.assertEqual(self.oldhand("rebuild").returncode, 0)
        result = self.oldhand("eval", "--against", "baseline")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("ranked worse", result.stdout)
        self.assertNotIn("unknown", result.stderr.lower())

        baseline.pop("eval_set_sha256")
        self.baseline.write_text(json.dumps(baseline), encoding="utf-8")
        legacy = self.oldhand("eval", "--against", "baseline")
        self.assertEqual(legacy.returncode, 1, legacy.stderr)
        self.assertIn("evaluation-set provenance is unknown", legacy.stderr.lower())
        self.assertIn("ranked worse", legacy.stdout)


class ObsidianCliTests(E2ETestCase):
    def test_obsidian_stays_current_through_authoring_commands(self):
        from oldhand.records import parse_record
        self.record("first")
        self.record("target")
        result = self.oldhand("obsidian")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("original", result.stdout)
        result = self.oldhand("new", "--id", "new-note", "--title", "New note",
                              "--type", "lesson", "--importance", "normal",
                              "--topics", "new-topic", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        created = self.archive / json.loads(result.stdout)["path"]
        self.assertIn("## Obsidian graph", created.read_text(encoding="utf-8"))
        self.assertEqual(self.oldhand("relate", "first", "depends_on", "target").returncode, 0)
        first = self.archive / "memory/first.md"
        self.assertIn("[target](target.md)", first.read_text(encoding="utf-8"))
        self.assertEqual(self.oldhand("rename", "target", "renamed").returncode, 0)
        self.assertEqual(parse_record(first)["relations"], {"depends_on": ["renamed"]})
        self.assertIn("[target](target.md)", first.read_text(encoding="utf-8"))
        self.assertEqual(self.oldhand("topic", "first", "--add", "new-topic").returncode, 0)
        self.assertIn("new-topic", first.read_text(encoding="utf-8").split("## Obsidian graph")[1])
        self.assertEqual(self.oldhand("unrelate", "first", "depends_on", "renamed").returncode, 0)
        self.assertNotIn("[target](target.md)", first.read_text(encoding="utf-8"))
        self.assertEqual(self.oldhand("supersede", "first", "--by", "renamed").returncode, 0)
        self.assertIn("**supersedes**", (self.archive / "memory/target.md").read_text(encoding="utf-8"))
        self.assertIn("superseded", (self.archive / "HOME.md").read_text(encoding="utf-8"))
        result = self.oldhand("validate", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["valid"])

    def test_obsidian_rebuild_follows_manually_renamed_files(self):
        source = self.record("source", relations={"related_to": ["target"]})
        target = self.record("target")
        self.assertEqual(self.oldhand("obsidian").returncode, 0)
        renamed = target.rename(target.with_name("Target with spaces.md"))
        result = self.oldhand("rebuild")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Target%20with%20spaces.md", source.read_text(encoding="utf-8"))
        self.assertNotIn("](target.md)", source.read_text(encoding="utf-8"))
        self.assertIn("## Obsidian graph", renamed.read_text(encoding="utf-8"))


class CoreCliTests(E2ETestCase):
    def test_validation_rejects_and_rebuild_fails_open(self):
        self.record("good")
        bad_version = self.record("badver", schema_version="v1")
        bad_relation = self.record("badrel", relations={"supersedes": 123})
        result = self.oldhand("validate")
        self.assertEqual(result.returncode, 1)
        for path in (bad_version, bad_relation):
            self.assertIn(path.name, result.stdout)
        result = self.oldhand("rebuild")
        self.assertEqual(result.returncode, 0)
        result = self.oldhand("search", "database")
        self.assertIn("good", result.stdout)
        self.assertNotIn("badver", result.stdout)
        self.assertNotIn("badrel", result.stdout)

    def test_validate_json_is_machine_readable(self):
        self.record("good")
        result = self.oldhand("validate", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["valid"])
        self.assertEqual(payload["record_count"], 1)

    def test_unicode_query_finds_record(self):
        self.record("good")
        self.oldhand("rebuild")
        result = self.oldhand("search", "认证")
        self.assertIn("id: good", result.stdout)

    def test_same_second_edit_and_rename_are_reindexed(self):
        path = self.record("good")
        self.oldhand("rebuild")
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("database retries", "index pool exhaustion"),
                        encoding="utf-8")
        os.utime(path, (1000000, 1000000))
        result = self.oldhand("search", "exhaustion")
        self.assertIn("id: good", result.stdout)
        renamed = path.with_name("renamed.md")
        renamed.write_text(text.replace("id: good", "id: renamed"), encoding="utf-8")
        os.utime(renamed, (1000000, 1000000))
        path.unlink()
        result = self.oldhand("search", "认证")
        self.assertIn("id: renamed", result.stdout)

    def test_wiped_index_metadata_self_repairs(self):
        self.record("good")
        self.oldhand("rebuild")
        db = self.archive / ".oldhand" / "oldhand.db"
        with contextlib.closing(sqlite3.connect(db)) as con:
            con.execute("DROP TABLE index_meta")
            con.commit()
        result = self.oldhand("search", "认证")
        self.assertEqual(result.returncode, 0)
        self.assertIn("id: good", result.stdout)

    def test_no_staging_file_left_after_rebuild(self):
        self.record("good")
        self.oldhand("rebuild")
        self.assertTrue((self.archive / ".oldhand" / "oldhand.db").exists())
        self.assertEqual(list((self.archive / ".oldhand").glob("*.building*")), [])

    def test_metrics_full_survives_without_current_records(self):
        self.record("gone", status="superseded")
        result = self.oldhand("metrics", "--full")
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("N/A", result.stdout)

    def test_metrics_date_range_exports_window_and_preserves_legacy_rows(self):
        self.record("sample")
        self.assertEqual(self.oldhand("rebuild").returncode, 0)
        original_export = self.root / "original.json"
        self.assertEqual(self.oldhand("metrics", "--export", str(original_export)).returncode, 0)
        current = json.loads(original_export.read_text(encoding="utf-8"))["latest"]
        legacy = dict(current, schema=1, captured_at="2026-09-17T23:00:00-07:00")
        legacy.pop("oldhand_version")
        legacy["lore_version"] = "0.4.3"
        legacy["platform"] = "Windows"
        legacy["retrieval"] = {
            key: current["retrieval"][key] for key in (
                "searches", "shows", "active_days", "searches_per_active_day",
                "zero_result_rate", "distinct_records_returned", "coverage", "open_rate",
            )
        }
        schema_two = dict(current, captured_at="2026-09-20T01:00:00+05:30")
        outside = dict(current, captured_at="2026-09-21T00:00:00+00:00")
        duplicate = dict(legacy, captured_at="2026-09-17T12:00:00-07:00")
        history = self.archive / "metrics" / "daily.jsonl"
        history.write_text(
            "\n".join(json.dumps(row) for row in (schema_two, duplicate, outside, legacy))
            + "\n", encoding="utf-8",
        )
        log = self.archive / ".oldhand" / "retrieval.jsonl"
        events = [
            {"action": "search", "at": "2026-09-16T23:59:59-07:00", "returned": ["sample"]},
            {"action": "search", "at": "2026-09-17", "returned": []},
            {"action": "search", "at": "2026-09-20T23:59:59-07:00",
             "returned": ["sample"], "query": "private fixture text"},
            {"action": "show", "at": "2026-09-21T00:00:00+05:30", "returned": ["sample"]},
        ]
        log.write_text("\n".join(map(json.dumps, events)) + "\ninvalid\n\n", encoding="utf-8")
        window = ("--since", "2026-09-17", "--until", "2026-09-20")
        export = self.root / "window.json"

        result = self.oldhand("metrics", *window, "--export", str(export))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("collapsed 1 duplicate", result.stderr)
        raw = export.read_text(encoding="utf-8")
        bundle = json.loads(raw)
        self.assertEqual(bundle["metrics_schema"], 2)
        self.assertEqual(bundle["days"], 2)
        self.assertEqual(bundle["history"], [legacy, schema_two])
        self.assertEqual(bundle["latest"]["retrieval"]["searches"], 3)
        self.assertEqual(bundle["latest"]["retrieval"]["malformed_events"], 1)
        self.assertEqual(bundle["latest"]["retrieval"]["blank_lines"], 1)
        scoped = bundle["observation_window"]["retrieval"]
        self.assertEqual((scoped["searches"], scoped["shows"], scoped["active_days"]), (2, 0, 2))
        self.assertEqual((scoped["zero_result_rate"], scoped["open_rate"]), (0.5, 0.0))
        self.assertEqual((scoped["first_event_date"], scoped["last_event_date"]),
                         ("2026-09-17", "2026-09-20"))
        self.assertEqual(bundle["snapshot_coverage"], {
            "start_date": "2026-09-17", "end_date": "2026-09-20", "calendar_days": 4,
            "snapshot_days": 2, "unknown_days": 2,
            "missing_ranges": [{"start_date": "2026-09-18", "end_date": "2026-09-19"}],
        })
        self.assertNotIn("private fixture text", raw)
        self.assertNotIn('"sample"', raw)
        stored = [json.loads(line) for line in history.read_text(encoding="utf-8").splitlines()]
        for row in (legacy, schema_two, outside):
            self.assertIn(row, stored)

        result = self.oldhand("metrics", *window)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("2/4 calendar days with a snapshot; 2 unknown", result.stdout)
        self.assertIn("2026-09-18 to 2026-09-19", result.stdout)
        self.assertIn("2 over 2 day(s)", result.stdout)

    def test_metrics_date_range_validation_and_missing_coverage(self):
        for bounds in (
            ("--since", "2026-09-18"),
            ("--since", "2026-09-18", "--until", "2026-09-17"),
            ("--since", "2026-02-30", "--until", "2026-09-17"),
            ("--since", "20260917", "--until", "2026-09-17"),
        ):
            with self.subTest(bounds=bounds):
                result = self.oldhand("metrics", *bounds)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("error:", result.stderr)
        self.assertFalse((self.archive / "metrics").exists())

        unbounded = self.root / "unbounded.json"
        result = self.oldhand("metrics", "--export", str(unbounded))
        self.assertEqual(result.returncode, 0, result.stderr)
        bundle = json.loads(unbounded.read_text(encoding="utf-8"))
        self.assertNotIn("observation_window", bundle)
        self.assertIsNone(bundle["snapshot_coverage"]["calendar_days"])
        self.assertIsNone(bundle["snapshot_coverage"]["unknown_days"])

        result = self.oldhand("metrics", "--since", "0001-01-01", "--until", "0001-01-01")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("0/1 calendar days with a snapshot; 1 unknown", result.stdout)
        self.assertIn("retrieval log      missing", result.stdout)

    def test_daily_metrics_include_each_completed_command(self):
        self.record("good")
        first = self.oldhand("search", "database")
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self.oldhand("search", "gateway")
        self.assertEqual(second.returncode, 0, second.stderr)
        lines = (self.archive / "metrics" / "daily.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        snapshot = json.loads(lines[0])
        self.assertEqual(snapshot["retrieval"]["searches"], 2)

    def test_new_record_topics_round_trip(self):
        result = self.oldhand("new", "--title", "Hostile topics", "--type", "lesson",
                           "--importance", "normal",
                           "--topics", "on, null, api: gateway, *backend")
        self.assertEqual(result.returncode, 0, result.stderr)
        created = self.archive / "memory" / "lessons" / "hostile-topics.md"
        text = created.read_text(encoding="utf-8")
        self.assertEqual(text.count("topics:"), 1)
        meta = yaml.safe_load(text.split("---\n")[1])
        self.assertEqual(meta["topics"],
                         ["on", "null", "api: gateway", "*backend"])

    def test_init_command_creates_archive(self):
        target = self.root / "new-archive"
        result = subprocess.run(
            [sys.executable, "-B", *CLI, "init", str(target), "--json"],
            capture_output=True, text=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["created"])
        self.assertTrue((target / "memory" / "README.md").exists())

    def test_run_start_creates_structured_trace(self):
        result = self.oldhand("run-start", "--id", "planner-run", "--task", "Tune planner",
                           "--evaluator", "bench-v2", "--workers", "3", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        trace = json.loads((self.archive / payload["path"]).read_text(encoding="utf-8"))
        self.assertEqual((trace["id"], trace["max_workers"]), ("planner-run", 3))

    def test_attempt_add_records_parent_and_proposal(self):
        self.oldhand("run-start", "--id", "run", "--task", "Tune",
                  "--evaluator", "bench")
        result = self.oldhand("attempt-add", "run", "--id", "branch-a",
                           "--parent", "root", "--proposal", "Try an index", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        node = json.loads(result.stdout)["node"]
        self.assertEqual((node["id"], node["parent_id"]), ("branch-a", "root"))

    def test_attempt_evaluate_records_evidence(self):
        self.oldhand("run-start", "--id", "run", "--task", "Tune", "--evaluator", "bench")
        self.oldhand("attempt-add", "run", "--id", "a", "--parent", "root",
                  "--proposal", "Try it")
        result = self.oldhand("attempt-evaluate", "run", "a", "--score", "8.5",
                           "--correct", "--outcome", "success", "--cost", "2", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        evaluation = json.loads(result.stdout)["evaluation"]
        self.assertEqual((evaluation["score"], evaluation["cost"]), (8.5, 2))

    def test_run_finish_and_validate(self):
        self.oldhand("run-start", "--id", "run", "--task", "Tune", "--evaluator", "bench")
        self.oldhand("attempt-add", "run", "--id", "a", "--parent", "root",
                  "--proposal", "Try it")
        self.oldhand("attempt-evaluate", "run", "a", "--score", "8", "--correct",
                  "--outcome", "success")
        finished = self.oldhand("run-finish", "run", "--json")
        self.assertEqual(finished.returncode, 0, finished.stderr)
        self.assertTrue(json.loads(finished.stdout)["completed"])
        checked = self.oldhand("run-validate", "--json")
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertTrue(json.loads(checked.stdout)["valid"])

    def test_runs_and_run_show_json(self):
        self.oldhand("run-start", "--id", "run", "--task", "Tune", "--evaluator", "bench")
        self.oldhand("attempt-add", "run", "--id", "a", "--parent", "root",
                  "--proposal", "Try it")
        self.oldhand("attempt-evaluate", "run", "a", "--score", "8", "--correct",
                  "--outcome", "success")
        catalog = self.oldhand("runs", "--status", "active", "--json")
        self.assertEqual(json.loads(catalog.stdout)["runs"][0]["id"], "run")
        detail = self.oldhand("run-show", "run", "--json")
        self.assertEqual(json.loads(detail.stdout)["tree"][0]["id"], "a")

    def test_replay_command_reveals_prefix(self):
        self.oldhand("run-start", "--id", "run", "--task", "Tune", "--evaluator", "bench")
        for node, parent, score in (("a", "root", "5"), ("a2", "a", "8")):
            self.oldhand("attempt-add", "run", "--id", node, "--parent", parent,
                      "--proposal", node)
            self.oldhand("attempt-evaluate", "run", node, "--score", score, "--correct",
                      "--outcome", "success")
        self.oldhand("run-finish", "run")
        result = self.oldhand("replay", "run", "--policy", "depth", "--budget", "2", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["revealed"], ["a", "a2"])

        scored = self.oldhand("replay", "run", "--policy", "depth", "--budget", "2",
                           "--workers", "2", "--beta-cost", "1",
                           "--beta-parallel", "2", "--json")
        payload = json.loads(scored.stdout)
        self.assertIn("objective", payload)
        self.assertLessEqual(payload["workers"], 2)

    def test_policy_compare_uses_holdout_runs(self):
        for run_id in ("run1", "run2"):
            self.oldhand("run-start", "--id", run_id, "--task", "Tune",
                      "--evaluator", "bench")
            self.oldhand("attempt-add", run_id, "--id", "a", "--parent", "root",
                      "--proposal", "a")
            self.oldhand("attempt-evaluate", run_id, "a", "--score", "5", "--correct",
                      "--outcome", "success")
            self.oldhand("run-finish", run_id)
        result = self.oldhand("policy-compare", "depth", "--incumbent", "breadth",
                           "--budget", "1", "--holdout", "1",
                           "--evaluator", "bench", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["holdout_runs"], ["run2"])
        self.assertEqual(len(payload["comparisons"]), 2)

    def test_explore_context_preserves_independent_branch(self):
        self.record("guard", type="constraint", importance="critical",
                    risk="critical", durability="invariant")
        self.record("direction", type="decision")
        result = self.oldhand("explore-context", "database retries", "--workers", "2",
                           "--history-branches", "1", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["branches"][1]["mode"], "independent")
        self.assertEqual(payload["branches"][1]["records"], [])
        self.assertEqual(payload["branches"][1]["shared_guardrail_ids"], ["guard"])

    def test_run_distill_publishes_canonical_memory(self):
        self.oldhand("run-start", "--id", "run", "--task", "Tune", "--evaluator", "bench")
        self.oldhand("attempt-add", "run", "--id", "a", "--parent", "root",
                  "--proposal", "Use an indexed lookup", "--artifact-ref", "git:abc")
        self.oldhand("attempt-evaluate", "run", "a", "--score", "9", "--correct",
                  "--outcome", "success", "--diagnostics-ref", "results/a.json")
        self.oldhand("run-finish", "run")
        result = self.oldhand("run-distill", "run", "a", "--id", "indexed-lookup",
                           "--title", "Use indexed lookup", "--type", "lesson",
                           "--importance", "normal", "--topics", "database,performance",
                           "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)
        record = self.archive / receipt["path"]
        text = record.read_text(encoding="utf-8")
        self.assertIn("evidence: verified", text)
        self.assertIn("experience/runs/run.json", text)

    def test_new_json_output(self):
        result = self.oldhand("new", "--title", "JSON record", "--type", "lesson",
                           "--importance", "normal", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["created"])
        self.assertEqual(payload["id"], "lore_json_record")

    def test_new_explicit_id(self):
        result = self.oldhand("new", "--id", "stable.record-id", "--title", "Stable id",
                           "--type", "lesson", "--importance", "normal", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["id"], "stable.record-id")

    def test_new_dry_run_json_writes_nothing(self):
        result = self.oldhand("new", "--title", "Preview record", "--type", "lesson",
                           "--importance", "normal", "--dry-run", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["created"])
        self.assertTrue(payload["dry_run"])
        self.assertIn("# Preview record", payload["content"])
        self.assertFalse((self.archive / "memory" / "lessons" / "preview-record.md").exists())

    def test_relate_command_updates_canonical_record(self):
        source = self.record("source")
        self.record("target")
        result = self.oldhand("relate", "source", "depends_on", "target")
        self.assertEqual(result.returncode, 0, result.stderr)
        meta = yaml.safe_load(source.read_text(encoding="utf-8").split("---\n")[1])
        self.assertEqual(meta["relations"], {"depends_on": ["target"]})

    def test_supersede_command_updates_old_and_new_records(self):
        old = self.record("old")
        new = self.record("new")
        result = self.oldhand("supersede", "old", "--by", "new")
        self.assertEqual(result.returncode, 0, result.stderr)
        old_meta = yaml.safe_load(old.read_text(encoding="utf-8").split("---\n")[1])
        new_meta = yaml.safe_load(new.read_text(encoding="utf-8").split("---\n")[1])
        self.assertEqual(old_meta["status"], "superseded")
        self.assertEqual(new_meta["relations"]["supersedes"], ["old"])

    def test_status_command_updates_record(self):
        path = self.record("record")
        result = self.oldhand("status", "record", "resolved")
        self.assertEqual(result.returncode, 0, result.stderr)
        meta = yaml.safe_load(path.read_text(encoding="utf-8").split("---\n")[1])
        self.assertEqual(meta["status"], "resolved")

        result = self.oldhand("status", "record", "superseded")
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid choice", result.stderr)

    def test_search_json_output(self):
        self.record("good")
        result = self.oldhand("search", "database", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["results"][0]["id"], "good")

    def test_show_json_output(self):
        self.record("good")
        result = self.oldhand("show", "good", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["id"], "good")
        self.assertEqual(payload["topics"], ["testing"])
        self.assertIn("gateway retries", payload["body"])

    def test_list_json_and_positive_limit(self):
        self.record("good")
        result = self.oldhand("list", "--json", "--type", "lesson", "--topic", "testing")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["records"][0]["id"], "good")

        result = self.oldhand("list", "--limit", "0")
        self.assertEqual(result.returncode, 2)
        self.assertIn("positive integer", result.stderr)

    def test_list_selects_retired_status(self):
        self.record("old", status="deprecated")
        result = self.oldhand("list", "--status", "deprecated", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual([record["id"] for record in payload["records"]], ["old"])

    def test_list_selects_importance(self):
        self.record("normal", importance="normal")
        self.record("critical", importance="critical")
        result = self.oldhand("list", "--importance", "critical", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual([item["id"] for item in payload["records"]], ["critical"])

    def test_backlinks_json(self):
        self.record("source", relations={"depends_on": ["target"]})
        self.record("target")
        result = self.oldhand("backlinks", "target", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["incoming"][0]["id"], "source")

    def test_rename_command_updates_backlinks(self):
        self.record("source", relations={"related_to": ["old"]})
        self.record("old")
        result = self.oldhand("rename", "old", "renamed")
        self.assertEqual(result.returncode, 0, result.stderr)
        graph = self.oldhand("backlinks", "renamed", "--json")
        self.assertEqual(json.loads(graph.stdout)["incoming"][0]["id"], "source")

    def test_topic_command_curates_topics(self):
        path = self.record("record")
        result = self.oldhand("topic", "record", "--add", "api-gateway")
        self.assertEqual(result.returncode, 0, result.stderr)
        meta = yaml.safe_load(path.read_text(encoding="utf-8").split("---\n")[1])
        self.assertIn("api-gateway", meta["topics"])

    def test_classify_command_updates_metadata(self):
        path = self.record("record")
        result = self.oldhand("classify", "record", "--importance", "critical",
                           "--scope", "workspace")
        self.assertEqual(result.returncode, 0, result.stderr)
        meta = yaml.safe_load(path.read_text(encoding="utf-8").split("---\n")[1])
        self.assertEqual((meta["importance"], meta["scope"]), ("critical", "workspace"))

    def test_compact_command_retires_sources(self):
        self.record("target")
        source = self.record("source")
        preview = self.oldhand("compact", "--into", "target", "source", "--dry-run", "--json")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertTrue(json.loads(preview.stdout)["dry_run"])
        result = self.oldhand("compact", "--into", "target", "source")
        self.assertEqual(result.returncode, 0, result.stderr)
        meta = yaml.safe_load(source.read_text(encoding="utf-8").split("---\n")[1])
        self.assertEqual(meta["status"], "superseded")

    def test_new_expires_at_and_search_expand_cli(self):
        bad = self.oldhand(
            "new", "--id", "bad_exp", "--title", "Bad expiry",
            "--type", "lesson", "--importance", "normal",
            "--expires-at", "invalid-date",
        )
        self.assertEqual(bad.returncode, 2)

        exp_rec = self.oldhand(
            "new", "--id", "temp_note", "--title", "Temporary cache pin",
            "--type", "lesson", "--importance", "normal", "--topics", "cache",
            "--expires-at", "2020-01-01",
            "--summary", "Temporary workaround for cache invalidation.",
            "--knowledge", "Temporary cache workaround details.",
        )
        self.assertEqual(exp_rec.returncode, 0, exp_rec.stderr)

        cause = self.oldhand(
            "new", "--id", "cache_cause", "--title", "Shared cache key collision",
            "--type", "constraint", "--importance", "high", "--topics", "cache",
            "--summary", "Shared Redis prefix collides across tenants.",
            "--knowledge", "Always prefix tenant IDs in Redis keys.",
        )
        self.assertEqual(cause.returncode, 0, cause.stderr)

        symptom = self.oldhand(
            "new", "--id", "cache_symptom", "--title", "Stale profile bleed",
            "--type", "incident", "--importance", "high", "--topics", "cache",
            "--summary", "Users observed another profile during login.",
            "--knowledge", "Profile cache leaked across concurrent logins.",
        )
        self.assertEqual(symptom.returncode, 0, symptom.stderr)
        self.assertEqual(self.oldhand("rebuild").returncode, 0)
        self.assertEqual(self.oldhand("relate", "cache_symptom", "caused_by", "cache_cause").returncode, 0)

        # Default search excludes expired temp_note
        res = self.oldhand("search", "cache invalidation", "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn("temp_note", [r["id"] for r in json.loads(res.stdout)["results"]])

        # --expand surfaces cache_cause from cache_symptom
        exp = self.oldhand("search", "profile bleed", "--expand", "--json")
        self.assertEqual(exp.returncode, 0, exp.stderr)
        exp_ids = [r["id"] for r in json.loads(exp.stdout)["results"]]
        self.assertEqual(exp_ids, ["cache_symptom", "cache_cause"])

    def test_anchors_context_git_diff_and_show_section_cli(self):
        src = self.archive / "src" / "payments.py"
        src.parent.mkdir(parents=True)
        src.write_text("def charge(): pass\n", encoding="utf-8")

        created = self.oldhand(
            "new", "--id", "pay_rule", "--title", "Idempotent payment keys",
            "--type", "constraint", "--importance", "high", "--topics", "payments",
            "--anchors", "src/payments.py",
            "--summary", "Always require idempotency keys for payment charges.",
            "--knowledge", "### Key Format\n\nUse UUIDv4 keys per charge attempt.",
        )
        self.assertEqual(created.returncode, 0, created.stderr)
        self.assertEqual(self.oldhand("rebuild").returncode, 0)

        # Anchor add/remove
        add_res = self.oldhand("anchor", "pay_rule", "--add", "src/webhooks.py")
        self.assertEqual(add_res.returncode, 0, add_res.stderr)
        rem_res = self.oldhand("anchor", "pay_rule", "--remove", "src/webhooks.py")
        self.assertEqual(rem_res.returncode, 0, rem_res.stderr)

        # Show --section --json
        sec = self.oldhand("show", "pay_rule", "--section", "Key Format", "--json")
        self.assertEqual(sec.returncode, 0, sec.stderr)
        sec_payload = json.loads(sec.stdout)
        self.assertTrue(sec_payload["partial"])
        self.assertEqual(sec_payload["anchors"], ["src/payments.py"])
        self.assertIn("UUIDv4", sec_payload["matches"][0]["content"])

        # Context --git-diff inside git repo
        git_env = {
            **self.env,
            "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        subprocess.run(["git", "init", "-q"], cwd=self.archive, env=git_env, check=True)
        ctx = self.oldhand("context", "--git-diff", "--json")
        self.assertEqual(ctx.returncode, 0, ctx.stderr)
        ctx_payload = json.loads(ctx.stdout)
        self.assertIn("src/payments.py", ctx_payload["files"])
        self.assertEqual(ctx_payload["results"][0]["id"], "pay_rule")
        self.assertIn("anchor", ctx_payload["results"][0]["match_reasons"])

    def test_eval_provenance_budget_and_feedback_cli(self):
        self.record("gateway_rule")
        self.assertEqual(self.oldhand("rebuild").returncode, 0)

        # Eval provenance baseline
        eval_dir = self.archive / "eval"
        eval_dir.mkdir(exist_ok=True)
        (eval_dir / "queries.jsonl").write_text(
            '{"q":"gateway retries","expect":["gateway_rule"]}\n',
            encoding="utf-8",
        )
        save_res = self.oldhand("eval", "--save", "v1")
        self.assertEqual(save_res.returncode, 0, save_res.stderr)
        cmp_res = self.oldhand("eval", "--against", "v1")
        self.assertEqual(cmp_res.returncode, 0, cmp_res.stderr)
        self.assertIn("fixed-input", cmp_res.stdout)

        # Budgeted search -> budgeted section/full show with attribution
        sr = self.oldhand("search", "gateway retries", "--budget", "250", "--json")
        self.assertEqual(sr.returncode, 0, sr.stderr)
        sr_payload = json.loads(sr.stdout)
        self.assertEqual(sr_payload["count"], 1)
        self.assertIn("event_id", sr_payload)
        self.assertFalse(sr_payload["budget_exceeded"])

        sh = self.oldhand("show", "gateway_rule", "--budget", "250", "--json")
        self.assertEqual(sh.returncode, 0, sh.stderr)
        sh_payload = json.loads(sh.stdout)
        self.assertEqual(sh_payload["from_event_id"], sr_payload["event_id"])

        # Feedback + feedback-summary + usage + metrics export
        fb = self.oldhand(
            "feedback",
            sr_payload["event_id"],
            "--label", "useful",
            "--sufficiency", "summary_sufficient",
            "--changed-task", "yes",
            "--judge", "human",
            "--json",
        )
        self.assertEqual(fb.returncode, 0, fb.stderr)
        self.assertEqual(json.loads(fb.stdout)["label"], "useful")

        fs = self.oldhand("feedback-summary", "--json")
        self.assertEqual(fs.returncode, 0, fs.stderr)
        fs_payload = json.loads(fs.stdout)
        self.assertEqual(fs_payload["judgments"], 1)
        self.assertEqual(fs_payload["useful_rate"], 1.0)

        us = self.oldhand("usage")
        self.assertEqual(us.returncode, 0, us.stderr)
        self.assertIn("rendered output:", us.stdout)

        export_path = self.archive / "metrics_export.json"
        mt = self.oldhand("metrics", "--export", str(export_path))
        self.assertEqual(mt.returncode, 0, mt.stderr)
        exp_payload = json.loads(export_path.read_text(encoding="utf-8"))
        self.assertEqual(exp_payload["latest"]["feedback"]["judgments"], 1)
        self.assertNotIn("gateway_rule", export_path.read_text(encoding="utf-8"))

    def test_legacy_060b3_archive_upgrade_compatibility(self):
        self.record("legacy_rule")
        # Construct legacy 0.6.0b3 index layout (no entry_anchors table, no tokenizer meta)
        db_file = self.archive / ".oldhand" / "oldhand.db"
        db_file.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(db_file)
        try:
            con.executescript(
                """
                CREATE TABLE index_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE collections (id INTEGER PRIMARY KEY, name TEXT, root_path TEXT, kind TEXT);
                CREATE TABLE entries (
                    id TEXT PRIMARY KEY, collection_id INTEGER, path TEXT, title TEXT,
                    entry_type TEXT, status TEXT, importance TEXT, scope TEXT, risk TEXT,
                    durability TEXT, evidence TEXT, created_at TEXT, updated_at TEXT,
                    token_estimate INTEGER, summary TEXT, body TEXT, content_hash TEXT,
                    expires_at TEXT
                );
                CREATE TABLE topics (id INTEGER PRIMARY KEY, collection_id INTEGER, topic_key TEXT, display_name TEXT);
                CREATE TABLE entry_topics (entry_id TEXT, topic_id INTEGER);
                CREATE TABLE relations (source_entry_id TEXT, relation_type TEXT, target_entry_id TEXT);
                CREATE VIRTUAL TABLE entry_fts USING fts5(entry_id UNINDEXED, title, summary, body, topics);
                INSERT INTO index_meta (key, value) VALUES ('schema', '1'), ('oldhand_version', '0.6.0b3'), ('fingerprint', 'stale');
                """
            )
            con.commit()
        finally:
            con.close()

        # Legacy retrieval log (no event_id or output_tokens)
        retrieval_log = self.archive / ".oldhand" / "retrieval.jsonl"
        retrieval_log.write_text(
            json.dumps({
                "at": "2026-11-15T09:30:00+00:00",
                "action": "search",
                "query": "gateway retries",
                "returned": ["legacy_rule"],
            }) + "\n",
            encoding="utf-8",
        )

        # Legacy schema-1 daily metrics row using pre-rename `lore_version`
        metrics_dir = self.archive / "metrics"
        metrics_dir.mkdir(exist_ok=True)
        legacy_snap = {
            "lore_version": "0.4.3",
            "schema": 1,
            "captured_at": "2026-11-15T10:00:00+00:00",
            "python": "3.12.0",
            "platform": "Linux",
            "archive": {
                "records": 1, "collections": 1, "collection_sizes": [1],
                "index_rows": 1, "index_rows_per_record": 1.0, "relations": 0,
                "topics": 1, "invalid_records": 0, "record_tokens": {"min": 20, "p50": 20, "p90": 20, "max": 20},
                "total_tokens": 20, "summary_chars": {"min": 20, "p50": 20, "p90": 20, "max": 20},
                "thin_summaries": 0, "distribution": {},
            },
            "retrieval": {
                "searches": 1, "shows": 0, "active_days": 1, "searches_per_active_day": 1.0,
                "zero_result_rate": 0.0, "distinct_records_returned": 1, "coverage": 1.0,
                "open_rate": 0.0,
            },
        }
        (metrics_dir / "daily.jsonl").write_text(json.dumps(legacy_snap) + "\n", encoding="utf-8")

        # Legacy eval run without eval_set_sha256, corpus_sha256, or ranker_sha256
        eval_dir = self.archive / "eval"
        runs_dir = eval_dir / "runs"
        runs_dir.mkdir(parents=True)
        (eval_dir / "queries.jsonl").write_text(
            '{"q":"gateway retries","expect":["legacy_rule"]}\n',
            encoding="utf-8",
        )
        (runs_dir / "legacy.json").write_text(json.dumps({
            "saved_at": "2026-11-15T10:00:00+00:00",
            "scores": {"recall@1": 1.0, "recall@3": 1.0, "recall@5": 1.0, "mrr": 1.0},
            "results": [{"q": "gateway retries", "expect": ["legacy_rule"], "rank": 1}],
        }), encoding="utf-8")

        self.assertEqual(self.oldhand("validate", "--json").returncode, 0)

        # Auto-rebuilds missing entry_anchors/tokenizer and budgets output cleanly
        sr = self.oldhand("search", "gateway retries", "--budget", "300", "--json")
        self.assertEqual(sr.returncode, 0, sr.stderr)
        sr_payload = json.loads(sr.stdout)
        self.assertEqual([r["id"] for r in sr_payload["results"]], ["legacy_rule"])

        sh = self.oldhand("show", "legacy_rule", "--section", "Knowledge", "--json")
        self.assertEqual(sh.returncode, 0, sh.stderr)
        self.assertTrue(json.loads(sh.stdout)["partial"])

        ev = self.oldhand("eval", "--against", "legacy")
        self.assertEqual(ev.returncode, 0, ev.stderr)
        self.assertIn("legacy baseline", ev.stdout)
        self.assertIn("provenance is unknown", ev.stderr.lower())

        fb = self.oldhand("feedback", sr_payload["event_id"], "--label", "missed", "--judge", "human", "--json")
        self.assertEqual(fb.returncode, 0, fb.stderr)
        prop = self.oldhand("feedback-propose", "--json")
        self.assertEqual(prop.returncode, 0, prop.stderr)
        prop_payload = json.loads(prop.stdout)
        self.assertFalse(prop_payload["mutated"])
        self.assertTrue(prop_payload["proposals"][0]["already_in_eval"])

        us = self.oldhand("usage")
        self.assertEqual(us.returncode, 0, us.stderr)
        self.assertIn("1 legacy event(s)", us.stdout)

        export_path = self.archive / "upgraded_metrics.json"
        mt = self.oldhand("metrics", "--export", str(export_path))
        self.assertEqual(mt.returncode, 0, mt.stderr)
        exported = json.loads(export_path.read_text(encoding="utf-8"))
        self.assertEqual(exported["history"][0]["lore_version"], "0.4.3")
        self.assertEqual(exported["latest"]["retrieval"]["events_without_output_tokens"], 1)
        self.assertEqual(exported["latest"]["feedback"]["judgments"], 1)
        self.assertNotIn("legacy_rule", export_path.read_text(encoding="utf-8"))


@unittest.skipUnless(os.name == "nt", "Native Windows command launcher integration")
class WindowsLauncherTests(E2ETestCase):
    def test_cmd_launcher_executes_unicode_json_and_can_be_reinstalled(self):
        import install
        self.record("good")
        directory = self.root / "bin with spaces"
        directory.mkdir()
        with mock.patch.object(install, "IS_WINDOWS", True):
            launcher = install.write_launcher(directory)
            self.assertTrue(install.owns_launcher(launcher))
            result = subprocess.run(
                [str(launcher), "--root", str(self.archive), "show", "good", "--json"],
                cwd=self.root, env=self.env, capture_output=True, encoding="utf-8", timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("认证", json.loads(result.stdout)["body"])
            install.write_launcher(directory)
            self.assertTrue(install.owns_launcher(launcher))


@unittest.skipUnless(os.name == "posix", "POSIX launcher integration")
class InstallerTests(E2ETestCase):
    def setUp(self):
        super().setUp()
        self.home = Path(self.env["HOME"])
        self.bin_dir = self.home / ".local" / "bin"
        self.rc = self.home / ".zshrc"

    def install(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(INSTALL_PY), *args],
            capture_output=True, text=True, env=self.env)

    def test_install_launcher_and_profile_then_clean_uninstall(self):
        result = self.install(str(self.archive), "--shell-rc")
        self.assertEqual(result.returncode, 0, result.stderr)
        launcher = self.bin_dir / "oldhand"
        self.assertTrue(launcher.exists())
        text = launcher.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#!/bin/sh"))
        self.assertIn("exec ", text)
        self.assertIn("-m oldhand.cli", text)
        self.assertIn("PYTHONPATH=", text)
        profile = self.rc.read_text(encoding="utf-8")
        self.assertIn("export OLDHAND_ROOT=", profile)
        self.assertIn("# added by oldhand tools/install.py", profile)
        self.assertIn("'" + str(self.archive) + "'", profile)
        result = subprocess.run(
            ["/bin/sh", "-c", '. "$1"; exec "$2" stats', "sh",
             str(self.rc), str(launcher)],
            capture_output=True, text=True, env=self.env, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"root: {self.archive}", result.stdout)
        result = self.install(str(self.archive), "--shell-rc", "--uninstall")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(launcher.exists())
        self.assertNotIn("OLDHAND_ROOT", self.rc.read_text(encoding="utf-8"))

    def test_unrelated_launcher_and_profile_lines_are_preserved(self):
        self.bin_dir.mkdir(parents=True)
        unrelated = self.bin_dir / "oldhand"
        unrelated.write_text("#!/bin/sh\necho other\n", encoding="utf-8")
        result = self.install(str(self.archive))
        self.assertEqual(result.returncode, 1)
        self.assertIn("Refusing", result.stderr)
        self.assertEqual(unrelated.read_text(encoding="utf-8"), "#!/bin/sh\necho other\n")
        unrelated.unlink()
        launcher = self.bin_dir / "oldhand"
        self.assertEqual(self.install(str(self.archive), "--shell-rc").returncode, 0)
        self.rc.write_text(
            self.rc.read_text(encoding="utf-8") + "# my stuff\nalias ll='ls -la'\n",
            encoding="utf-8")
        result = self.install(str(self.archive), "--shell-rc", "--uninstall")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(launcher.exists())
        profile = self.rc.read_text(encoding="utf-8")
        self.assertNotIn("OLDHAND_ROOT", profile)
        self.assertIn("# my stuff", profile)
        self.assertIn("alias ll", profile)


if __name__ == "__main__":
    unittest.main()
