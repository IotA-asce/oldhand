from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from oldhand.conv_search import search_events
from oldhand.conversations import (
    CorruptedStoreError,
    append_event,
    create_checkpoint,
    create_conversation,
    expire_inactive_conversations,
    export_scope,
    forget_conversation,
    get_event,
    get_or_register_scope,
    load_checkpoint,
    purge_scope,
    rebuild_index,
    record_active_item,
    set_consent,
    start_physical_session,
)


class RecoveryAndErasureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = self.base / "store"
        self.repo = self.base / "proj"
        self.repo.mkdir()
        self.sc = set_consent(self.repo, enabled=True, store_dir=self.store)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_checkpoint_integrity_corrupt_index_and_interrupted_jsonl(self) -> None:
        conv = create_conversation(self.sc["scope_id"], title="rec", store_dir=self.store)
        sess = start_physical_session(conv["conv_id"], host="codex", native_session_id="s1", store_dir=self.store)
        r1 = append_event(sess["session_id"], speaker="user", content="DURABLE_EVENT_001", source_event_key="k1", store_dir=self.store)
        eid = r1["inserted_event_ids"][0]
        record_active_item(self.conv_id if False else conv["conv_id"], self.sc["scope_id"], kind="decision", original_wording="keep 9443", source_event_id=eid, store_dir=self.store)

        cp = create_checkpoint(conv["conv_id"], self.sc["scope_id"], task_progress="step 1 done", store_dir=self.store)
        loaded = load_checkpoint(cp["checkpoint_id"], self.sc["scope_id"], store_dir=self.store)
        self.assertEqual(loaded["last_seq"], 1)

        # Simulate interrupted partial JSONL write
        jsonl = self.store / "events" / f"{conv['conv_id']}.jsonl"
        with jsonl.open("ab") as fh:
            fh.write(b'{"event_id": "partial_crash')

        # Corrupt index.db completely
        (self.store / "index.db").write_bytes(b"NOT A SQLITE DB")
        reb = rebuild_index(store_dir=self.store)
        self.assertEqual(reb["indexed_events"], 1)
        self.assertGreater(reb["quarantined_trailing_bytes"], 0)

        # Subsequent append & search still work cleanly
        append_event(sess["session_id"], speaker="user", content="AFTER_CRASH_002", source_event_key="k2", store_dir=self.store)
        res = search_events(self.sc["scope_id"], "DURABLE_EVENT_001", store_dir=self.store)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(get_event(self.sc["scope_id"], eid, store_dir=self.store)["content"], "DURABLE_EVENT_001")

    def test_forget_anti_resurrection_export_expiry_and_purge(self) -> None:
        conv = create_conversation(self.sc["scope_id"], title="erase", store_dir=self.store)
        sess = start_physical_session(conv["conv_id"], host="antigravity", native_session_id="a1", store_dir=self.store)
        append_event(sess["session_id"], speaker="user", content="FORGET_ME_MARKER_XYZ", source_event_key="fk1", store_dir=self.store)

        exp = export_scope(self.sc["scope_id"], self.base / "export.json", store_dir=self.store)
        self.assertEqual(exp["manifest"]["conversation_count"], 1)

        forget_conversation(conv["conv_id"], self.sc["scope_id"], store_dir=self.store)

        # Verify planted marker is absent from all store files
        for p in self.store.rglob("*"):
            if p.is_file() and p.name != "store.lock":
                self.assertNotIn(b"FORGET_ME_MARKER_XYZ", p.read_bytes(), f"Leaked in {p}")

        # Re-importing the exact same source_event_key / content must NOT resurrect it
        conv2 = create_conversation(self.sc["scope_id"], title="reimport", store_dir=self.store)
        sess2 = start_physical_session(conv2["conv_id"], host="antigravity", native_session_id="a1", store_dir=self.store)
        reimp = append_event(sess2["session_id"], speaker="user", content="FORGET_ME_MARKER_XYZ", source_event_key="fk1", store_dir=self.store)
        self.assertEqual(reimp["inserted_count"], 0)
        self.assertEqual(reimp["skipped_tombstoned"], 1)

        # Expiry test (31 days in future)
        append_event(sess2["session_id"], speaker="user", content="EXPIRE_ME_MARKER", source_event_key="ek1", store_dir=self.store)
        exp_res = expire_inactive_conversations(
            self.sc["scope_id"], now_utc=datetime.now(timezone.utc) + timedelta(days=31), store_dir=self.store
        )
        self.assertIn(conv2["conv_id"], exp_res["expired_conversations"])

        # Purge & verify disabled-by-default after re-register
        purge_scope(self.sc["scope_id"], store_dir=self.store)
        fresh = get_or_register_scope(self.repo, store_dir=self.store)
        self.assertFalse(fresh["capture_enabled"])


if __name__ == "__main__":
    unittest.main()
