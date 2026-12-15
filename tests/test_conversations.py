import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

from oldhand.conversations import (
    ConsentRequiredError,
    append_event,
    create_conversation,
    get_event,
    get_or_register_scope,
    set_consent,
    start_physical_session,
)


class ConversationCaptureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()
        self.store = Path(self.tmp.name) / "store"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_capture_disabled_by_default_and_refuses_before_consent(self) -> None:
        scope = get_or_register_scope(self.root, store_dir=self.store)
        self.assertFalse(scope["capture_enabled"])
        with self.assertRaises(ConsentRequiredError):
            create_conversation(scope["scope_id"], title="t1", store_dir=self.store)

    def test_opt_in_round_trip_permissions_and_secret_redaction(self) -> None:
        scope = set_consent(self.root, enabled=True, store_dir=self.store)
        conv = create_conversation(scope["scope_id"], title="roundtrip", store_dir=self.store)
        sess = start_physical_session(conv["conv_id"], host="codex", native_session_id="nat-1", store_dir=self.store)
        res = append_event(
            sess["session_id"],
            speaker="user",
            content="Use CANARY-D06-111 and key sk-proj-abcdef1234567890 and Bearer abcdefghijklmnop",
            source_event_key="k1",
            store_dir=self.store,
        )
        self.assertEqual(res["inserted_count"], 1)
        self.assertGreaterEqual(res["redacted_secrets"], 2)
        evt_id = res["inserted_event_ids"][0]

        ev = get_event(scope["scope_id"], evt_id, store_dir=self.store)
        self.assertIn("CANARY-D06-111", ev["content"])
        self.assertNotIn("sk-proj-abcdef1234567890", ev["content"])
        self.assertNotIn("abcdefghijklmnop", ev["content"])
        self.assertEqual(ev["capture_status"], "redacted")

        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.store.stat().st_mode), 0o700)
            jsonl = self.store / "events" / f"{conv['conv_id']}.jsonl"
            self.assertEqual(stat.S_IMODE(jsonl.stat().st_mode), 0o600)

    def test_cli_conv_status_and_consent(self) -> None:
        env = dict(os.environ, OLDHAND_CONVERSATIONS_DIR=str(self.store))
        r1 = subprocess.run(
            [sys.executable, "-m", "oldhand.cli", "--root", str(self.root), "conv", "status", "--json"],
            capture_output=True, text=True, env=env, check=True,
        )
        d1 = json.loads(r1.stdout)
        self.assertFalse(d1["scope"]["capture_enabled"])

        r2 = subprocess.run(
            [sys.executable, "-m", "oldhand.cli", "--root", str(self.root), "conv", "consent", "--enable", "--json"],
            capture_output=True, text=True, env=env, check=True,
        )
        d2 = json.loads(r2.stdout)
        self.assertTrue(d2["scope"]["capture_enabled"])


if __name__ == "__main__":
    unittest.main()
