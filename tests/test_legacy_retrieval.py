"""Tests for R04 explicit legacy retrieval profile, switching, recovery, and rollback."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"


def _run_cli(root: pathlib.Path, args: list[str], *, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC_DIR)
    env.pop("OLDHAND_RETRIEVAL_PROFILE", None)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "oldhand.cli", "--root", str(root), *args],
        env=env,
        capture_output=True,
        text=True,
    )


def _write_rec(root: pathlib.Path, rid: str, title: str, *, summary: str, body: str, importance: str = "normal", topics: list[str] | None = None) -> None:
    mem = root / "memory" / "reference"
    mem.mkdir(parents=True, exist_ok=True)
    topics_yaml = "\n".join(f"  - {t}" for t in (topics or ["retrieval"]))
    text = f"""---
schema_version: 1
id: {rid}
title: "{title}"
type: reference
status: current
importance: {importance}
scope: repository
risk: low
durability: long_lived
evidence: verified
topics:
{topics_yaml}
created_at: "2026-12-01T10:00:00Z"
updated_at: "2026-12-01T10:00:00Z"
---

## Summary

{summary}

## Knowledge

{body}
"""
    (mem / f"{rid}.md").write_text(text, encoding="utf-8")


class LegacyRetrievalTests(unittest.TestCase):
    def _make_fixture(self, tmp: pathlib.Path) -> pathlib.Path:
        root = tmp / "proj"
        root.mkdir()
        # High-importance distractor vs exact-match normal record:
        # reproduces saturation+metadata inversion in default vs legacy min-max.
        _write_rec(
            root,
            "rec_exact_normal",
            "Blender 384x216 stepped cel pixel art",
            summary="Rendering native 384x216 stepped cel pixel art pipeline.",
            body="Native 384x216 stepped cel pixel art rendering configuration with crisp nearest-neighbor scaling.",
            importance="normal",
            topics=["blender", "rendering"],
        )
        _write_rec(
            root,
            "rec_high_distractor",
            "Native rendering fallback policy",
            summary="Rendering native fallback policy for high-load jobs.",
            body="Rendering native fallback rules apply when GPU memory is constrained.",
            importance="high",
            topics=["rendering", "reference"],
        )
        _write_rec(
            root,
            "rec_section_target",
            "Build pipeline notes",
            summary="General build pipeline overview.",
            body=(
                "## Deep Diagnostics\n\n"
                + ("Detailed diagnostic check for `cache_read_tokens` alignment and section reachability. " * 4)
            ),
            importance="normal",
            topics=["diagnostics"],
        )
        return root

    def test_legacy_tokenizer_layout_and_profile_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = self._make_fixture(pathlib.Path(tmp))
            p = _run_cli(root, ["rebuild", "--profile", "legacy"])
            self.assertEqual(p.returncode, 0, p.stderr)

            db = root / ".oldhand" / "oldhand.db"
            con = sqlite3.connect(str(db))
            meta = dict(con.execute("SELECT key, value FROM index_meta").fetchall())
            sec_row = con.execute(
                "SELECT title, summary FROM entry_fts WHERE entry_id='rec_section_target' AND topics LIKE '%_section%'"
            ).fetchone()
            con.close()

            self.assertEqual(meta["retrieval_profile"], "legacy")
            self.assertEqual(meta["tokenizer"], "unicode61")
            # v0.6.0b1 section layout puts title + heading in title column, "" in summary
            self.assertIn("Build pipeline notes", sec_row[0])
            self.assertIn("Deep Diagnostics", sec_row[0])
            self.assertEqual(sec_row[1], "")

            # Subsequent search without --profile preserves legacy without reindexing
            s = _run_cli(root, ["search", "384x216 rendering native", "--json"])
            self.assertEqual(s.returncode, 0, s.stderr)
            self.assertNotIn("switching retrieval profile", s.stderr)
            hits = [r["id"] for r in json.loads(s.stdout)["results"]]
            self.assertEqual(hits[0], "rec_exact_normal")

    def test_profile_switching_env_rollback_and_mixed_logs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = self._make_fixture(pathlib.Path(tmp))
            self.assertEqual(_run_cli(root, ["rebuild"]).returncode, 0)
            s_def = _run_cli(root, ["search", "rendering native", "--json"])
            self.assertEqual(s_def.returncode, 0, s_def.stderr)

            # Switch to legacy via env var
            s_leg = _run_cli(
                root,
                ["search", "rendering native", "--budget", "120", "--json"],
                env_extra={"OLDHAND_RETRIEVAL_PROFILE": "legacy"},
            )
            self.assertEqual(s_leg.returncode, 0, s_leg.stderr)
            self.assertIn("switching retrieval profile (default -> legacy)", s_leg.stderr)

            # Mixed retrieval log contains both searches cleanly and usage succeeds
            log_lines = (root / ".oldhand" / "retrieval.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertGreaterEqual(len(log_lines), 2)
            self.assertEqual(_run_cli(root, ["usage"]).returncode, 0)

            # Section read still works on legacy-indexed archive
            sec = _run_cli(root, ["show", "rec_section_target", "--section", "Deep Diagnostics", "--json"])
            self.assertEqual(sec.returncode, 0, sec.stderr)
            self.assertIn("cache_read_tokens", sec.stdout)

            # Rollback to default
            s_back = _run_cli(root, ["search", "rendering native", "--profile", "default", "--json"])
            self.assertEqual(s_back.returncode, 0, s_back.stderr)
            self.assertIn("switching retrieval profile (legacy -> default)", s_back.stderr)

    def test_interrupted_rebuild_recovery_under_legacy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = self._make_fixture(pathlib.Path(tmp))
            self.assertEqual(_run_cli(root, ["rebuild", "--profile", "legacy"]).returncode, 0)
            # Simulate interrupted rebuild leftover staging file + corrupt db
            db = root / ".oldhand" / "oldhand.db"
            (root / ".oldhand" / "oldhand.db.building.stale").write_text("partial", encoding="utf-8")
            db.write_bytes(b"corrupt")
            p = _run_cli(root, ["rebuild", "--profile", "legacy"])
            self.assertEqual(p.returncode, 0, p.stderr)
            s = _run_cli(root, ["search", "384x216", "--profile", "legacy", "--json"])
            self.assertEqual(s.returncode, 0, s.stderr)
            self.assertEqual(json.loads(s.stdout)["results"][0]["id"], "rec_exact_normal")

    def test_legacy_ident_does_not_expand_all_caps_tokens(self) -> None:
        from oldhand.indexing import expand_identifiers
        self.assertEqual(expand_identifiers("ALL_CAPS_TOKEN"), "all caps token")
        self.assertEqual(expand_identifiers("ALL_CAPS_TOKEN", legacy=True), "")
        self.assertEqual(expand_identifiers("camelCase_token", legacy=True), "camel case token")


if __name__ == "__main__":
    unittest.main()
