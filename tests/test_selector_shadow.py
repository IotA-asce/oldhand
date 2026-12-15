from pathlib import Path
import tempfile
import unittest

from oldhand.conversations import (
    _init_meta_db,
    append_event,
    create_conversation,
    record_active_item,
    set_consent,
    start_physical_session,
)
from oldhand.selector import (
    FROZEN_SELECTOR_CONFIG,
    evaluate_rollover,
    select_context,
)


class SelectorShadowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = self.base / "store"
        self.repo = self.base / "proj"
        self.repo.mkdir()
        self.sc = set_consent(self.repo, enabled=True, store_dir=self.store)
        self.conv = create_conversation(self.sc["scope_id"], title="shadow", store_dir=self.store)
        self.sess = start_physical_session(self.conv["conv_id"], host="codex", native_session_id="s1", store_dir=self.store)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_shadow_budgets_8k_12k_16k_and_body_free_receipt(self) -> None:
        e1 = append_event(self.sess["session_id"], speaker="user", content="CANARY-SH-001: never deploy without approval", source_event_key="1", store_dir=self.store)["inserted_event_ids"][0]
        record_active_item(self.conv["conv_id"], self.sc["scope_id"], kind="prohibition", original_wording="never deploy without approval", source_event_id=e1, store_dir=self.store)
        for i in range(2, 25):
            append_event(self.sess["session_id"], speaker="tool", content=f"LOG_{i}: " + ("x" * 1600), source_event_key=str(i), store_dir=self.store)

        res_8k = select_context(self.conv["conv_id"], self.sc["scope_id"], query="CANARY-SH-001", budget_tokens=8000, mode="shadow", store_dir=self.store)
        res_12k = select_context(self.conv["conv_id"], self.sc["scope_id"], query="CANARY-SH-001", budget_tokens=12000, mode="shadow", store_dir=self.store)
        res_16k = select_context(self.conv["conv_id"], self.sc["scope_id"], query="CANARY-SH-001", budget_tokens=16000, mode="shadow", store_dir=self.store)

        self.assertLessEqual(res_8k["ledger"]["total_selected_tokens"], 8000)
        self.assertLessEqual(res_12k["ledger"]["total_selected_tokens"], 12000)
        self.assertLessEqual(res_16k["ledger"]["total_selected_tokens"], 16000)
        self.assertEqual(len(res_12k["active_items"]), 1)
        self.assertFalse(res_12k["ledger"]["mandatory_overflow"])

        # Receipt must be body-free
        meta = _init_meta_db(self.store)
        try:
            row = meta.execute("SELECT payload_json FROM receipts WHERE receipt_id = ?", (res_12k["receipt_id"],)).fetchone()
            self.assertNotIn("never deploy without approval", row["payload_json"])
        finally:
            meta.close()

    def test_mandatory_overflow_preserves_prohibitions_and_rollover_cooldown(self) -> None:
        e1 = append_event(self.sess["session_id"], speaker="user", content="Critical rule", source_event_key="m1", store_dir=self.store)["inserted_event_ids"][0]
        record_active_item(self.conv["conv_id"], self.sc["scope_id"], kind="prohibition", original_wording="PROHIBIT " * 100, source_event_id=e1, store_dir=self.store)
        res = select_context(self.conv["conv_id"], self.sc["scope_id"], budget_tokens=50, mode="shadow", store_dir=self.store)
        self.assertTrue(res["ledger"]["mandatory_overflow"])
        self.assertEqual(len(res["active_items"]), 1)

        self.assertEqual(evaluate_rollover(6000, 12000, None, 10)["action"], "prune_redundant")
        self.assertEqual(evaluate_rollover(8000, 12000, None, 10)["action"], "fresh_selection")
        self.assertEqual(evaluate_rollover(10000, 12000, None, 10)["action"], "checkpoint_rollover")
        self.assertEqual(evaluate_rollover(10000, 12000, 8, 10)["action"], "fresh_selection")
        self.assertEqual(FROZEN_SELECTOR_CONFIG["budget_tokens"], 12000)


if __name__ == "__main__":
    unittest.main()
