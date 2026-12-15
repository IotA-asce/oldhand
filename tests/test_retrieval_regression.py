"""Automated retrieval regression guard with a deliberately degraded control (R10)."""

from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from oldhand.indexing import rebuild
from oldhand.search import search


def _write_rec(
    root: pathlib.Path, rid: str, title: str, *, summary: str, body: str,
    importance: str = "normal", status: str = "current",
    risk: str = "low", durability: str = "long_lived", evidence: str = "verified",
    topics: list[str] | None = None,
) -> None:
    mem = root / "memory" / "reference"
    mem.mkdir(parents=True, exist_ok=True)
    topics_yaml = "\n".join(f"  - {t}" for t in (topics or ["regression"]))
    (mem / f"{rid}.md").write_text(
        f"""---
schema_version: 1
id: {rid}
title: "{title}"
type: reference
status: {status}
importance: {importance}
scope: repository
risk: {risk}
durability: {durability}
evidence: {evidence}
topics:
{topics_yaml}
created_at: "2026-12-01T10:00:00Z"
updated_at: "2026-12-01T10:00:00Z"
---

## Summary

{summary}

## Knowledge

{body}
""",
        encoding="utf-8",
    )


def _evaluate_gate(root: pathlib.Path, profile: str) -> None:
    cases = [
        ("384x216 stepped cel rendering native", "gold_exact"),
        ("cache_read_tokens alignment diagnostics", "gold_ident"),
        ("read only search policy constraint", "gold_current"),
    ]
    for query, expected_id in cases:
        buf = StringIO()
        with redirect_stdout(buf):
            rc = search(root, query, False, 5, None, None, log=False, json_output=True, profile=profile)
        if rc != 0:
            raise AssertionError(f"search failed for {query!r}")
        hits = json.loads(buf.getvalue())["results"]
        if not hits or hits[0]["id"] != expected_id:
            got = hits[0]["id"] if hits else None
            raise AssertionError(f"regression on {query!r}: expected {expected_id}, got {got}")


class RetrievalRegressionTests(unittest.TestCase):
    def _build_gate_archive(self, tmp: pathlib.Path) -> pathlib.Path:
        root = tmp / "gate_arch"
        root.mkdir()
        _write_rec(
            root,
            "gold_exact",
            "Blender 384x216 stepped cel rendering",
            summary="Native 384x216 stepped cel rendering pipeline.",
            body="Detailed 384x216 stepped cel rendering native configuration.",
            importance="normal",
            risk="none",
            durability="temporary",
            evidence="inferred",
            topics=["blender", "rendering"],
        )
        _write_rec(
            root,
            "distractor_high",
            "General stepped cel rendering policy",
            summary="Stepped cel rendering native fallback policy.",
            body="Stepped cel rendering native policy applies to general jobs.",
            importance="critical",
            risk="critical",
            durability="invariant",
            evidence="verified",
            topics=["rendering", "regression", "blender"],
        )
        _write_rec(
            root,
            "gold_ident",
            "Token alignment diagnostics",
            summary="Checks cache_read_tokens alignment diagnostics.",
            body="Verifies cache_read_tokens alignment diagnostics per turn.",
            importance="normal",
            topics=["diagnostics"],
        )
        _write_rec(
            root,
            "gold_superseded",
            "Old search mutation policy",
            summary="Allow inline index writes during read only search.",
            body="Legacy policy allowed inline search mutations.",
            importance="critical",
            status="superseded",
            topics=["search"],
        )
        _write_rec(
            root,
            "gold_current",
            "Read only search policy constraint",
            summary="Search must remain strictly read only on markdown.",
            body="Read only search policy constraint forbids mutations.",
            importance="high",
            status="current",
            topics=["search"],
        )
        return root

    def test_default_and_legacy_pass_and_degraded_control_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = self._build_gate_archive(pathlib.Path(tmp))
            rebuild(root, quiet=True, profile="default")
            _evaluate_gate(root, "default")

            rebuild(root, quiet=True, profile="legacy")
            _evaluate_gate(root, "legacy")

            rebuild(root, quiet=True, profile="default")
            # Deliberately degraded control: heavy saturation + zero min-max blend + no coord
            with (
                mock.patch("oldhand.search.BM25_MINMAX_BLEND", 0.0),
                mock.patch("oldhand.search.BM25_SATURATION_K", 0.25),
                mock.patch("oldhand.search.QUERY_COORD_FLOOR", 1.0),
            ):
                with self.assertRaises(AssertionError):
                    _evaluate_gate(root, "default")


if __name__ == "__main__":
    unittest.main()
