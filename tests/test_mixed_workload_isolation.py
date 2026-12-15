"""Tests for R11 mixed-workload isolation between curated memory and private conversation archive."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"


def _run_cli(root: pathlib.Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC_DIR)
    return subprocess.run(
        [sys.executable, "-m", "oldhand.cli", "--root", str(root), *args],
        env=env,
        capture_output=True,
        text=True,
    )


class MixedWorkloadIsolationTests(unittest.TestCase):
    def test_conversation_events_do_not_leak_into_curated_search_and_vice_versa(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "proj"
            (root / "memory" / "reference").mkdir(parents=True)
            (root / "memory" / "reference" / "curated_01.md").write_text(
                """---
schema_version: 1
id: curated_iso_01
title: "Curated deployment guardrail"
type: reference
status: current
importance: high
scope: repository
risk: low
durability: long_lived
evidence: verified
topics:
  - isolation
created_at: "2026-12-01T10:00:00Z"
updated_at: "2026-12-01T10:00:00Z"
---

## Summary

Curated marker CURATED_ALPHA_901 must stay in curated search.

## Knowledge

Details for CURATED_ALPHA_901.
""",
                encoding="utf-8",
            )
            self.assertEqual(_run_cli(root, ["rebuild"]).returncode, 0)

            # Enable opt-in conversation capture & ingest a Codex-like JSONL turn
            self.assertEqual(_run_cli(root, ["conv", "consent", "--enable"]).returncode, 0)
            transcript = pathlib.Path(tmp) / "rollout.jsonl"
            transcript.write_text(
                "\n".join([
                    json.dumps({"type": "session_meta", "payload": {"id": "sess-iso-1"}}),
                    json.dumps({
                        "type": "response_item",
                        "payload": {
                            "type": "message",
                            "role": "user",
                            "content": [{"type": "input_text", "text": "CONV_BETA_772 keep private"}],
                        },
                    }),
                    json.dumps({
                        "type": "response_item",
                        "payload": {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": "Acknowledged CONV_BETA_772."}],
                        },
                    }),
                ]) + "\n",
                encoding="utf-8",
            )
            ing = _run_cli(root, ["conv", "ingest", "--host", "codex", "--file", str(transcript), "--json"])
            self.assertEqual(ing.returncode, 0, ing.stderr)

            # 1. Conversation marker must NOT appear in curated search (default or legacy)
            for prof in ("default", "legacy"):
                s = _run_cli(root, ["search", "CONV_BETA_772", "--profile", prof, "--json"])
                self.assertEqual(s.returncode, 0, s.stderr)
                self.assertEqual(json.loads(s.stdout)["count"], 0)

            # 2. Curated marker appears in curated search, NOT in conv search
            sc = _run_cli(root, ["search", "CURATED_ALPHA_901", "--json"])
            self.assertEqual([r["id"] for r in json.loads(sc.stdout)["results"]], ["curated_iso_01"])

            cs_cur = _run_cli(root, ["conv", "search", "CURATED_ALPHA_901", "--json"])
            self.assertEqual(cs_cur.returncode, 0, cs_cur.stderr)
            self.assertEqual(len(json.loads(cs_cur.stdout).get("results", [])), 0)

            cs_conv = _run_cli(root, ["conv", "search", "CONV_BETA_772", "--json"])
            self.assertEqual(cs_conv.returncode, 0, cs_conv.stderr)
            self.assertGreaterEqual(len(json.loads(cs_conv.stdout).get("results", [])), 1)


if __name__ == "__main__":
    unittest.main()
