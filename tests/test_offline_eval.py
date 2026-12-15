"""Tests for R05 privacy-preserving offline evaluation package."""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
TOOLS_OFFLINE = REPO_ROOT / "tools" / "offline_eval"
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))
if str(TOOLS_OFFLINE) not in sys.path:
    sys.path.insert(0, str(TOOLS_OFFLINE))

from run_offline_eval import run_offline_eval


class OfflineEvalTests(unittest.TestCase):
    def _seed_sensitive_archive(self, root: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, list[str]]:
        archive = root / "secret_work_archive"
        mem = archive / "memory" / "proprietary-proj"
        mem.mkdir(parents=True)
        canaries = [
            "CANARY_SECRET_TOKEN_9911",
            "SECRET_PROJECT_CODENAME_X",
            "canary_record_id_alpha",
            "Confidential Architecture Title",
            "canary_query_phrase_7722",
            "proprietary-proj",
        ]
        for i in range(6):
            rid = f"canary_record_id_{i}" if i > 0 else "canary_record_id_alpha"
            content = f"""---
schema_version: 1
id: {rid}
title: "Confidential Architecture Title {i}"
type: reference
status: current
importance: normal
scope: repository
risk: low
durability: long_lived
evidence: verified
topics:
  - proprietary-proj
created_at: "2026-12-01T10:00:00Z"
updated_at: "2026-12-01T10:00:00Z"
---

## Summary

Contains CANARY_SECRET_TOKEN_9911 and SECRET_PROJECT_CODENAME_X for item {i}.

## Knowledge

Detailed canary_query_phrase_7722 note number {i}.
"""
            (mem / f"rec_{i}.md").write_text(content, encoding="utf-8")

        # Small slice (< 5) that must be suppressed
        queries = [
            {
                "qid": f"q_{i}",
                "query": f"canary_query_phrase_7722 number {i}",
                "collection": "proprietary-proj",
                "acceptable_ids": [f"canary_record_id_{i}" if i > 0 else "canary_record_id_alpha"],
                "answerable": True,
            }
            for i in range(6)
        ] + [
            {
                "qid": "q_small_slice",
                "query": "CANARY_SECRET_TOKEN_9911",
                "collection": "tiny-secret-team",
                "acceptable_ids": ["canary_record_id_alpha"],
                "answerable": True,
            }
        ]
        qpath = root / "queries.json"
        qpath.write_text(json.dumps(queries), encoding="utf-8")
        return archive, qpath, canaries

    def test_dry_run_and_zero_canary_leakage_and_readonly_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            archive, qpath, canaries = self._seed_sensitive_archive(root)
            before_files = {
                p.relative_to(archive).as_posix(): p.read_bytes()
                for p in sorted(archive.rglob("*")) if p.is_file()
            }

            dry = run_offline_eval(archive, qpath, dry_run=True)
            self.assertEqual(dry["mode"], "dry_run")
            self.assertFalse(dry["disposable_copy_created"])
            self.assertFalse((archive / ".oldhand").exists())

            export_file = root / "out" / "report.json"
            report = run_offline_eval(archive, qpath, export_path=export_file)
            self.assertEqual(report["mode"], "offline_aggregate_only")
            self.assertEqual(report["profiles"]["legacy"]["suppressed_small_slices"], 1)
            self.assertIn("slice_01", report["profiles"]["legacy"]["slices"])

            # Source archive untouched (zero .oldhand dir, identical bytes)
            self.assertFalse((archive / ".oldhand").exists())
            after_files = {
                p.relative_to(archive).as_posix(): p.read_bytes()
                for p in sorted(archive.rglob("*")) if p.is_file()
            }
            self.assertEqual(before_files, after_files)

            # Zero sensitive canaries anywhere in exported JSON
            exported_text = export_file.read_text(encoding="utf-8")
            for canary in canaries + ["tiny-secret-team", "secret_work_archive"]:
                self.assertNotIn(canary, exported_text)


if __name__ == "__main__":
    unittest.main()
