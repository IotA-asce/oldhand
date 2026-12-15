from pathlib import Path
import tempfile
import unittest

from oldhand.conversations import (
    append_event,
    complete_pending_item,
    create_conversation,
    extract_active_items_from_events,
    get_active_state,
    get_event,
    record_active_item,
    revoke_active_item,
    set_consent,
    start_physical_session,
)


class ActiveStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = self.base / "store"
        self.repo = self.base / "proj"
        self.repo.mkdir()
        self.sc = set_consent(self.repo, enabled=True, store_dir=self.store)
        self.conv = create_conversation(self.sc["scope_id"], title="state", store_dir=self.store)
        self.sess = start_physical_session(self.conv["conv_id"], host="codex", native_session_id="s1", store_dir=self.store)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_supersession_chain_prohibition_pending_and_revocation(self) -> None:
        e1 = append_event(self.sess["session_id"], speaker="user", content="Decision: use port 8443", source_event_key="1", store_dir=self.store)["inserted_event_ids"][0]
        e2 = append_event(self.sess["session_id"], speaker="user", content="CORRECTION: use port 9443 instead", source_event_key="2", store_dir=self.store)["inserted_event_ids"][0]
        e3 = append_event(self.sess["session_id"], speaker="user", content="Do NOT run deploy.sh without approval", source_event_key="3", store_dir=self.store)["inserted_event_ids"][0]
        e4 = append_event(self.sess["session_id"], speaker="user", content="TODO: add unit tests for port 9443", source_event_key="4", store_dir=self.store)["inserted_event_ids"][0]
        e5 = append_event(self.sess["session_id"], speaker="user", content="Done tests", source_event_key="5", store_dir=self.store)["inserted_event_ids"][0]

        i1 = record_active_item(self.conv["conv_id"], self.sc["scope_id"], kind="decision", original_wording="use port 8443", source_event_id=e1, store_dir=self.store)
        i2 = record_active_item(self.conv["conv_id"], self.sc["scope_id"], kind="decision", original_wording="use port 9443 instead", source_event_id=e2, supersedes_id=i1["item_id"], store_dir=self.store)
        i3 = record_active_item(self.conv["conv_id"], self.sc["scope_id"], kind="prohibition", original_wording="Do NOT run deploy.sh without approval", source_event_id=e3, store_dir=self.store)
        i4 = record_active_item(self.conv["conv_id"], self.sc["scope_id"], kind="pending", original_wording="add unit tests for port 9443", source_event_id=e4, store_dir=self.store)

        complete_pending_item(i4["item_id"], self.sc["scope_id"], completion_event_id=e5, store_dir=self.store)
        revoke_active_item(i3["item_id"], self.sc["scope_id"], reason_event_id=e5, store_dir=self.store)

        state = get_active_state(self.sc["scope_id"], conv_id=self.conv["conv_id"], store_dir=self.store)
        self.assertEqual([d["item_id"] for d in state["decisions"]], [i2["item_id"]])
        self.assertEqual(state["prohibitions"], [])
        self.assertEqual(state["pending"], [])
        self.assertEqual(len(state["history"]), 3)

        # Deterministic extractor check
        evs = [get_event(self.sc["scope_id"], eid, store_dir=self.store) for eid in (e2, e3, e4)]
        extracted = extract_active_items_from_events(evs)
        self.assertEqual([x["kind"] for x in extracted], ["decision", "prohibition", "pending"])


if __name__ == "__main__":
    unittest.main()
