from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from oldhand.conv_search import relative_day_bounds, search_events
from oldhand.conversations import (
    append_event,
    create_conversation,
    record_coverage_gap,
    set_consent,
    start_physical_session,
)


class ConversationSearchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = self.base / "store"
        self.repo = self.base / "proj"
        self.repo.mkdir()
        self.sc = set_consent(self.repo, enabled=True, store_dir=self.store)
        self.conv = create_conversation(self.sc["scope_id"], title="search", store_dir=self.store)
        self.sess = start_physical_session(self.conv["conv_id"], host="codex", native_session_id="s1", store_dir=self.store)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_exact_quote_identifier_speaker_ordinal_and_tz(self) -> None:
        # 2026-12-14 in +05:30 covers 2026-12-13T18:30:00Z .. 2026-12-14T18:30:00Z
        r1 = append_event(
            self.sess["session_id"],
            speaker="user",
            content='First suggestion: use port 8000 for "staging-api"',
            ts_utc="2026-12-14T09:00:00+00:00",
            source_event_key="e1",
            store_dir=self.store,
        )
        append_event(
            self.sess["session_id"],
            speaker="assistant",
            content="Assistant echoed suggestion for staging-api",
            ts_utc="2026-12-14T10:00:00+00:00",
            source_event_key="e2",
            store_dir=self.store,
        )
        append_event(
            self.sess["session_id"],
            speaker="user",
            content='Second suggestion: switch "staging-api" to port 9443 in app.py',
            ts_utc="2026-12-14T11:00:00+00:00",
            source_event_key="e3",
            store_dir=self.store,
        )

        # Direct ID lookup
        direct = search_events(self.sc["scope_id"], r1["inserted_event_ids"][0], store_dir=self.store)
        self.assertEqual(direct["status"], "ok")
        self.assertIn("8000", direct["results"][0]["content"])

        # Exact quoted phrase
        quoted = search_events(self.sc["scope_id"], '"staging-api" 9443', store_dir=self.store)
        self.assertEqual(quoted["status"], "ok")
        self.assertIn("app.py", quoted["results"][0]["content"])

        # Ordinal ("second suggestion yesterday" by user in +05:30 when now is 2026-12-15T05:00:00Z)
        after, before = relative_day_bounds(
            "yesterday", tz_offset="+05:30", now_utc=datetime(2026, 12, 15, 5, 0, tzinfo=timezone.utc)
        )
        ord_res = search_events(
            self.sc["scope_id"],
            "suggestion",
            speaker="user",
            after=after,
            before=before,
            ordinal=2,
            store_dir=self.store,
        )
        self.assertEqual(ord_res["status"], "ok")
        self.assertIn("Second suggestion", ord_res["results"][0]["content"])

    def test_ambiguous_empty_and_missing_gap(self) -> None:
        append_event(self.sess["session_id"], speaker="user", content="deploy target alpha", source_event_key="a1", store_dir=self.store)
        append_event(self.sess["session_id"], speaker="user", content="deploy target beta", source_event_key="a2", store_dir=self.store)

        amb = search_events(self.sc["scope_id"], "deploy target", store_dir=self.store)
        self.assertEqual(amb["status"], "ambiguous")
        self.assertEqual(len(amb["results"]), 2)

        abs_res = search_events(self.sc["scope_id"], "nonexistent_xyz_999", store_dir=self.store)
        self.assertEqual(abs_res["status"], "empty")

        record_coverage_gap(self.conv["conv_id"], self.sess["session_id"], after_seq=2, before_seq=5, reason="compaction", store_dir=self.store)
        gap_res = search_events(self.sc["scope_id"], "nonexistent_xyz_999", conv_id=self.conv["conv_id"], store_dir=self.store)
        self.assertEqual(gap_res["status"], "missing_gap")


if __name__ == "__main__":
    unittest.main()
