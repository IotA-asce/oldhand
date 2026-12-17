import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from oldhand import cli as oldhand
from oldhand import feedback, records


class ActiveDreamTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(oldhand.init_archive(self.root, json_output=False), 0)

    def _write_note(
        self,
        rid: str,
        *,
        title: str,
        summary: str,
        body_extra: str = "",
        topics: list[str] | None = None,
        importance: str = "normal",
        risk: str = "low",
        durability: str = "situational",
        status: str = "current",
        created_at: str = "2026-12-01T10:00:00+00:00",
        updated_at: str = "2026-12-01T10:00:00+00:00",
        expires_at: str | None = None,
        anchors: list[str] | None = None,
    ) -> Path:
        topics_list = topics or ["architecture"]
        exp_line = json.dumps(expires_at) if expires_at else "null"
        anchors_block = ""
        if anchors:
            anchors_lines = "\n".join(f"- {a}" for a in anchors)
            anchors_block = f"\nanchors:\n{anchors_lines}"
        topic_lines = "\n".join(f"- {t}" for t in topics_list)
        path = self.root / "memory" / "lessons" / f"{rid}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        text = (
            f"---\n"
            f"schema_version: 1\n"
            f"id: {rid}\n"
            f"type: lesson\n"
            f"status: {status}\n"
            f"importance: {importance}\n"
            f"scope: repository\n"
            f"risk: {risk}\n"
            f"durability: {durability}\n"
            f"evidence: verified\n"
            f"topics:\n{topic_lines}\n"
            f"created_at: {created_at}\n"
            f"updated_at: {updated_at}\n"
            f"expires_at: {exp_line}\n"
            f"relations: {{}}{anchors_block}\n"
            f"---\n\n"
            f"# {title}\n\n"
            f"## Summary\n\n{summary}\n\n"
            f"## Knowledge\n\n{body_extra or 'Verified engineering constraint with actionable details.'}\n\n"
            f"## Verification\n\nChecked in integration tests.\n\n"
            f"## References\n\n-\n"
        )
        path.write_text(text, encoding="utf-8")
        return path

    def _run_cli(self, *args: str, stdin_text: str | None = None) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        fake_stdin = io.StringIO(stdin_text or "")
        with (
            mock.patch.object(sys, "argv", ["oldhand", "--root", str(self.root), *args]),
            mock.patch.object(sys, "stdin", fake_stdin),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            rc = oldhand.main()
        return rc, out.getvalue(), err.getvalue()

    def test_hooks_brief_telemetry_and_isolation(self):
        # Create an anchored record matching a modified tracked file + a critical invariant.
        subprocess.run(["git", "init"], cwd=self.root, capture_output=True, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=self.root, check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=self.root, check=True)

        target_file = self.root / "src" / "auth.py"
        target_file.parent.mkdir(parents=True, exist_ok=True)
        target_file.write_text("TOKEN_TTL = 60\n", encoding="utf-8")
        self._write_note(
            "lore_auth_ttl",
            title="Keep auth token TTL aligned with gateway timeout",
            summary="Always align auth.py token TTL with the upstream gateway timeout to avoid premature logouts.",
            anchors=["src/auth.py"],
        )
        self._write_note(
            "lore_critical_guardrail",
            title="Never store raw secrets in config files",
            summary="Always keep raw credentials in OS keyring or encrypted vaults and never commit secrets.",
            importance="critical",
            risk="critical",
            durability="invariant",
        )
        subprocess.run(["git", "add", "."], cwd=self.root, capture_output=True, check=True)
        subprocess.run(["git", "commit", "-m", "initial"], cwd=self.root, capture_output=True, check=True)

        # Modify anchored file so git diff detects it.
        target_file.write_text("TOKEN_TTL = 30\n", encoding="utf-8")
        rc, _, _ = self._run_cli("rebuild")
        self.assertEqual(rc, 0)

        # Clean daily metrics written by rebuild so we verify `hook` writes zero daily metrics.
        daily_path = self.root / "metrics" / "daily.jsonl"
        if daily_path.exists():
            daily_path.unlink()

        # Claude SessionStart with garbage stdin still fails open and emits bounded JSON.
        rc, out, _ = self._run_cli(
            "hook", "session-start", "--harness", "claude", "--budget", "300",
            stdin_text="{not-valid-json",
        )
        self.assertEqual(rc, 0)
        claude_payload = json.loads(out)
        additional = claude_payload["hookSpecificOutput"]["additionalContext"]
        self.assertIn("lore_auth_ttl", additional)
        self.assertIn("lore_critical_guardrail", additional)

        # Antigravity SessionStart format.
        rc, out, _ = self._run_cli(
            "hook", "session-start", "--harness", "antigravity", "--budget", "40",
            stdin_text='{"conversationId": "conv-1"}',
        )
        self.assertEqual(rc, 0)
        agy_payload = json.loads(out)
        msg = agy_payload["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertLessEqual(len(msg), 165)

        # Generic JSON SessionStart.
        rc, out, _ = self._run_cli("hook", "session-start", "--harness", "generic", "--json")
        self.assertEqual(rc, 0)
        gen_payload = json.loads(out)
        self.assertEqual(gen_payload["context_matches"][0]["id"], "lore_auth_ttl")
        self.assertEqual(gen_payload["invariants"][0]["id"], "lore_critical_guardrail")
        self.assertTrue(gen_payload["dream_due"])

        # PostToolUse captures file touches inside root, errors, and ignores outside/.oldhand paths.
        rc, out, _ = self._run_cli(
            "hook", "post-tool", "--harness", "claude",
            stdin_text=json.dumps({"tool_name": "Edit", "tool_input": {"file_path": str(target_file)}}),
        )
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), {})
        self._run_cli(
            "hook", "post-tool", "--harness", "claude",
            stdin_text=json.dumps({"tool_name": "Edit", "tool_input": {"file_path": ".oldhand/oldhand.db"}}),
        )
        self._run_cli(
            "hook", "post-tool", "--harness", "claude",
            stdin_text=json.dumps({"tool_name": "Edit", "tool_input": {"file_path": "/etc/hosts"}}),
        )
        self._run_cli(
            "hook", "post-tool", "--harness", "claude",
            stdin_text=json.dumps({"tool_name": "Bash", "is_error": True, "error": "pytest failed with exit code 2"}),
        )

        # Stop checks loop guard (stop_hook_active=True suppresses Claude systemMessage).
        rc, out, _ = self._run_cli(
            "hook", "stop", "--harness", "claude",
            stdin_text=json.dumps({"stop_hook_active": True}),
        )
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), {})

        rc, out, _ = self._run_cli(
            "hook", "stop", "--harness", "claude",
            stdin_text=json.dumps({"stop_hook_active": False}),
        )
        self.assertEqual(rc, 0)
        self.assertIn("AutoDream", json.loads(out)["systemMessage"])

        rc, out, _ = self._run_cli("hook", "stop", "--harness", "antigravity")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), {"decision": "allow"})

        # Verify zero daily metrics or retrieval log writes were performed by hooks.
        self.assertFalse(daily_path.exists())
        self.assertFalse((self.root / ".oldhand" / "retrieval.jsonl").exists())

        rows = [
            json.loads(line)
            for line in (self.root / ".oldhand" / "sessions.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        events = [r["event"] for r in rows]
        self.assertEqual(events.count("session_start"), 3)
        self.assertEqual(events.count("file_touch"), 1)
        self.assertEqual(events.count("tool_friction"), 1)
        self.assertEqual(events.count("stop"), 3)

    def test_session_start_injects_only_current_critical_records(self):
        self._write_note(
            "lore_live_rule",
            title="Never commit credentials to the repository",
            summary="Credentials belong in the OS keyring, never in tracked files.",
            importance="critical", risk="critical", durability="invariant",
        )
        for status in ("historical", "resolved", "deprecated"):
            self._write_note(
                f"lore_{status}_rule",
                title=f"A {status} rule that no longer applies",
                summary=f"This {status} guidance must not be injected as a rule.",
                importance="critical", risk="critical", durability="invariant",
                status=status,
            )
        rc, _, _ = self._run_cli("rebuild")
        self.assertEqual(rc, 0)

        rc, out, _ = self._run_cli("hook", "session-start", "--harness", "generic", "--json")
        self.assertEqual(rc, 0)
        ids = [item["id"] for item in json.loads(out)["invariants"]]
        self.assertEqual(ids, ["lore_live_rule"])

        rc, out, _ = self._run_cli("search", "rule that no longer applies", "--history")
        self.assertEqual(rc, 0)
        self.assertIn("lore_historical_rule", out)

    def test_post_tool_reads_antigravity_nested_tool_call(self):
        # Antigravity sends {"toolCall": {"name", "args": {"Path", ...}}} rather
        # than Claude's top-level tool_name / tool_input.
        target = self.root / "src" / "app.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x = 1\n", encoding="utf-8")
        for payload in (
            {"toolCall": {"name": "edit_file",
                          "args": {"Path": str(target), "Target": "x", "Replacement": "y"}}},
            {"toolCall": {"name": "read_file", "args": {"Path": "/etc/hosts"}},
             "error": "outside the workspace"},
            {"toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}}},
            {"toolCall": "not-a-dict", "error": "malformed payload"},
        ):
            rc, out, _ = self._run_cli("hook", "post-tool", "--harness", "antigravity",
                                       stdin_text=json.dumps(payload))
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out), {})
        rows = [json.loads(line) for line in
                (self.root / ".oldhand" / "sessions.jsonl").read_text(encoding="utf-8").splitlines()]
        touches = [r for r in rows if r["event"] == "file_touch"]
        friction = [r for r in rows if r["event"] == "tool_friction"]
        self.assertEqual([(r["tool"], r["path"]) for r in touches], [("edit_file", "src/app.py")])
        self.assertEqual([r["tool"] for r in friction], ["read_file", "unknown"])

    def test_dream_detectors_gates_apply_reject_and_auto_apply(self):
        # 1. Expired active record -> retire_expired (auto_applicable)
        self._write_note(
            "lore_expired",
            title="Temporary rollout flag for October migration",
            summary="Always keep OLDHAND_TEMP_FLAG disabled outside October migration rollout tests.",
            expires_at="2020-01-01",
            topics=["rollout"],
        )
        # 2. Stale temporary record -> retire_stale_temporary
        self._write_note(
            "lore_stale_temp",
            title="Scratch workaround for flaky CI runner",
            summary="Always retry CI upload once when flaky runner drops TCP connections.",
            durability="temporary",
            created_at="2026-01-01T00:00:00+00:00",
            updated_at="2026-01-01T00:00:00+00:00",
            topics=["ci"],
        )
        # 3. Topic sprawl singleton -> established canonical topic
        self._write_note(
            "lore_canon_1",
            title="Canonical auth caching rule one",
            summary="Always scope auth cache keys per tenant ID to prevent cross-tenant session leaks.",
            topics=["auth-token"],
        )
        self._write_note(
            "lore_canon_2",
            title="Canonical auth caching rule two",
            summary="Never bypass auth cache eviction when user roles change mid-session.",
            topics=["auth-token"],
        )
        self._write_note(
            "lore_singleton_topic",
            title="Singleton topic auth token expiration edge",
            summary="Always verify auth token clock skew allowance before rejecting short-lived tokens.",
            topics=["auth_token"],
        )
        # 4. Anchor drift (missing anchored file)
        self._write_note(
            "lore_missing_anchor",
            title="Removed scheduler module invariant",
            summary="Never mutate scheduler queues directly without holding queue_lock around batch swaps.",
            anchors=["src/deleted_scheduler.py"],
            topics=["auth-token"],
        )
        # 5. Polarity conflict + near-duplicate pair
        self._write_note(
            "lore_pol_never",
            title="Database migration pool concurrency limit policy",
            summary="Never merge database migration batches while replica read pools are warming up.",
            topics=["ci"],
        )
        self._write_note(
            "lore_pol_always",
            title="Database migration pool concurrency limit policy override",
            summary="Always merge database migration batches while replica read pools are warming up.",
            topics=["ci"],
        )
        # 6. Weak summary (< 60 chars)
        self._write_note(
            "lore_thin",
            title="Thin summary diagnostic target",
            summary="Short summary.",
            topics=["ci"],
        )
        # 7. Unindexed missed search -> eval_case
        self._run_cli("rebuild")
        rc, search_json, _ = self._run_cli("search", "unmatched query phrase", "--json")
        self.assertEqual(rc, 0)
        event_id = json.loads(search_json)["event_id"]
        rc, _, _ = self._run_cli(
            "feedback", event_id, "--label", "missed", "--judge", "human",
        )
        self.assertEqual(rc, 0)

        # 8. Active session signals: >=3 friction, >=3 unanchored file touches, >=3 zero-result searches.
        for _ in range(3):
            self._run_cli(
                "hook", "post-tool", "--harness", "claude",
                stdin_text=json.dumps({"tool_name": "Bash", "is_error": True, "error": "timeout"}),
            )
            self._run_cli(
                "hook", "post-tool", "--harness", "claude",
                stdin_text=json.dumps({"tool_name": "Edit", "tool_input": {"file_path": "src/hotspot.py"}}),
            )
        (self.root / "src").mkdir(exist_ok=True)
        (self.root / "src" / "hotspot.py").write_text("x = 1\n", encoding="utf-8")
        for _ in range(2):
            self._run_cli("search", "nonexistent zzz symbol missing")

        # First dream with default cap=5 respects backlog cap and writes dossier files.
        rc, out, _ = self._run_cli("dream", "--max-proposals", "5", "--json")
        self.assertEqual(rc, 0)
        dossier_capped = json.loads(out)
        self.assertEqual(dossier_capped["summary"]["pending_total"], 5)
        self.assertGreater(dossier_capped["summary"]["deferred_count"], 0)
        self.assertTrue((self.root / ".oldhand" / "dream" / "latest-dossier.json").is_file())
        self.assertTrue((self.root / ".oldhand" / "dream" / "latest-dossier.md").is_file())

        # --if-due skips while backlog is capped.
        rc, out, _ = self._run_cli("dream", "--if-due", "--max-proposals", "5", "--json")
        self.assertEqual(rc, 0)
        skipped = json.loads(out)
        self.assertTrue(skipped["skipped"])
        self.assertEqual(skipped["reason"], "backlog_cap")

        # --force stages all remaining proposals and discovers every detector kind.
        rc, out, _ = self._run_cli("dream", "--force", "--json")
        self.assertEqual(rc, 0)
        dossier = json.loads(out)
        kinds = {p["kind"] for p in dossier["pending_proposals"]}
        expected_kinds = {
            "retire_expired",
            "topic_merge",
            "retire_stale_temporary",
            "anchor_drift",
            "conflict_review",
            "compact_candidate",
            "eval_case",
            "distill_session",
            "weak_summary",
        }
        self.assertTrue(expected_kinds.issubset(kinds), f"Missing kinds: {expected_kinds - kinds}")

        # `dream-status` summarizes counts & pending queue.
        rc, out, _ = self._run_cli("dream-status", "--json")
        self.assertEqual(rc, 0)
        status_data = json.loads(out)
        self.assertEqual(status_data["counts"]["pending"], len(dossier["pending_proposals"]))

        # Find proposals by kind for targeted apply & reject tests.
        by_kind = {}
        for p in dossier["pending_proposals"]:
            by_kind.setdefault(p["kind"], []).append(p)

        # Apply deterministic proposals: retire_stale_temporary, topic_merge, eval_case.
        stale_prop = by_kind["retire_stale_temporary"][0]
        rc, out, _ = self._run_cli("dream-apply", stale_prop["id"], "--json")
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out)["applied"])
        rc, shown, _ = self._run_cli("show", "lore_stale_temp", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(shown)["status"], "historical")

        topic_prop = by_kind["topic_merge"][0]
        rc, out, _ = self._run_cli("dream-apply", topic_prop["id"], "--json")
        self.assertEqual(rc, 0)
        rc, shown, _ = self._run_cli("show", "lore_singleton_topic", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(shown)["topics"], ["auth-token"])

        eval_prop = by_kind["eval_case"][0]
        rc, out, _ = self._run_cli("dream-apply", eval_prop["id"], "--json")
        self.assertEqual(rc, 0)
        eval_text = (self.root / "eval" / "queries.jsonl").read_text(encoding="utf-8")
        self.assertIn("unmatched query phrase", eval_text)

        # Semantic proposal requires --mark-done before applying.
        weak_prop = by_kind["weak_summary"][0]
        rc, out, _ = self._run_cli("dream-apply", weak_prop["id"], "--json")
        self.assertEqual(rc, 2)
        self.assertFalse(json.loads(out)["applied"])
        rc, out, _ = self._run_cli("dream-apply", weak_prop["id"], "--mark-done", "--json")
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out)["applied"])

        # Reject an anchor_drift proposal and ensure future forced runs do not resurrect it.
        anchor_prop = by_kind["anchor_drift"][0]
        rc, out, _ = self._run_cli(
            "dream-reject", anchor_prop["id"], "--reason", "planned cleanup", "--json",
        )
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out)["rejected"])

        # Clear pending proposals so we can test --if-due cooldown and no-signal gates cleanly.
        for kind in ("retire_expired", "conflict_review", "compact_candidate", "distill_session"):
            for p in by_kind.get(kind, []):
                if kind == "retire_expired":
                    self._run_cli("dream-apply", p["id"], "--json")
                else:
                    self._run_cli("dream-reject", p["id"], "--json")

        rc, out, _ = self._run_cli("dream", "--force", "--json")
        self.assertEqual(rc, 0)
        re_run = json.loads(out)
        self.assertNotIn(anchor_prop["id"], {p["id"] for p in re_run["pending_proposals"]})

        # Immediate `--if-due` skips due to no new signal since last_dream_at.
        rc, out, _ = self._run_cli("dream", "--if-due", "--json")
        self.assertEqual(rc, 0)
        skip_sig = json.loads(out)
        self.assertTrue(skip_sig["skipped"])
        self.assertEqual(skip_sig["reason"], "no_signal")

        # 1 session_start puts signal present, but within cooldown (< min_sessions=3) -> cooldown skip.
        self._run_cli("hook", "session-start", "--harness", "generic")
        rc, out, _ = self._run_cli(
            "dream", "--if-due", "--cooldown-hours", "24", "--min-sessions", "3", "--json",
        )
        self.assertEqual(rc, 0)
        skip_cd = json.loads(out)
        self.assertTrue(skip_cd["skipped"])
        self.assertEqual(skip_cd["reason"], "cooldown")

        # Reaching min_sessions triggers dream automatically under --if-due.
        self._run_cli("hook", "session-start", "--harness", "generic")
        self._run_cli("hook", "session-start", "--harness", "generic")
        rc, out, _ = self._run_cli(
            "dream", "--if-due", "--cooldown-hours", "24", "--min-sessions", "3", "--json",
        )
        self.assertEqual(rc, 0)
        ran = json.loads(out)
        self.assertFalse(ran.get("skipped", False))
        self.assertEqual(ran["gate"]["reason"], "min_sessions")

        # Test `--auto-apply` on fresh expired + topic_merge archive records.
        self._write_note(
            "lore_auto_expired",
            title="Auto expire test note",
            summary="Should retire immediately when run with oldhand dream --auto-apply.",
            expires_at="2020-02-02",
            topics=["auth-token"],
        )
        self._run_cli("rebuild")
        rc, out, _ = self._run_cli("dream", "--auto-apply", "--force", "--json")
        self.assertEqual(rc, 0)
        auto_dossier = json.loads(out)
        auto_ids = {p["meta"].get("record_id") for p in auto_dossier["auto_applied"]}
        self.assertIn("lore_auto_expired", auto_ids)

    def test_setup_active_claude_antigravity_cursor_codex_and_undo(self):
        # 1. Claude --active: preserves existing user settings/hooks, idempotent, full surgical undo.
        settings_path = self.root / ".claude" / "settings.json"
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(json.dumps({
            "permissions": {"allow": ["Read"]},
            "hooks": {
                "SessionStart": [{"hooks": [{"type": "command", "command": "echo user-start"}]}]
            },
        }, indent=2) + "\n", encoding="utf-8")

        # Dry run changes nothing.
        rc, out, _ = self._run_cli("setup", "claude", "--active")
        self.assertEqual(rc, 0)
        self.assertIn("Dry run only", out)
        self.assertFalse((self.root / ".claude" / "rules" / "oldhand.md").exists())
        self.assertFalse((self.root / ".claude" / "commands" / "oldhand-dream.md").exists())

        # Apply.
        rc, out, _ = self._run_cli("setup", "claude", "--active", "--apply")
        self.assertEqual(rc, 0)
        self.assertTrue((self.root / ".claude" / "rules" / "oldhand.md").is_file())
        self.assertTrue((self.root / ".claude" / "commands" / "oldhand-dream.md").is_file())
        merged = json.loads(settings_path.read_text(encoding="utf-8"))
        self.assertEqual(merged["permissions"], {"allow": ["Read"]})
        self.assertEqual(len(merged["hooks"]["SessionStart"]), 2)
        self.assertEqual(
            merged["hooks"]["Stop"][0]["hooks"][0]["command"],
            "oldhand hook stop --harness claude",
        )

        # Idempotent re-apply.
        rc, out, _ = self._run_cli("setup", "claude", "--active", "--apply")
        self.assertEqual(rc, 0)
        self.assertIn("already up to date", out)

        # Undo (without needing --active) removes ONLY Oldhand hooks and Oldhand files.
        rc, _, _ = self._run_cli("setup", "claude", "--undo", "--apply")
        self.assertEqual(rc, 0)
        self.assertFalse((self.root / ".claude" / "rules" / "oldhand.md").exists())
        self.assertFalse((self.root / ".claude" / "commands" / "oldhand-dream.md").exists())
        reverted = json.loads(settings_path.read_text(encoding="utf-8"))
        self.assertEqual(reverted["permissions"], {"allow": ["Read"]})
        self.assertEqual(len(reverted["hooks"]["SessionStart"]), 1)
        self.assertNotIn("Stop", reverted["hooks"])

        # Malformed settings JSON refuses before writing anything.
        settings_path.write_text("{broken json", encoding="utf-8")
        rc, _, err = self._run_cli("setup", "claude", "--active", "--apply")
        self.assertEqual(rc, 1)
        self.assertIn("Refusing invalid JSON", err)
        self.assertFalse((self.root / ".claude" / "rules" / "oldhand.md").exists())
        settings_path.unlink()

        # 2. Antigravity --active: preserves existing hook groups in .agents/hooks.json.
        agy_hooks = self.root / ".agents" / "hooks.json"
        agy_hooks.parent.mkdir(parents=True, exist_ok=True)
        agy_hooks.write_text(json.dumps({
            "harness-rsi-telemetry": {"Stop": [{"type": "command", "command": "echo rsi"}]}
        }, indent=2) + "\n", encoding="utf-8")

        rc, _, _ = self._run_cli("setup", "antigravity", "--active", "--apply")
        self.assertEqual(rc, 0)
        self.assertTrue((self.root / ".agents" / "rules" / "oldhand.md").is_file())
        self.assertTrue((self.root / ".agents" / "skills" / "oldhand-dream" / "SKILL.md").is_file())
        agy_data = json.loads(agy_hooks.read_text(encoding="utf-8"))
        self.assertIn("harness-rsi-telemetry", agy_data)
        self.assertIn("oldhand-active", agy_data)

        rc, _, _ = self._run_cli("setup", "antigravity", "--undo", "--apply")
        self.assertEqual(rc, 0)
        self.assertFalse((self.root / ".agents" / "rules" / "oldhand.md").exists())
        self.assertFalse((self.root / ".agents" / "skills" / "oldhand-dream" / "SKILL.md").exists())
        agy_reverted = json.loads(agy_hooks.read_text(encoding="utf-8"))
        self.assertEqual(list(agy_reverted.keys()), ["harness-rsi-telemetry"])

        # 3. Cursor & Codex --active install rule/block and print clear note about manual dream triggers.
        rc, out, _ = self._run_cli("setup", "cursor", "--active", "--apply")
        self.assertEqual(rc, 0)
        self.assertTrue((self.root / ".cursor" / "rules" / "oldhand.mdc").is_file())
        self.assertTrue((self.root / ".cursor" / "rules" / "oldhand-dream.mdc").is_file())
        self.assertIn("Cursor project hooks are not auto-installed", out)
        self._run_cli("setup", "cursor", "--undo", "--apply")
        self.assertFalse((self.root / ".cursor" / "rules" / "oldhand-dream.mdc").exists())

        agents_md = self.root / "AGENTS.md"
        agents_md.write_text("# Workspace rules\n", encoding="utf-8")
        rc, out, _ = self._run_cli("setup", "codex", "--active", "--apply")
        self.assertEqual(rc, 0)
        self.assertIn("oldhand dream", agents_md.read_text(encoding="utf-8"))
        self.assertIn("no standardized project hook schema", out)
        self._run_cli("setup", "codex", "--undo", "--apply")
        self.assertEqual(agents_md.read_text(encoding="utf-8"), "# Workspace rules\n")

    def test_setup_active_symlink_escape_and_hook_subprocess(self):
        # Verify real CLI subprocess handles piped stdin for `hook session-start`.
        proc = subprocess.run(
            [
                sys.executable, "-m", "oldhand.cli",
                "--root", str(self.root),
                "hook", "session-start", "--harness", "claude",
            ],
            cwd=self.root,
            input=json.dumps({"session_id": "subproc-1", "cwd": str(self.root)}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        payload = json.loads(proc.stdout)
        self.assertIn("hookSpecificOutput", payload)

        # Verify symlink escapes are refused before touching .claude or .agents targets.
        outside = Path(self.temp.name).parent / f"oldhand-symlink-escape-{os.getpid()}"
        outside.mkdir(exist_ok=True)
        self.addCleanup(lambda: outside.rmdir() if outside.exists() and not any(outside.iterdir()) else None)
        for folder in (".claude", ".agents"):
            link = self.root / folder
            try:
                link.symlink_to(outside, target_is_directory=True)
            except OSError as error:
                self.skipTest(f"symlinks unavailable: {error}")
            harness_name = "claude" if folder == ".claude" else "antigravity"
            rc, _, err = self._run_cli("setup", harness_name, "--active", "--apply")
            self.assertEqual(rc, 1)
            self.assertIn("outside repository root", err)
            link.unlink()


if __name__ == "__main__":
    unittest.main()
