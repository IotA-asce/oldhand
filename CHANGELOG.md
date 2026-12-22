# Changelog

All notable user-facing changes to Oldhand will be documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and Oldhand uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html) for
released versions.

## [Unreleased]

## [0.10.0b3] - 2026-12-23

### Added

- Linked notes. A record that names another record's id or file is now linked to it, with no `relate` command needed. `oldhand search` lists up to five linked notes after its results, and automatic search in Claude Code adds up to two. Matches and their order are unchanged. See [docs/CLI_SPEC.md](docs/CLI_SPEC.md#linked-notes).
- `oldhand links` suggests links between similar records and prints the command to accept each one. It never writes a link itself. `oldhand rebuild` makes the same suggestions for records you just wrote.

### Changed

- `oldhand backlinks` includes mentions, with type `mentions`.
- `oldhand usage` counts linked notes listed after searches, and how many were opened that no recent search had returned.

## [0.10.0b2] - 2026-12-22

### Added

- `oldhand quickstart` sets up memory for a project in one step: it creates or reuses an archive, connects Claude Code, and runs the installed hook with a real search to show that it works. See [docs/CLI_SPEC.md](docs/CLI_SPEC.md#quickstart).
- Automatic search in Claude Code. `oldhand hook prompt` searches with each message and returns at most three notes that share its subject. `quickstart` installs it.
- `oldhand setup --project DIR` chooses the project that receives the files.
- `python -m oldhand` works, as does `python /path/to/oldhand` for a source checkout.
- `validate` and `rebuild` warn when a record still holds the template text from `oldhand new`.

### Changed

- `oldhand setup` writes to the current project instead of the archive folder, where the agent never saw the files. `oldhand --root DIR setup` without `--project` still writes to `DIR`.
- Commands that read an archive, and `new`, now exit 1 with setup instructions when there is none. Reads used to report no results, exit 0, and create `.oldhand/` and `metrics/` in the current folder.

### Fixed

- Session start in a new archive explains how to save the first note instead of announcing AutoDream.

## [0.10.0b1] - 2026-12-22

### Added

- `--profile default|legacy` on `oldhand search` and `oldhand rebuild`, plus the `OLDHAND_RETRIEVAL_PROFILE` environment variable. `legacy` reproduces `0.6.0b1` tokenization and ranking. Changing the profile rebuilds the local index. A plain `oldhand rebuild` returns to `default`, so set the variable to stay on `legacy`. See [docs/CLI_SPEC.md](docs/CLI_SPEC.md#retrieval-profiles).
- `oldhand search --strict-phrase` returns only records that contain every double-quoted phrase within one field or section. Without the flag, quoted phrases remain a ranking boost.
- `tools/offline_eval/run_offline_eval.py` compares both profiles on a private archive. It reads the source without changing it, works in a temporary copy, and exports aggregate numbers only. It ships in the source distribution, not the wheel.
- Optional `.oldhandignore` at the archive root: listed paths (fnmatch patterns, gitignore-like component matching) are skipped by collection discovery, validation, indexing and search, so an excluded project or an in-workspace backup can no longer duplicate IDs or block write commands. A leading `/` anchors a pattern to the root, as in gitignore. Editing the file invalidates the index. See [docs/CLI_SPEC.md](docs/CLI_SPEC.md#excluding-paths-with-oldhandignore).
- Opt-in private conversation archive (`oldhand conv`) with canonical JSONL event logs, disposable FTS5 `index.db`, pre-persistence secret redaction, scope isolation, replay deduplication, fork ancestry, and complete erasure (`forget`/`purge`) with anti-resurrection tombstones (`src/oldhand/conversations.py`, `src/oldhand/conv_cli.py`).
- Host transcript normalizers and destination-gated cross-host recall for Antigravity (`agy`), Codex (`codex`), and Claude Code (`claude`) with explicit `CoverageGap` detection (`src/oldhand/adapters.py`).
- Timeline, exact verbatim quote, identifier, speaker, timezone-aware relative chronology, ordinal, and ambiguity-aware search (`src/oldhand/conv_search.py`).
- Active state tracking (decisions, supersession chains, explicit prohibitions, pending work, revocations) and bounded context selector (`12k` frozen preset, shadow receipts, rollover cooldown) (`src/oldhand/selector.py`).
- Path C continuation protocol (`prepare_continuation`, `acknowledge_continuation`, `inspect_receipts`) with SHA-256 checkpoints, open-tool reconciliation, and stale-revision protection (`src/oldhand/continuation.py`).
- Held-out qualification suite (`benchmarks/conv_qualification.py`) and 100,000-event local overhead benchmark (`benchmarks/conv_stress_100k.py`), plus [docs/CONVERSATIONAL_MEMORY.md](docs/CONVERSATIONAL_MEMORY.md).

### Changed

- Searches on an unchanged archive check file metadata instead of hashing every record, which makes them faster on large archives (macOS and Linux only).

### Fixed

- Default search ranking, which regressed in `0.7.0b1` and stayed that way through `0.9.0b1`. Text scores were compressed so much that a high-importance record with a weaker match could outrank an exact one. Relevance now combines saturated and min-max BM25, and matching more of the query counts for more. The index rebuilds itself on the first search after upgrading. `tests/test_retrieval_regression.py` guards against a repeat.
- `oldhand hook post-tool --harness antigravity` now reads Antigravity's nested `toolCall: {name, args}` payload, so its tool errors carry the real tool name instead of `unknown` and its file edits (`args.Path`) are recorded as file touches.
- On Windows the index could miss an edit that kept the file size and modified time, because `st_ctime` there is the creation time. The stat-only freshness shortcut is now used only on POSIX; Windows also checks the content fingerprint before reusing the index.
- The session-start hook now injects only `current` critical/invariant records. Historical and resolved records were presented as standing rules and, with the two-rule limit, could push a live rule out of the brief. They remain searchable.

## [0.9.0b1] - 2026-12-14

### Added

- Opt-in abstention cutoffs on `oldhand search`: `--min-score N` and corpus-independent
  `--min-coverage R` (`0..1`), plus per-hit `coverage` and filtered counts in `--json`
  and text output.
- `oldhand sync-skills --source <dir>... [--output skills] [--trust local|repo] [--dry-run] [--json]`
  for on-demand skill indexing across flat (`*/SKILL.md`) and plugin (`*/skills/*/SKILL.md`)
  directories with strict `realpath` symlink-escape protection and trust-tier tagging.
- Non-blocking security, privacy, and procedure hygiene warnings in `oldhand validate`
  covering secret/credential patterns, messaging JIDs/phone numbers, prompt-injection or
  standing-permission phrases, and missing `## Verification` sections on procedures.
- AutoDream `stale_procedure` detector in `oldhand dream` flagging untouched procedure
  records for review without auto-mutating canonical notes.

## [0.8.0b1] - 2026-12-13

### Added

- Active-operation harness hooks (`oldhand hook session-start|post-tool|stop`)
  with `--harness claude|antigravity|generic` and `--budget N` for live git-diff
  briefs, critical invariant reminders, local `.oldhand/sessions.jsonl`
  telemetry, and loop-guarded turn checks.
- Offline AutoDream consolidation (`oldhand dream`, `oldhand dream-status`,
  `oldhand dream-apply`, `oldhand dream-reject`) detecting expired records,
  stale temporary notes, singleton topic-sprawl merges, drifted anchors,
  conflict/compact candidates, weak summaries, unindexed missed-search evals,
  and repeated active-session friction/unanchored hotspots under `.oldhand/dream/`
  with cooldown, signal, and backlog gates.
- Opt-in active harness installation via `oldhand setup <harness> --active`
  (adding `antigravity`, merging project-scoped hooks into
  `.claude/settings.json` / `.agents/hooks.json`, and installing
  `/oldhand-dream` commands, skills, or rules with full `--undo` cleanup).

### Changed

- Updated `README.md` (GitHub and PyPI landing page), `pyproject.toml`, and
  install documentation to showcase `0.7.0b1` retrieval/anchor/feedback features
  alongside Active Operation and AutoDream.

## [0.7.0b1] - 2026-12-10

### Added

- Abstention (`"expect": []`) evaluation and regression checks in
  `oldhand eval` (`abstention_queries`, `abstention_rate`) and privacy-audited
  `oldhand metrics --full --export`.
- Quoted exact-phrase queries (`"exact phrase"`) and exact compound-identifier
  priority in `fts_query()` and `search()`.
- Corpus and ranker identity provenance (`corpus_sha256`, `ranker_id`,
  `ranker_sha256`, `ranker_config`) in `oldhand eval --save`, plus explicit
  comparison classification (`fixed-input`, `archive-changed`, `ranker-changed`,
  `archive-and-ranker-changed`, or `legacy`) on `oldhand eval --against`.
- Explicit approximate output token budgets (`--budget N`) on `oldhand search`,
  `oldhand show`, and `oldhand show --section`, preserving valid JSON, record
  identity, and clear truncation/budget-exceeded notices even on tiny budgets.
- Schema-2 local retrieval log events in `.oldhand/retrieval.jsonl` with
  `event_id`, `output_tokens`, `budget`, `truncated`, `partial`, and bounded
  15-minute `from_event_id` search-to-show attribution, plus output-volume
  accounting in `oldhand usage` and `oldhand metrics` (keeping legacy events
  explicitly marked unknown).
- Durable local usefulness feedback (`oldhand feedback`,
  `oldhand feedback-summary`, and read-only `oldhand feedback-propose`) stored
  under `feedback/events.jsonl` outside `.oldhand/` with latest-wins correction
  semantics and privacy-audited aggregate export in `oldhand metrics`.
- Structured relative code anchors (`anchors:` frontmatter, `new --anchors`,
  `oldhand anchor --add/--remove`) with missing-file and git-commit drift
  checks in `doctor` and `conflicts`.
- Proactive file-context retrieval (`oldhand context --files ...` /
  `--git-diff`) combining anchor matches, path/filename mentions, and
  path-token lexical search with optional `--expand`.
- Targeted section reads (`oldhand show <id> --section <heading>`) with
  ancestry disambiguation (`Parent > Child`), partial-scope notices, and
  Obsidian footer exclusion.
- Advisory cross-record polarity contradiction hints in `oldhand conflicts`,
  powered by an inverted token posting index.
- Cross-platform re-entrant advisory file locking (`archive_lock`) protecting
  archive mutations, index rebuild/sync, experience trace updates, and daily
  metrics snapshots.
- Incremental SQLite delta indexing (`_try_incremental_sync`) when Markdown
  files change between reads without version/tokenizer/schema shifts.
- Active `expires_at` validation and enforcement across `search`, `list`,
  `doctor`, `conflicts`, and `new --expires-at`.
- Graph-aware `search` output: inline active `contradicts` warnings,
  `caused_by`/`depends_on` `related_context`, and opt-in `--expand` for 1-hop
  neighbor inclusion.

- Inclusive `oldhand metrics --since YYYY-MM-DD --until YYYY-MM-DD` reports
  and exports, with missing daily snapshots marked as unknown coverage.
- Metrics log existence, valid/malformed/blank row counts and observed date bounds,
  including empty and malformed-only logs, with content-free additive exports.

- Offline `oldhand guide [topic]` writing, vocabulary, importance, lifecycle and
  exclusion guidance, available from an installed package without an archive.
- Installed-wheel create/find/retire walkthrough validation for the guide.

### Changed

- Targeted R7 retrieval refinements: separated section-row headings from parent
  titles in FTS indexing (`index_layout` v2) to eliminate section-title IDF
  distortion, broadened `_IDENT` to `SCREAMING_SNAKE_CASE` with symmetric
  query-side expansion, and added bounded query-term coordination scoring
  (all within `[0, TEXT_WEIGHT]` so metadata ceilings and synthetic benchmark
  scores stay unchanged at `1.0`).
- FTS5 indexing now uses `porter unicode61 remove_diacritics 2` stemming,
  query stopword filtering, and query-independent BM25 saturation scoring
  (synthetic benchmark `recall@1/3/5` and `MRR@5` stay `1.0` with stopword
  noise removed from `returned_ids`).

- Metrics now label available-log totals and distinct-record open rates with
  exact numerators; tiny nonzero rates retain precision. Additive schema-2
  exports continue to read schema-1 history without rewriting it.
- Compact project setup guidance now includes selective reading and writing,
  rare importance labels, and on-demand guide commands. Existing marked blocks
  upgrade through the same preview/apply/undo ownership contract.

## [0.6.0b3] - 2026-11-04

### Added

- Native Windows support, with required verification on Windows Python
  3.10–3.13 alongside Linux and macOS.
- Clean wheel-install checks on all three platforms, exercising the native
  console entry point, Unicode paths and records, JSON output, search, and
  Obsidian graph generation.
- Windows PowerShell installation guidance and the Windows package classifier.

### Fixed

- Windows source launchers use correct CRLF line endings and quoted, scoped
  environment assignments, allowing safe reinstallation and uninstallation.
- CLI consumers and the demo explicitly exchange UTF-8 instead of assuming
  the Windows ANSI code page matches stored memory text.
- Synthetic benchmark identity is stable across LF and CRLF checkouts.
- Tests cover native launcher execution and correct path quoting rather than
  relying on Unix-only encoding, path, or line-ending assumptions.

## [0.6.0b2] - 2026-11-04

### Added

- Native Obsidian graph navigation on original memory notes with topic hubs,
  typed relationship links, and automatic refreshes after opting in through
  `oldhand obsidian`.
- Safe graph-note ownership and cross-collection links, preserving authored
  record content and excluding generated navigation from search ranking.
- Direct documentation and Obsidian guide links in PyPI project metadata.

### Fixed

- README documentation, badge, image, and section links use absolute URLs so
  they work on PyPI as well as GitHub. Documentation targets reflect the
  current repository layout.
- Installation and Obsidian guidance now describe the published beta feature.

## [0.6.0b1] - 2026-09-19

First release under the name **Oldhand**, and the first installable one.

### Changed - renamed from Lore

The project was called Lore. Every name that kept it collided on PyPI:
`lore` is an unrelated machine-learning framework, `lore-memory` is a direct
competitor with near-identical messaging, and `lore-cli` is another
developer tool. `pip install lore` could never have been offered, and
search would have sent users to a competitor.

- Distribution, console command and import package are all `oldhand`.
- `OLDHAND_ROOT` replaces `LORE_ROOT`. `LORE_ROOT` is still read, so existing
  archives keep working; `OLDHAND_ROOT` wins when both are set.
- The index directory is now `.oldhand/` holding `oldhand.db`. It is derived
  state: delete the old `.lore/` directory, and the next command rebuilds.
- Metrics snapshots and index metadata record `oldhand_version`. The former
  `lore_version` key is still accepted, so metrics history recorded before
  the rename is not retroactively treated as malformed.

### Added

- Standard Python packaging, published to PyPI. `pipx install oldhand`
  replaces cloning the repository and running a script from inside it.
- A CI job that builds the wheel and sdist, installs the wheel into a clean
  virtual environment, runs the console script, and publishes checksums.
- Community, security and contribution guidance for the public launch.
- An evidence guide separating field observations, controlled interventions
  and synthetic regression results.
- A versioned, reproducible synthetic retrieval benchmark with a checked-in
  baseline.
- `LORE_DEBUG`/`OLDHAND_DEBUG` surfaces metrics-recording failures that were
  previously swallowed in silence.

### Fixed

- The `path` field in JSON output was rendered with the platform separator,
  so it came back with backslashes on Windows. It is now POSIX everywhere.
- Daily metrics were written from an `atexit` handler, which depended on
  interpreter finalization and did not run reliably on Python 3.13. Recording
  is now deterministic, under `try`/`finally`.
- `metrics --export` rejected any PEP 440 pre-release version string.

### Project layout

The CLI moved from `tools/lore/lore.py` to `src/oldhand/cli.py`, and tests
moved to `tests/`. Behaviour is unchanged; 187 tests pass on Python
3.10-3.13 on Linux and macOS.

## Pre-launch archive notes

### Added

- Community, security, and contribution guidance for the public launch.
- An evidence guide that keeps field observations, controlled interventions,
  and synthetic regression results separate.
- A versioned, reproducible synthetic retrieval benchmark and checked-in
  baseline result artifact.

### Changed

- Release documentation now distinguishes local archive evidence from
  generalizable product claims.

### Release checklist

Before cutting the next public release:

- [ ] Choose and document the canonical public package and project identity.
- [ ] Run the full test suite on supported Python versions and operating
  systems in CI.
- [ ] Run `python -B tools/run_synthetic_benchmark.py --verify` and review any
  baseline change in `benchmarks/synthetic/results.json`.
- [ ] Run the repository-history and example-data audit; resolve or explicitly
  accept every finding before changing repository visibility.
- [ ] Verify package build artifacts in a clean environment and record their
  checksums.
- [ ] Review this file, assign the release version/date, create an annotated
  tag, and attach release notes plus package artifacts to the GitHub release.

### Known limitations

- Published field measurements and controlled interventions currently come
  from one archive; they are not independent validation.
- The synthetic benchmark is a deterministic regression fixture, not a
  realistic adoption or retrieval-quality benchmark.
- Replay evaluates already-recorded discovery traces and never executes an
  agent or predicts unseen outcomes.
- Windows, Linux, and macOS are verified on Python 3.10–3.13. POSIX shell
  integration tests are platform-scoped; Windows has native launcher and
  package-install coverage.
- Package-installation ergonomics must be verified from a clean environment
  before being claimed as supported.
- Lore is local software, not an access-control, backup, secret-management, or
  compliance system.

## Historical releases

Historical tags predate this changelog. Do not infer that a release exists
from a README or source version string; the next public release will receive
an explicit dated section only when its annotated tag and GitHub Release are
published.

[Unreleased]: https://github.com/IotA-asce/oldhand/compare/v0.8.0b1...HEAD
[0.8.0b1]: https://github.com/IotA-asce/oldhand/compare/v0.7.0b1...v0.8.0b1
[0.7.0b1]: https://github.com/IotA-asce/oldhand/compare/v0.6.0b3...v0.7.0b1
[0.6.0b3]: https://github.com/IotA-asce/oldhand/compare/v0.6.0b2...v0.6.0b3
[0.6.0b2]: https://github.com/IotA-asce/oldhand/compare/v0.6.0b1...v0.6.0b2
[0.6.0b1]: https://github.com/IotA-asce/oldhand/releases/tag/v0.6.0b1
