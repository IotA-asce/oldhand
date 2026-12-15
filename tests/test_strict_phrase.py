"""Tests for R08 explicit --strict-phrase filtering and boundary semantics."""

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


def _write_rec(root: pathlib.Path, rid: str, title: str, summary: str, body: str) -> None:
    mem = root / "memory" / "reference"
    mem.mkdir(parents=True, exist_ok=True)
    text = f"""---
schema_version: 1
id: {rid}
title: "{title}"
type: reference
status: current
importance: normal
scope: repository
risk: low
durability: long_lived
evidence: verified
topics:
  - phrase-test
created_at: "2026-12-01T10:00:00Z"
updated_at: "2026-12-01T10:00:00Z"
---

## Summary

{summary}

## Knowledge

{body}
"""
    (mem / f"{rid}.md").write_text(text, encoding="utf-8")


class StrictPhraseTests(unittest.TestCase):
    def _make_archive(self, tmp: pathlib.Path) -> pathlib.Path:
        root = tmp / "proj"
        root.mkdir()
        _write_rec(
            root,
            "rec_exact",
            "Token Cache Policy",
            "Contiguous cache_read_tokens alignment and v0.6.0b1-compatible mode.",
            "## Alpha\n\nFirst phrase alpha-one beta-two here.\n\n## Beta\n\nSecond phrase gamma_three delta_four here.",
        )
        _write_rec(
            root,
            "rec_split_sections",
            "Split Section Record",
            "Mentions tokens and alignment separately.",
            "## Part One\n\nEnds with boundary_left\n\n## Part Two\n\nboundary_right starts here.",
        )
        _write_rec(
            root,
            "rec_scattered",
            "Scattered Words Record",
            "Contains beta-two and alpha-one in reverse scattered order.",
            "Only beta-two appears before alpha-one with other words between them.",
        )
        _run_cli(root, ["rebuild"])
        return root

    def test_default_boost_vs_strict_phrase_and_case_compounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = self._make_archive(pathlib.Path(tmp))
            # Default quoted boost keeps scattered match
            p_def = _run_cli(root, ["search", '"alpha-one beta-two"', "--json"])
            self.assertEqual(p_def.returncode, 0, p_def.stderr)
            ids_def = [r["id"] for r in json.loads(p_def.stdout)["results"]]
            self.assertIn("rec_exact", ids_def)
            self.assertIn("rec_scattered", ids_def)

            # Strict phrase drops scattered match
            p_strict = _run_cli(root, ["search", '"ALPHA-ONE beta-two"', "--strict-phrase", "--json"])
            self.assertEqual(p_strict.returncode, 0, p_strict.stderr)
            ids_strict = [r["id"] for r in json.loads(p_strict.stdout)["results"]]
            self.assertEqual(ids_strict, ["rec_exact"])

            # Punctuation & compound identifier
            p_comp = _run_cli(root, ["search", '"v0.6.0b1-compatible"', "--strict-phrase", "--json"])
            self.assertEqual([r["id"] for r in json.loads(p_comp.stdout)["results"]], ["rec_exact"])

    def test_section_boundary_multi_phrase_and_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = self._make_archive(pathlib.Path(tmp))
            # Phrase spanning two sections must NOT match
            p_cross = _run_cli(root, ["search", '"boundary_left boundary_right"', "--strict-phrase", "--json"])
            self.assertEqual(p_cross.returncode, 0, p_cross.stderr)
            self.assertEqual(json.loads(p_cross.stdout)["count"], 0)

            # Multi-phrase requires BOTH phrases
            p_multi = _run_cli(root, ["search", '"alpha-one beta-two" "gamma_three delta_four"', "--strict-phrase", "--json"])
            self.assertEqual([r["id"] for r in json.loads(p_multi.stdout)["results"]], ["rec_exact"])

            p_multi_miss = _run_cli(root, ["search", '"alpha-one beta-two" "nonexistent_phrase_xyz"', "--strict-phrase", "--json"])
            self.assertEqual(json.loads(p_multi_miss.stdout)["count"], 0)


if __name__ == "__main__":
    unittest.main()
