"""Tests for opt-in --min-score abstention filtering on oldhand search."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


def _write_record(
    archive: Path,
    rel: str,
    rec_id: str,
    title: str,
    topics: list[str],
    summary: str,
    knowledge: str,
) -> None:
    path = archive / "memory" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    topics_yaml = "\n".join(f"- {t}" for t in topics)
    path.write_text(
        f"""---
schema_version: 1
id: {rec_id}
type: reference
status: current
importance: normal
scope: subsystem
risk: low
durability: long_lived
evidence: documented
topics:
{topics_yaml}
created_at: 2026-12-14T10:00:00+00:00
updated_at: 2026-12-14T10:00:00+00:00
expires_at: null
relations: {{}}
---

# {title}

## Summary

{summary}

## Knowledge

{knowledge}

## Verification

- Synthetic test fixture.

## References

- `tests/test_search_min_score.py`
""",
        encoding="utf-8",
    )


class SearchMinScoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.archive = Path(self._tmp.name)
        _write_record(
            self.archive,
            "reference/voice-isolator.md",
            "rec_voice_isolator",
            "ElevenLabs Voice Isolator audio cleanup",
            ["audio", "elevenlabs", "voice"],
            "Clean noisy field recordings with the ElevenLabs audio isolation endpoint.",
            "POST /v1/audio-isolation removes background noise from speech.",
        )
        _write_record(
            self.archive,
            "reference/setup-api-key.md",
            "rec_setup_api_key",
            "Setup API key checklist",
            ["setup", "key"],
            "Configure environment credentials for API tools.",
            "Set the Python dictionary env loader before invoking tools.",
        )
        rebuild = self._run_cli("rebuild")
        self.assertEqual(rebuild.returncode, 0, rebuild.stderr)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC)
        return subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; from oldhand.cli import main; sys.exit(main())",
                "--root",
                str(self.archive),
                *args,
            ],
            cwd=str(ROOT),
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_default_without_min_score_returns_weak_match(self) -> None:
        res = self._run_cli("search", "Python dictionary KeyError", "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        payload = json.loads(res.stdout)
        self.assertGreaterEqual(payload["count"], 1)
        self.assertNotIn("min_score", payload["filters"])
        self.assertNotIn("filtered_below_min_score", payload)

    def test_min_score_filters_weak_hits_json_and_text_with_budget(self) -> None:
        weak_baseline = json.loads(
            self._run_cli("search", "Python dictionary KeyError", "--json").stdout
        )
        strong_baseline = json.loads(
            self._run_cli("search", "ElevenLabs Voice Isolator audio cleanup", "--json").stdout
        )
        weak_score = float(weak_baseline["results"][0]["score"])
        strong_score = float(strong_baseline["results"][0]["score"])
        self.assertGreater(strong_score, weak_score)
        cutoff = round((weak_score + strong_score) / 2.0, 2)

        res_json = self._run_cli(
            "search", "Python dictionary KeyError", "--min-score", str(cutoff), "--budget", "500", "--json"
        )
        self.assertEqual(res_json.returncode, 0, res_json.stderr)
        payload = json.loads(res_json.stdout)
        self.assertEqual(payload["count"], 0)
        self.assertEqual(payload["results"], [])
        self.assertEqual(payload["filters"]["min_score"], cutoff)
        self.assertGreaterEqual(payload["filtered_below_min_score"], 1)

        res_text = self._run_cli(
            "search", "Python dictionary KeyError", "--min-score", str(cutoff), "--budget", "500"
        )
        self.assertEqual(res_text.returncode, 0, res_text.stderr)
        self.assertIn(f"below min-score {cutoff:g}", res_text.stdout)

        res_hit = self._run_cli(
            "search", "ElevenLabs Voice Isolator audio cleanup", "--min-score", str(cutoff), "--json"
        )
        self.assertEqual(res_hit.returncode, 0, res_hit.stderr)
        hit_payload = json.loads(res_hit.stdout)
        self.assertEqual(hit_payload["count"], 1)
        self.assertEqual(hit_payload["filtered_below_min_score"], 0)

    def test_negative_min_score_rejected(self) -> None:
        res = self._run_cli("search", "audio", "--min-score", "-1")
        self.assertEqual(res.returncode, 2)

    def test_min_coverage_filters_weak_hits_independently_of_corpus_size(self) -> None:
        # "ElevenLabs cleanup" matches 2/2 terms in rec_voice_isolator;
        # "Python KeyError" matches 1/2 terms ("Python") in rec_setup_api_key (coverage = 0.5).
        res_empty = self._run_cli(
            "search", "Python KeyError", "--min-coverage", "0.75", "--json"
        )
        self.assertEqual(res_empty.returncode, 0, res_empty.stderr)
        p_empty = json.loads(res_empty.stdout)
        self.assertEqual(p_empty["count"], 0)
        self.assertEqual(p_empty["filters"]["min_coverage"], 0.75)
        self.assertGreaterEqual(p_empty["filtered_below_min_coverage"], 1)

        res_hit = self._run_cli(
            "search", "ElevenLabs cleanup", "--min-coverage", "0.75", "--json"
        )
        self.assertEqual(res_hit.returncode, 0, res_hit.stderr)
        p_hit = json.loads(res_hit.stdout)
        self.assertEqual(p_hit["count"], 1)
        self.assertGreaterEqual(p_hit["results"][0]["coverage"], 0.75)

    def test_invalid_min_coverage_rejected(self) -> None:
        for bad in ("-0.1", "1.5"):
            res = self._run_cli("search", "audio", "--min-coverage", bad)
            self.assertEqual(res.returncode, 2)


if __name__ == "__main__":
    unittest.main()
