import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

import yaml

from oldhand import cli as oldhand


class R7TargetedRetrievalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.output = io.StringIO()
        self.errors = io.StringIO()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(contextlib.redirect_stdout(self.output))
        stack.enter_context(contextlib.redirect_stderr(self.errors))

        # Populate neutral background records so FTS5 IDF does not degenerate on N=2.
        for i in range(10):
            self._write(
                f"bg_{i}",
                title=f"Routine Service Telemetry Note {i}",
                summary=f"Standard health check interval and metric aggregation note {i}.",
                body=f"## Knowledge\n\nCollect routine service metrics every {30 + i} seconds.",
            )

    def _write(
        self,
        rid: str,
        *,
        title: str,
        summary: str,
        body: str,
        topics: list[str] | None = None,
        importance: str = "normal",
    ) -> Path:
        meta = dict(
            schema_version=1,
            id=rid,
            type="lesson",
            status="current",
            importance=importance,
            scope="repository",
            risk="low",
            durability="long_lived",
            evidence="verified",
            topics=topics or ["testing"],
            created_at="2026-09-17T00:00:00+00:00",
            updated_at="2026-09-17T00:00:00+00:00",
            relations={},
        )
        path = self.root / "memory" / f"{rid}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"---\n{yaml.safe_dump(meta)}---\n\n# {title}\n\n"
            f"## Summary\n\n{summary}\n\n{body}\n",
            encoding="utf-8",
        )
        return path

    def _search_ids(self, query: str) -> list[str]:
        self.output.seek(0)
        self.output.truncate()
        rc = oldhand.search(
            self.root, query, history=False, limit=5, scope=None,
            collection=None, log=False, json_output=True,
        )
        self.assertEqual(rc, 0)
        payload = json.loads(self.output.getvalue())
        return [item["id"] for item in payload["results"]]

    def test_section_row_stops_hijacking_title_while_keeping_buried_sections_reachable(self):
        # Dedicated record whose core subject is queue backpressure.
        self._write(
            "dedicated_backpressure",
            title="Worker Queue Backpressure Limits",
            summary="Bounded worker queue backpressure prevents memory exhaustion during spikes.",
            body=(
                "## Knowledge\n\n"
                "Apply bounded worker queue backpressure when downstream consumers slow down."
            ),
        )
        # Multi-section unrelated record whose title talks about queues, plus a short
        # tangent section on queue backpressure, and a deep unique section on webhook signatures.
        self._write(
            "noisy_multi_section",
            title="Worker Queue Deployment Checklist",
            summary="Checklist for worker queue container rollouts and readiness probes.",
            body=(
                "## Knowledge\n\nPrimary worker queue deployment guidance.\n\n"
                "## Rollout Notes\n\n"
                + ("Drain worker queue tasks cleanly during rolling restarts. " * 8)
                + "\n\n## Queue Backpressure Tangent\n\n"
                + ("Queue backpressure limits interact with autoscaling thresholds in staging. " * 6)
                + "\n\n## Webhook HMAC Signature Verification\n\n"
                + ("Verify the raw request payload bytes against the HMAC-SHA256 signature header before JSON parsing. " * 5)
            ),
        )
        self.assertEqual(oldhand.rebuild(self.root, strict=True, quiet=True), 0)

        hits = self._search_ids("worker queue backpressure")
        self.assertEqual(hits[0], "dedicated_backpressure")

        buried_hits = self._search_ids("webhook hmac signature verification")
        self.assertEqual(buried_hits[0], "noisy_multi_section")

    def test_symmetric_identifier_expansion_and_exact_symbol_preference(self):
        self._write(
            "prose_only",
            title="Gateway Error Handling",
            summary="Handle connection resets and retry backoff timeout windows gracefully.",
            body=(
                "## Knowledge\n\n"
                "When err conn reset occurs, wait through the retry backoff timeout "
                "using the config loader defaults."
            ),
        )
        self._write(
            "exact_symbols",
            title="Socket Reset Constants and Loader",
            summary="Configure ERR_CONN_RESET, retryBackoffTimeout, and config.loader.",
            body=(
                "## Knowledge\n\n"
                "Catch ERR_CONN_RESET on persistent sockets, honor retryBackoffTimeout, "
                "and reload overrides from config.loader without restarting workers."
            ),
        )
        self.assertEqual(oldhand.rebuild(self.root, quiet=True), 0)

        # Query using exact symbol hits BOTH exact_symbols and prose_only, preferring exact_symbols.
        hits_err = self._search_ids("ERR_CONN_RESET")
        self.assertEqual(hits_err[0], "exact_symbols")
        self.assertIn("prose_only", hits_err)

        hits_camel = self._search_ids("retryBackoffTimeout")
        self.assertEqual(hits_camel[0], "exact_symbols")
        self.assertIn("prose_only", hits_camel)

        # Prose query finds exact_symbols even though the note wrote compound identifiers.
        hits_dot = self._search_ids("config loader")
        self.assertIn("exact_symbols", hits_dot)

    def test_query_term_coordination_beats_single_term_repetition(self):
        self._write(
            "repetitive_partial",
            title="Billing Event Batching",
            summary="Batch billing events in memory before flushing to storage.",
            body=(
                "## Knowledge\n\n"
                "Billing batch billing pipeline billing billing billing throughput optimization."
            ),
        )
        self._write(
            "coordinated_full",
            title="UTC Billing Cutoff Definition",
            summary="Daily billing cutoff uses UTC midnight rather than local timezone.",
            body=(
                "## Knowledge\n\n"
                "Compute the daily billing cutoff exclusively at UTC midnight timezone boundaries."
            ),
        )
        self.assertEqual(oldhand.rebuild(self.root, quiet=True), 0)

        hits = self._search_ids("daily billing cutoff timezone")
        self.assertEqual(hits[0], "coordinated_full")

    def test_quoted_phrase_prioritizes_contiguous_match(self):
        self._write(
            "scattered_words",
            title="Partition Rebalancing and Key Rotation",
            summary="Keep storage partition counts balanced during API key rotation.",
            body=(
                "## Knowledge\n\n"
                "Partition assignment runs independently of signing key rotation schedules."
            ),
        )
        self._write(
            "contiguous_phrase",
            title="Kafka Producer Ordering Contract",
            summary="Producers must specify a consistent partition key per tenant stream.",
            body=(
                "## Knowledge\n\n"
                "Always set an explicit partition key so tenant events preserve strict ordering."
            ),
        )
        self.assertEqual(oldhand.rebuild(self.root, quiet=True), 0)

        hits = self._search_ids('kafka "partition key"')
        self.assertEqual(hits[0], "contiguous_phrase")

    def test_eval_abstention_support_and_metrics_privacy(self):
        self._write(
            "gateway_note",
            title="Gateway Timeout Policy",
            summary="Enforce bounded upstream request timeouts on every gateway call.",
            body="## Knowledge\n\nNever issue unbounded HTTP requests to external gateways.",
        )
        self.assertEqual(oldhand.rebuild(self.root, quiet=True), 0)

        eval_dir = self.root / "eval"
        eval_dir.mkdir(exist_ok=True)
        qpath = eval_dir / "queries.jsonl"
        qpath.write_text(
            '{"q":"gateway timeout","expect":["gateway_note"]}\n'
            '{"q":"quantum flux capacitor calibration","expect":[]}\n',
            encoding="utf-8",
        )

        self.output.seek(0)
        self.output.truncate()
        self.assertEqual(oldhand.evaluate(self.root, "base", None), 0)
        out = self.output.getvalue()
        self.assertIn("abstention 100% (1 no-answer)", out)

        saved = json.loads((eval_dir / "runs" / "base.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["scores"]["recall@1"], 1.0)
        self.assertEqual(saved["scores"]["abstention_queries"], 1)
        self.assertEqual(saved["scores"]["abstention_rate"], 1.0)
        self.assertTrue(saved["results"][1]["abstained"])

        # Exporting full metrics passes _audit_export cleanly with abstention fields.
        export_file = self.root / "metrics_abst.json"
        self.assertEqual(oldhand.metrics(self.root, True, str(export_file)), 0)
        exported = json.loads(export_file.read_text(encoding="utf-8"))
        self.assertEqual(oldhand._audit_export(exported), [])
        self.assertEqual(exported["latest"]["eval"]["abstention_queries"], 1)
        self.assertEqual(exported["latest"]["eval"]["abstention_rate"], 1.0)

        # Adding a record matching the abstention query triggers an abstention regression (rc=1).
        self._write(
            "false_pos",
            title="Quantum Flux Capacitor Notes",
            summary="Calibration experiments for quantum flux capacitor hardware.",
            body="## Knowledge\n\nExperimental calibration log.",
        )
        self.assertEqual(oldhand.rebuild(self.root, quiet=True), 0)
        self.output.seek(0)
        self.output.truncate()
        self.assertEqual(oldhand.evaluate(self.root, None, "base"), 1)
        cmp_out = self.output.getvalue()
        self.assertIn("fp !", cmp_out)
        self.assertIn("abstention 0% (1 no-answer)", cmp_out)


if __name__ == "__main__":
    unittest.main()
