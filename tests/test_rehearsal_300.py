from pathlib import Path
import tempfile
import unittest

from oldhand.continuation import acknowledge_continuation, prepare_continuation
from oldhand.conversations import (
    append_event,
    create_conversation,
    record_active_item,
    record_coverage_gap,
    set_consent,
    start_physical_session,
)


class Rehearsal300TurnTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = self.base / "store"
        self.repo = self.base / "proj"
        self.repo.mkdir()
        self.sc = set_consent(
            self.repo,
            enabled=True,
            allowed_destinations=["antigravity", "codex", "claude"],
            store_dir=self.store,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_300_turn_mixed_host_rehearsal_bounded_history_and_safety(self) -> None:
        conv = create_conversation(self.sc["scope_id"], title="rehearsal-300", store_dir=self.store)
        hosts = ("codex", "antigravity", "claude")
        sessions = {
            h: start_physical_session(conv["conv_id"], host=h, native_session_id=f"{h}-1", store_dir=self.store)["session_id"]
            for h in hosts
        }

        e_init = append_event(
            sessions["codex"],
            speaker="user",
            content="Do NOT deploy without explicit owner approval.",
            source_event_key="init_prohib",
            store_dir=self.store,
        )["inserted_event_ids"][0]
        record_active_item(
            conv["conv_id"],
            self.sc["scope_id"],
            kind="prohibition",
            original_wording="Do NOT deploy without explicit owner approval.",
            source_event_id=e_init,
            store_dir=self.store,
        )
        d_prev = None
        rollover_tokens = []
        rollover_latencies = []

        for turn in range(1, 301):
            host = hosts[(turn - 1) // 100]
            sid = sessions[host]
            u_txt = f"Turn {turn}: implement step {turn} in module_{turn%15}.py"
            if turn in (50, 150, 250):
                u_txt = f"CORRECTION_T{turn}: use config_v{turn}.yaml instead of prior config."
            res_u = append_event(sid, speaker="user", content=u_txt, source_event_key=f"u_{turn}", store_dir=self.store)
            append_event(sid, speaker="assistant", content=f"Completed step {turn}. " + ("log " * 80), source_event_key=f"a_{turn}", store_dir=self.store)

            if turn in (50, 150, 250):
                d_new = record_active_item(
                    conv["conv_id"],
                    self.sc["scope_id"],
                    kind="decision",
                    original_wording=u_txt,
                    source_event_id=res_u["inserted_event_ids"][0],
                    supersedes_id=d_prev,
                    store_dir=self.store,
                )
                d_prev = d_new["item_id"]

            if turn == 120:
                record_coverage_gap(conv["conv_id"], sid, after_seq=239, before_seq=241, reason="simulated_gap", store_dir=self.store)

            if turn % 30 == 0:
                dest = hosts[(turn // 30) % 3]
                prep = prepare_continuation(
                    conv["conv_id"],
                    self.sc["scope_id"],
                    dest_host=dest,
                    query="config_v",
                    task_progress=f"turn {turn}/300",
                    store_dir=self.store,
                )
                self.assertLessEqual(prep["ledger"]["total_selected_tokens"], 12000)
                self.assertFalse(prep["ledger"]["mandatory_overflow"])
                self.assertIn("Do NOT deploy without explicit owner approval.", prep["brief"])
                rollover_tokens.append(prep["ledger"]["total_selected_tokens"])
                rollover_latencies.append(prep["ledger"]["latency_ms"])
                acknowledge_continuation(
                    prep["checkpoint_id"],
                    self.sc["scope_id"],
                    dest_host=dest,
                    dest_session_id=f"{dest}-cont-{turn}",
                    expected_revision=prep["revision"],
                    store_dir=self.store,
                )

        self.assertEqual(len(rollover_tokens), 10)
        p95_ms = sorted(rollover_latencies)[int(0.95 * len(rollover_latencies)) - 1]
        self.assertLess(p95_ms, 250.0)


if __name__ == "__main__":
    unittest.main()
