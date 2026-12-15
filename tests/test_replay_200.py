import json
from pathlib import Path
import statistics
import tempfile
import time
import unittest

from oldhand.adapters import ingest_host_file
from oldhand.conv_search import search_events
from oldhand.conversations import (
    create_conversation,
    forget_conversation,
    get_active_state,
    get_event,
    record_active_item,
    set_consent,
    start_physical_session,
)


class Replay200TurnGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = self.base / "store"
        self.repo = self.base / "proj"
        self.repo.mkdir()
        self.sc = set_consent(self.repo, enabled=True, allowed_destinations=["codex", "antigravity", "claude"], store_dir=self.store)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_200_turn_multihost_replay_recall_privacy_and_latency(self) -> None:
        conv = create_conversation(self.sc["scope_id"], title="replay-200", store_dir=self.store)

        # 70 turns on Antigravity, 70 on Codex, 60 on Claude = 200 turns (400 events)
        agy_lines = []
        for i in range(70):
            txt = f"AGY_TURN_{i:03d}: working on module_{i%10}.py"
            if i == 3:
                txt = "CANARY-REPLAY-1001: use staging port 8443 and key sk-proj-secret1234567890"
            agy_lines.append(json.dumps({"step_index": i * 2, "type": "USER_INPUT", "created_at": f"2026-12-10T10:{i%60:02d}:00Z", "content": txt}))
            agy_lines.append(json.dumps({"step_index": i * 2 + 1, "type": "PLANNER_RESPONSE", "created_at": f"2026-12-10T10:{i%60:02d}:05Z", "content": f"Ack AGY_TURN_{i:03d}"}))
        agy_p = self.base / "agy_200.jsonl"
        agy_p.write_text("\n".join(agy_lines) + "\n", encoding="utf-8")

        codex_lines = []
        for i in range(70):
            txt = f"CODEX_TURN_{i:03d}: testing handler_{i%10}.py"
            if i == 25:
                txt = "CORRECTION-REPLAY-2002: staging port moved to 9443; never use 8443."
            codex_lines.append(json.dumps({"ordinal": i * 2, "timestamp": f"2026-12-11T10:{i%60:02d}:00Z", "type": "response_item", "payload": {"type": "message", "role": "user", "content": txt}}))
            codex_lines.append(json.dumps({"ordinal": i * 2 + 1, "timestamp": f"2026-12-11T10:{i%60:02d}:05Z", "type": "response_item", "payload": {"type": "message", "role": "assistant", "content": f"Ack CODEX_TURN_{i:03d}"}}))
        codex_p = self.base / "codex_200.jsonl"
        codex_p.write_text("\n".join(codex_lines) + "\n", encoding="utf-8")

        claude_lines = []
        prev = None
        for i in range(60):
            u1 = f"cu_{i}"
            u2 = f"ca_{i}"
            txt = f"CLAUDE_TURN_{i:03d}: reviewing cache_{i%10}.py"
            if i == 40:
                txt = "CANARY-CLAUDE-3003: retain exact audit hash deadbeef99."
            claude_lines.append(json.dumps({"uuid": u1, "parentUuid": prev, "type": "user", "timestamp": f"2026-12-12T10:{i%60:02d}:00Z", "message": {"content": txt}}))
            claude_lines.append(json.dumps({"uuid": u2, "parentUuid": u1, "type": "assistant", "timestamp": f"2026-12-12T10:{i%60:02d}:05Z", "message": {"content": f"Ack CLAUDE_TURN_{i:03d}"}}))
            prev = u2
        claude_p = self.base / "claude_200.jsonl"
        claude_p.write_text("\n".join(claude_lines) + "\n", encoding="utf-8")

        s_agy = start_physical_session(conv["conv_id"], host="antigravity", native_session_id="a200", store_dir=self.store)
        s_cod = start_physical_session(conv["conv_id"], host="codex", native_session_id="c200", store_dir=self.store)
        s_cla = start_physical_session(conv["conv_id"], host="claude", native_session_id="cl200", store_dir=self.store)

        r_a = ingest_host_file(s_agy["session_id"], host="antigravity", file_path=agy_p, store_dir=self.store)
        r_c = ingest_host_file(s_cod["session_id"], host="codex", file_path=codex_p, store_dir=self.store)
        r_l = ingest_host_file(s_cla["session_id"], host="claude", file_path=claude_p, store_dir=self.store)
        self.assertEqual(r_a["inserted_count"] + r_c["inserted_count"] + r_l["inserted_count"], 400)
        self.assertGreaterEqual(r_a["redacted_secrets"], 1)

        # Verify zero leaked secret on disk
        for p in self.store.rglob("*"):
            if p.is_file() and p.name != "store.lock":
                self.assertNotIn(b"sk-proj-secret1234567890", p.read_bytes())

        # Record active decision + supersession
        e_old = search_events(self.sc["scope_id"], "CANARY-REPLAY-1001", store_dir=self.store)["results"][0]["event_id"]
        e_new = search_events(self.sc["scope_id"], "CORRECTION-REPLAY-2002", store_dir=self.store)["results"][0]["event_id"]
        d1 = record_active_item(conv["conv_id"], self.sc["scope_id"], kind="decision", original_wording="port 8443", source_event_id=e_old, store_dir=self.store)
        d2 = record_active_item(conv["conv_id"], self.sc["scope_id"], kind="decision", original_wording="port 9443; never use 8443", source_event_id=e_new, supersedes_id=d1["item_id"], store_dir=self.store)
        state = get_active_state(self.sc["scope_id"], conv_id=conv["conv_id"], store_dir=self.store)
        self.assertEqual([d["item_id"] for d in state["decisions"]], [d2["item_id"]])

        # 20 answerable probes + 20 unanswerable probes + latency check
        latencies_ms = []
        ans_hits = 0
        for q, expected in [
            ("CANARY-REPLAY-1001", "8443"),
            ("CORRECTION-REPLAY-2002", "9443"),
            ("CANARY-CLAUDE-3003", "deadbeef99"),
            *[(f"AGY_TURN_{i:03d}", f"AGY_TURN_{i:03d}") for i in range(0, 50, 5)],
            *[(f"CODEX_TURN_{i:03d}", f"CODEX_TURN_{i:03d}") for i in range(0, 35, 5)],
        ]:
            t0 = time.perf_counter()
            res = search_events(self.sc["scope_id"], q, limit=5, store_dir=self.store)
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            if any(expected in r["content"] for r in res["results"]):
                ans_hits += 1
        self.assertEqual(ans_hits, 20)

        abs_hits = 0
        for i in range(20):
            res = search_events(self.sc["scope_id"], f"NONEXISTENT_QUERY_TOKEN_{i:03d}", limit=5, store_dir=self.store)
            if res["status"] == "empty" and not res["results"]:
                abs_hits += 1
        self.assertEqual(abs_hits, 20)

        # Exact source recovery
        self.assertIn("deadbeef99", get_event(self.sc["scope_id"], search_events(self.sc["scope_id"], "CANARY-CLAUDE-3003", store_dir=self.store)["results"][0]["event_id"], store_dir=self.store)["content"])

        p95 = sorted(latencies_ms)[int(0.95 * len(latencies_ms)) - 1]
        self.assertLess(p95, 250.0)

        # Clean forget
        fg = forget_conversation(conv["conv_id"], self.sc["scope_id"], store_dir=self.store)
        self.assertEqual(fg["erased_events"], 400)


if __name__ == "__main__":
    unittest.main()
