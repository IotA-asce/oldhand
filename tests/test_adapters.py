import json
from pathlib import Path
import tempfile
import unittest

from oldhand.adapters import (
    cross_host_recall,
    ingest_host_file,
    parse_antigravity_transcript,
    parse_claude_transcript,
    parse_codex_rollout,
)
from oldhand.conversations import (
    AccessDeniedError,
    authorize_destination,
    create_conversation,
    revoke_destination,
    set_consent,
    start_physical_session,
)


class HostAdaptersAndCrossHostTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = self.base / "store"
        self.repo = self.base / "proj"
        self.repo.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_all_three_normalizers_and_gap_detection(self) -> None:
        agy_p = self.base / "agy.jsonl"
        agy_p.write_text(
            "\n".join([
                json.dumps({"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-15T10:00:00Z", "content": "Use port 9443"}),
                json.dumps({"step_index": 3, "type": "PLANNER_RESPONSE", "created_at": "2026-12-15T10:00:05Z", "content": "Noted 9443", "input_tokens": 100}),
            ]) + "\n",
            encoding="utf-8",
        )
        evs, gaps = parse_antigravity_transcript(agy_p)
        self.assertEqual(len(evs), 2)
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["reason"], "non_contiguous_step_index")

        codex_p = self.base / "codex.jsonl"
        codex_p.write_text(
            "\n".join([
                json.dumps({"ordinal": 0, "timestamp": "2026-12-15T10:00:00Z", "type": "response_item", "payload": {"type": "message", "role": "user", "content": "CODEX_CANARY_77"}}),
                json.dumps({"ordinal": 1, "timestamp": "2026-12-15T10:00:02Z", "type": "event_msg", "payload": {"type": "compaction"}}),
            ]) + "\n",
            encoding="utf-8",
        )
        cevs, cgaps = parse_codex_rollout(codex_p)
        self.assertEqual(len(cevs), 1)
        self.assertEqual(cgaps[0]["reason"], "native_compaction")

        claude_p = self.base / "claude.jsonl"
        claude_p.write_text(
            "\n".join([
                json.dumps({"uuid": "u1", "parentUuid": None, "type": "user", "timestamp": "2026-12-15T10:00:00Z", "message": {"content": "CLAUDE_CANARY_88"}}),
                json.dumps({"uuid": "u2", "parentUuid": "missing_u", "type": "assistant", "timestamp": "2026-12-15T10:00:03Z", "message": {"content": "Ack CLAUDE_CANARY_88"}}),
            ]) + "\n",
            encoding="utf-8",
        )
        clevs, clgaps = parse_claude_transcript(claude_p)
        self.assertEqual(len(clevs), 2)
        self.assertEqual(clgaps[0]["reason"], "missing_parent_uuid")

    def test_cross_host_recall_requires_and_respects_revocation(self) -> None:
        sc = set_consent(self.repo, enabled=True, store_dir=self.store)
        conv = create_conversation(sc["scope_id"], title="cross", store_dir=self.store)
        sess = start_physical_session(conv["conv_id"], host="antigravity", native_session_id="a1", store_dir=self.store)

        agy_p = self.base / "agy_ok.jsonl"
        agy_p.write_text(
            json.dumps({"step_index": 0, "type": "USER_INPUT", "created_at": "2026-12-15T10:00:00Z", "content": "CROSS_HOST_TOKEN_55"}) + "\n",
            encoding="utf-8",
        )
        ingest_host_file(sess["session_id"], host="antigravity", file_path=agy_p, store_dir=self.store)

        with self.assertRaises(AccessDeniedError):
            cross_host_recall(sc["scope_id"], dest_host="codex", query="CROSS_HOST_TOKEN_55", store_dir=self.store)

        authorize_destination(sc["scope_id"], "codex", store_dir=self.store)
        res = cross_host_recall(sc["scope_id"], dest_host="codex", query="CROSS_HOST_TOKEN_55", store_dir=self.store)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(len(res["results"]), 1)

        revoke_destination(sc["scope_id"], "codex", store_dir=self.store)
        with self.assertRaises(AccessDeniedError):
            cross_host_recall(sc["scope_id"], dest_host="codex", query="CROSS_HOST_TOKEN_55", store_dir=self.store)


if __name__ == "__main__":
    unittest.main()
