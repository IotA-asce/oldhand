# Conversational Memory & Cross-Host Continuation

Oldhand includes an opt-in, local-first private conversation archive (`oldhand conv`) with exact source recall, active decision/prohibition tracking, and bounded Path C continuation across supported coding agents.

## Privacy Notice & Storage Guarantees

- **Opt-in by default:** Conversation capture starts disabled (`capture_enabled: false`) for every workspace and branch scope.
- **Private local store:** Events live outside tracked Git repositories in `~/.local/share/oldhand/conversations` (override with `OLDHAND_CONVERSATIONS_DIR`), with owner-only `0700`/`0600` POSIX permissions.
- **Pre-persistence secret redaction:** API keys, bearer tokens, private keys, and credential assignments are scrubbed before writing to `events/<conv_id>.jsonl` or indexing in `index.db`.
- **Disposable index:** `index.db` (FTS5) can be deleted and rebuilt at any time from canonical `events/*.jsonl` + `meta.db` via `oldhand conv rebuild-index`.
- **Retention & complete erasure:** Unpinned conversations expire after 30 days of inactivity by default. `oldhand conv forget <conv_id>` erases source events, derived active state, checkpoints, and index entries, vacuums SQLite + truncates WALs, and writes salted hash tombstones so re-importing the same transcript never resurrects deleted content.

## Tested Host Support Matrix (2026-12-15)

| Host | Surface | Mode | Status |
|---|---|---|---|
| **Antigravity CLI (`agy 1.5.20`)** | macOS `15.7.7` arm64 | Path C (Automatic Continuation) + `hooks.json` | **Verified** (bidirectional `codex <-> agy` handoffs tested) |
| **Codex CLI (`0.164.0`, `-m gpt-6-astra`)** | macOS `15.7.7` arm64 | Path C (Automatic Continuation) + rollout JSONL | **Verified** (`-75.6%` input tokens in E2E; `-77.8%` in 50-turn pilot) |
| **Claude Code CLI (`2.1.310`)** | macOS `15.7.7` arm64 | Normalized JSONL adapter & offline handoff | **Offline verified / Live blocked** (expired OAuth on test machine) |

## CLI Quick Reference

```bash
oldhand conv status --json
oldhand conv consent --enable --allow-dest codex --allow-dest antigravity
oldhand conv ingest --host codex --file path/to/rollout.jsonl --json
oldhand conv search "query" --speaker user --relative-day yesterday --tz-offset +05:30 --json
oldhand conv show evt_<id> --json
oldhand conv state --json
oldhand conv select <conv_id> --budget 12000 --mode shadow --json
oldhand conv continue <conv_id> --dest-host antigravity --json
oldhand conv ack <cp_id> --dest-host antigravity --dest-session-id <id> --expected-revision <rev> --json
oldhand conv inspect --json
oldhand conv export backup.json --json
oldhand conv forget <conv_id> --json
oldhand conv consent --disable
oldhand conv purge --json
```

## Rollback & Troubleshooting

- **Immediate rollback:** Run `oldhand conv consent --disable` to stop capture and continuation immediately while preserving native host operation.
- **Corrupted index:** Run `oldhand conv rebuild-index` to regenerate `index.db` from canonical JSONL logs without data loss.
- **Known limitations:** `agy 1.5.20` and `codex 0.164.0` do not expose pre-inference history-replacement hooks (Paths A and B are unsupported on those builds; Path C fresh-session continuation is used). Billing dollar cost is reported as `unknown` when running under subscription/account auth.
