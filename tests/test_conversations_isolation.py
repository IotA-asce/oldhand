from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from oldhand.conv_search import search_events
from oldhand.conversations import (
    AccessDeniedError,
    StaleRevisionError,
    append_event,
    create_conversation,
    fork_conversation,
    get_event,
    ingest_events_batch,
    set_consent,
    start_physical_session,
)


class ConversationIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.store = self.base / "store"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_scope_isolation_same_name_nested_and_worktree_branches(self) -> None:
        repo_a = self.base / "dir1" / "app"
        repo_b = self.base / "dir2" / "app"
        nested = repo_a / "sub" / "app"
        for p in (repo_a, repo_b, nested):
            p.mkdir(parents=True)

        sa = set_consent(repo_a, enabled=True, branch="main", store_dir=self.store)
        sb = set_consent(repo_b, enabled=True, branch="main", store_dir=self.store)
        sn = set_consent(nested, enabled=True, branch="main", store_dir=self.store)
        sw = set_consent(repo_a, enabled=True, branch="feature/wt", store_dir=self.store)
        self.assertEqual(len({sa["scope_id"], sb["scope_id"], sn["scope_id"], sw["scope_id"]}), 4)

        ca = create_conversation(sa["scope_id"], title="same-title", store_dir=self.store)
        cb = create_conversation(sb["scope_id"], title="same-title", store_dir=self.store)
        ses_a = start_physical_session(ca["conv_id"], host="codex", native_session_id="s1", store_dir=self.store)
        ses_b = start_physical_session(cb["conv_id"], host="codex", native_session_id="s1", store_dir=self.store)

        ra = append_event(ses_a["session_id"], speaker="user", content="SECRET_MARKER_ALPHA", source_event_key="k1", store_dir=self.store)
        append_event(ses_b["session_id"], speaker="user", content="SECRET_MARKER_BETA", source_event_key="k1", store_dir=self.store)

        with self.assertRaises(AccessDeniedError):
            get_event(sb["scope_id"], ra["inserted_event_ids"][0], store_dir=self.store)

        res_b = search_events(sb["scope_id"], "SECRET_MARKER_ALPHA", store_dir=self.store)
        self.assertEqual(res_b["status"], "empty")
        self.assertEqual(res_b["results"], [])

    def test_replay_dedup_vs_identical_legitimate_turns_and_forks(self) -> None:
        repo = self.base / "repo"
        repo.mkdir()
        sc = set_consent(repo, enabled=True, store_dir=self.store)
        conv = create_conversation(sc["scope_id"], title="fork-test", store_dir=self.store)
        sess = start_physical_session(conv["conv_id"], host="antigravity", native_session_id="n1", store_dir=self.store)

        r1 = ingest_events_batch(
            sess["session_id"],
            [
                {"speaker": "user", "content": "Run tests", "source_event_key": "turn_1"},
                {"speaker": "user", "content": "Run tests", "source_event_key": "turn_2"},
            ],
            new_cursor="2",
            store_dir=self.store,
        )
        self.assertEqual(r1["inserted_count"], 2)

        # Replay exact same source_event_keys -> deduplicated
        r2 = ingest_events_batch(
            sess["session_id"],
            [{"speaker": "user", "content": "Run tests", "source_event_key": "turn_1"}],
            store_dir=self.store,
        )
        self.assertEqual(r2["inserted_count"], 0)
        self.assertEqual(r2["skipped_duplicates"], 1)

        # Stale revision check
        with self.assertRaises(StaleRevisionError):
            append_event(sess["session_id"], speaker="user", content="stale", expected_revision=0, store_dir=self.store)

        # Fork retains ancestry
        child = fork_conversation(conv["conv_id"], r1["inserted_event_ids"][0], title="child", store_dir=self.store)
        self.assertEqual(child["parent_conv_id"], conv["conv_id"])
        self.assertEqual(child["fork_event_id"], r1["inserted_event_ids"][0])

    def test_concurrent_cursor_writes(self) -> None:
        repo = self.base / "conc"
        repo.mkdir()
        sc = set_consent(repo, enabled=True, store_dir=self.store)
        conv = create_conversation(sc["scope_id"], title="conc", store_dir=self.store)
        sess = start_physical_session(conv["conv_id"], host="codex", native_session_id="c1", store_dir=self.store)

        def write_one(i: int) -> int:
            r = append_event(sess["session_id"], speaker="user", content=f"msg {i}", source_event_key=f"k_{i}", store_dir=self.store)
            return r["inserted_count"]

        with ThreadPoolExecutor(max_workers=4) as pool:
            counts = list(pool.map(write_one, range(12)))
        self.assertEqual(sum(counts), 12)


if __name__ == "__main__":
    unittest.main()
