# Oldhand CLI

Install Oldhand from PyPI or an editable checkout. The `oldhand` console command
runs on Windows, macOS, and Linux. `python -m oldhand.cli` provides the same
interface when the console script is not on PATH.

## Install

```bash
python -m pip install --upgrade oldhand==0.10.0b2
```

For source development, run `python -m pip install -e .` from the checkout.

CLI output, including JSON and redirected output on Windows, is UTF-8. Python
subprocess callers should pass `encoding="utf-8"` when decoding stdout and
stderr; the Windows default code page may not represent memory content.

## Implemented commands

```bash
oldhand --version
oldhand guide [writing|vocabulary|importance|lifecycle|exclusions]
oldhand quickstart [--archive DIR] [--project DIR] [--yes]
oldhand init <path> [--json]
oldhand setup <claude|antigravity|codex|cursor|opencode> [--project DIR] [--active] [--undo] [--apply]
oldhand hook <session-start|prompt|post-tool|stop> [--harness <claude|antigravity|generic>] [--budget N] [--json]
oldhand dream [--if-due] [--force] [--auto-apply] [--stale-days N] [--max-proposals N] [--cooldown-hours H] [--min-sessions N] [--json]
oldhand dream-status [--json]
oldhand dream-apply <proposal-id> [--mark-done] [--json]
oldhand dream-reject <proposal-id> [--reason TEXT] [--json]
oldhand validate [--json]
oldhand rebuild [--strict] [--profile <default|legacy>]
oldhand search "query"
oldhand search --history "query"
oldhand search "query" --collection <name> --scope <scope> --type <type> --topic <topic> --status <status> --importance <level> --limit N [--expand] [--min-score N] [--min-coverage R] [--strict-phrase] [--profile <default|legacy>] [--budget N] [--json]
oldhand show <id> [--section HEADING] [--budget N] [--json]
oldhand context (--files <path>... | --git-diff) [--limit N] [--collection <name>] [--expand] [--json]
oldhand backlinks <id> [--json]
oldhand links [<id>] [--limit N] [--json]
oldhand sync-skills --source <dir>... [--output skills] [--trust local|repo] [--dry-run] [--json]
oldhand list [--history] [--type <type>] [--topic <topic>] [--status <status>] [--importance <level>] [--collection <name>] [--limit N] [--json]
oldhand topics [--collection <name>] [--limit N] [--json]
oldhand collections [--json]
oldhand stats
oldhand selftest
oldhand usage
oldhand new --title "..." --type <type> --importance <level> [--id ID] [--summary TEXT] [--knowledge TEXT] [--verification TEXT] [--topics CSV] [--anchors CSV] [--scope SCOPE] [--risk RISK] [--durability TERM] [--evidence LEVEL] [--status STATUS] [--expires-at DATE] [--collection NAME] [--dry-run] [--json]
oldhand relate <source-id> <relation-type> <target-id>
oldhand unrelate <source-id> <relation-type> <target-id>
oldhand supersede <old-id> --by <replacement-id>
oldhand status <id> <current|resolved|deprecated|historical>
oldhand rename <old-id> <new-id>
oldhand topic <id> (--add <topic> | --remove <topic>)
oldhand anchor <id> (--add <path> | --remove <path>)
oldhand classify <id> [--importance ...] [--scope ...] [--risk ...] [--durability ...] [--evidence ...]
oldhand compact --into <target-id> <source-id>... [--dry-run] [--json]
oldhand run-start --task <text> --evaluator <name> [--id <id>] [--policy <name>] [--goal maximize|minimize] [--workers N] [--workspace-ref <ref>] [--json]
oldhand attempt-add <run-id> --id <attempt-id> --parent <root|attempt-id> --proposal <text> [--artifact-ref <ref>] [--policy-version <name>] [--json]
oldhand attempt-evaluate <run-id> <attempt-id> --score N (--correct|--incorrect) --outcome <success|failure|error> [--cost N] [--duration-ms N] [--diagnostics-ref <ref>] [--json]
oldhand run-finish <run-id> [--json]
oldhand run-validate [<run-id>] [--json]
oldhand runs [--status active|completed] [--json]
oldhand run-show <run-id> [--json]
oldhand replay <run-id> --policy <breadth|depth|score-greedy> --budget N [--workers N] [--beta-cost N] [--beta-parallel N] [--json]
oldhand policy-compare <policy>... --budget N [--goal maximize|minimize] [--incumbent <policy>] [--holdout N] [--evaluator <name>] [--workers N] [--beta-cost N] [--beta-parallel N] [--json]
oldhand explore-context <query> --workers N [--history-branches N] [--per-branch N] [--json]
oldhand run-distill <run-id> <attempt-id> --title <text> --type <type> --importance <level> --topics <csv> [--summary TEXT] [--scope SCOPE] [--risk RISK] [--durability TERM] [--collection NAME] [--id <id>] [--dry-run] [--json]
oldhand doctor [--limit N]
oldhand conflicts [--threshold N]
oldhand eval [--save <name>] [--against <name>]
oldhand feedback <event-id|latest> --label <useful|irrelevant|stale|missed|absent> [--sufficiency <summary_sufficient|full_read_needed|unknown>] [--changed-task <yes|no|unknown>] [--judge <human|agent|unknown>] [--json]
oldhand feedback-summary [--json]
oldhand feedback-propose [--split regression|holdout] [--judge human|agent|unknown] [--json]
oldhand metrics [--full] [--export <path>] [--since YYYY-MM-DD --until YYYY-MM-DD]
oldhand obsidian
oldhand conv <subcommand> [...]
```

Each has its own section below, except `oldhand conv`, the opt-in private
conversation archive covered in [CONVERSATIONAL_MEMORY.md](CONVERSATIONAL_MEMORY.md). `oldhand --help` is authoritative if this list
and the parser ever disagree.

## Search cutoffs and skill import

Search scores candidate rows before collapsing them by record. It applies
`--min-score` first, then `--min-coverage` (0 through 1) to the survivors.
Coverage measures atomic terms present in the selected row with stemming.
With at most one atomic term the value is 1. A section hit can therefore differ
from a whole-record hit. Inspect `coverage`, `filtered_below_min_score` and
`filtered_below_min_coverage` in unbudgeted JSON with both filters enabled.
An empty result can mean candidates fell below a cutoff.

```bash
oldhand sync-skills --source ./skills --source ./plugins --trust repo --dry-run
oldhand sync-skills --source ./skills --source ./plugins --trust repo
oldhand validate
```

Each root is scanned for `*/SKILL.md` and `*/skills/*/SKILL.md`. Files resolving
outside that root are skipped. First occurrence wins for duplicate names
ignoring case. Imports write to `memory/skills/` by default and rebuild on
changes. Check for filename collisions before writing. Trust tags (`local`
by default or `repo`) record provenance only. Review content and embedded
source paths before committing. This is an explicit import with no watcher.

Validation checks summaries and bodies for possible credentials. Skill and
procedure records also get phone/JID and suspicious instruction checks.
Use topic `procedure` or a title starting with `Procedure:` and provide a
concrete `## Verification` section. These warnings neither redact data nor
block validation by themselves.

A record that still holds the template text written by `oldhand new` is reported
as a warning by `validate` and `rebuild`.

## Quickstart

`oldhand quickstart` takes a project from an installed package to working memory
in Claude Code.

1. **Project:** `--project`, else the Git root of the current folder, else the
   current folder. The home folder is refused, because `~/.claude/` there is
   configuration for every project.
2. **Archive:** `--archive` (or the global `--root`), else `OLDHAND_ROOT` or
   `LORE_ROOT`, else the nearest folder at or above the project that already
   holds Oldhand notes, else a new `memory/` in the project. An unrelated
   `memory/` folder is refused.
3. It lists the files it will write and asks. Without a terminal it writes
   nothing unless `--yes` is given.
4. It creates the archive if needed, with one low-importance starter note that
   you can delete, and applies the same files as `setup claude --active`, with
   pinned hooks (see below).
5. It runs the saved prompt hook command and checks that a note comes back. If
   not, it says why and exits 1.

In a Git repository, `.claude/settings.local.json`, `.oldhand/` and
`metrics/daily.jsonl` are added to `.git/info/exclude` unless already ignored.
Running it again changes nothing that is already in place.

### Commands without an archive

Commands that read an archive, and `new`, exit 1 and create nothing when the
resolved root has none, instead of reporting that nothing was found or starting
a second archive by accident. An archive with an empty
`memory/` is still an archive.

## Project-local harness setup

`oldhand setup` writes no files by default. It prints the exact unified diff for
a small, project-local instruction that tells an agent to search Oldhand before
changing an area with uncertain constraints. Pass `--apply` only after
reviewing that diff. `--undo --apply` removes only Oldhand's marked content.

The generated block stays under 25 lines including ownership markers. It covers
task-specific search triggers, reading summaries before selectively opening
records, inspecting evidence, and writing only knowledge worth remembering.
Recording nothing is allowed; critical importance is rare. Detailed writing
guidance stays on demand through `oldhand guide writing` and the other guide
topics, rather than being inserted into every setup block. Applying setup again
upgrades an older marked block while preserving surrounding user instructions.

Only active setup for Claude and Antigravity installs project hooks. Setup does
not provision credentials, MCP servers or user-level configuration.

- `claude` creates the dedicated `.claude/rules/oldhand.md` file when it does not
  already exist. With `--active`, it also merges project-scoped hooks into
  `.claude/settings.json` (`SessionStart`, `PostToolUse`, `Stop`) and installs
  `.claude/commands/oldhand-dream.md`.
- `antigravity` creates the dedicated `.agents/rules/oldhand.md` file when it does
  not already exist. With `--active`, it also merges the `oldhand-active` group into
  `.agents/hooks.json` and installs `.agents/skills/oldhand-dream/SKILL.md`.
- `cursor` creates `.cursor/rules/oldhand.mdc` as an agent-requested rule, not an
  always-applied rule. With `--active`, it also installs `.cursor/rules/oldhand-dream.mdc`
  and prints a reminder to trigger `oldhand dream` directly since Cursor hooks are
  not auto-installed.
- `codex` and `opencode` update only an already-existing root `AGENTS.md`;
  Oldhand will not create or overwrite that shared instruction file.

The files go into `--project`, else the current Git repository or folder. When
`--root` is given without `--project`, they go into that root.

If the archive is not the project itself, or `quickstart` is used, Claude hooks
are **pinned**: they use the full path of the running Oldhand and `--root`, so
they do not depend on `PATH` or `OLDHAND_ROOT`. Pinned hooks go in the personal
`.claude/settings.local.json` and include the `prompt` hook. Otherwise hooks go
in the shareable `.claude/settings.json`, without the `prompt` hook: an older
Oldhand on a teammate's machine would reject that event with status 2, and
Claude Code blocks the message when that happens. Setup keeps hooks in only one
of the two files. For other harnesses with a separate archive, set
`OLDHAND_ROOT` where the agent runs.

All targets must remain inside the project; symlink escapes,
non-regular files, conflicting dedicated files, and malformed ownership
markers are refused. These are instruction hints, not an enforcement boundary.

## Active operation hooks and AutoDream consolidation

`oldhand hook <session-start|prompt|post-tool|stop>` provides lightweight, zero-LLM lifecycle
hooks for active harness operation:

- `session-start` logs a local event in `.oldhand/sessions.jsonl`, gathers git-diff
  context matches plus fallback critical/high-risk invariants inside `--budget`, adds
  pending/due AutoDream notices, and emits harness-native JSON (`claude`,
  `antigravity`) or plain/JSON output (`generic`).
- `session-start` also says how to save the first note when the archive has none,
  and gives the full command to use when plain `oldhand` would reach a different
  archive. AutoDream notices wait until there are two notes.
- `prompt` searches with the message a person just sent and returns at most three
  notes as context. A note needs two of the message's subject words in its title,
  summary or topics, and must cover half of the message's weight, where words that
  are rare in the archive weigh more. Slash commands, notifications, skill records
  and unfilled records are skipped. It writes to no log and always exits 0.
- `post-tool` quietly logs repo-relative file touches and tool friction errors from
  stdin payloads without writing to `.oldhand/retrieval.jsonl` or `metrics/daily.jsonl`.
- `stop` records turn completion and checks the AutoDream trigger gate, honoring
  Claude Code's `stop_hook_active` loop guard.

`oldhand dream` runs a deterministic, lock-guarded consolidation sweep under
`.oldhand/dream/`:

- Enforces cooldown, session/friction/search signal, and backlog cap (`--max-proposals`)
  when invoked with `--if-due` (bypassed only with `--force`).
- Detects expired active records, stale `temporary` records, singleton topic-sprawl
  merge candidates, drifted/missing code anchors, conflict/polarity hints,
  near-duplicate `compact` pairs, thin summaries, unindexed missed-search eval drafts,
  and repeated active-session friction or unanchored file hotspots.
- Stages reviewable proposals under `.oldhand/dream/proposals/` and writes
  `latest-dossier.json` and `latest-dossier.md`; deterministic safe housekeeping
  (`retire_expired`, `topic_merge`) can be applied automatically with `--auto-apply`
  or explicitly via `oldhand dream-apply <id>`. Use `dream-reject <id>` to decline.
- Explicit application also supports stale temporary retirement and adding a draft
  eval case. For semantic proposals, first review and perform any appropriate edits,
  then record completion with `dream-apply <id> --mark-done`.
- An unexpired active procedure older than `--stale-days` (default 30, based on
  update time with creation fallback) can yield a review-only `stale_procedure`.
  The stop hook can signal readiness. Run `dream --if-due` separately to respect
  the gate. Plain `dream` does not require readiness.
- `oldhand dream-status` prints gate readiness, proposal counts, and pending actions.

## Discovery experience

`oldhand run-start` creates a canonical discovery trace under `experience/runs/`.
Traces are deliberately separate from distilled `memory/` records and from the
disposable `.oldhand/` index. A run records its task, fixed evaluator, exploration
policy, score direction, worker budget, and optional workspace reference.

`oldhand attempt-add` appends an immutable proposal node. Root may open several
branches; a non-root attempt has at most one recorded continuation so offline
replay can reveal the historical trajectory without ambiguous future choices.

`oldhand attempt-evaluate` attaches the fixed evaluator's grounded result exactly
once. Correctness is explicit and separate from score; cost, elapsed time, and
diagnostic artifacts remain available to replay and later audit.

`oldhand run-finish` closes only a nonempty run whose attempts all have grounded
evaluations. `run-validate` checks one trace or the entire experience archive,
including parent order, unique ids, continuation shape, score integrity, and
completion state.

`oldhand runs` is the deterministic discovery catalog, including attempt,
correctness, best-score, cost, and duration aggregates. `run-show` renders the
parent/continuation tree or returns the complete trace and a nested tree as
JSON.

`oldhand replay` evaluates a deterministic exploration policy against a completed
tree without executing the agent or evaluator. Only the revealed prefix is
visible at each decision. Breadth, depth, and score-greedy baselines make the
trade-off inspectable before user-authored policies are considered.
Its objective is `quality - beta_cost*recorded_cost +
beta_parallel*attempts/rounds`; minimize-goal scores are negated for objective
comparison while the original best score remains in output. Batches never
exceed the selected worker count.

`oldhand policy-compare` evaluates the incumbent and every candidate on the same
completed histories. The newest `--holdout N` traces are reported separately;
Oldhand never rewrites or promotes policy code automatically. Histories from
different evaluators must be selected explicitly rather than averaged.

`oldhand explore-context` prevents one historical direction from collapsing every
parallel branch. Query-relevant critical constraints and critical invariants
are shared with all workers. Directional decisions and lessons go only to the
selected history-guided branches; the remaining branches receive no
directional records and can explore independently.

`oldhand run-distill` closes the experience-to-memory loop. It accepts only an
evaluated node from a completed run, reuses normal record creation and its
dry-run/collision protections, cites the canonical trace, and derives evidence
as `verified` for evaluator-correct outcomes or `observed` otherwise. The user
still chooses the durable title, type, importance, topics, and whether to
publish.

## Initialize

`oldhand init PATH` creates a new archive with `memory/README.md` and an empty
derived index. It refuses to run when `PATH/memory` already exists, so it never
adopts or overwrites notes implicitly. Pass `--json` for a creation receipt
containing the resolved root, memory directory, and initial record count.

## Root resolution

`oldhand validate --json` returns record, error, and warning counts plus the full
diagnostic arrays. It preserves the human command's exit semantics: zero only
when the archive is valid.

The root is resolved in this order:

1. `--root PATH`;
2. the `OLDHAND_ROOT` environment variable (set by `tools/install.py`, see
   `INSTALL.md`);
3. the **topmost** ancestor of the current directory containing `AGENTS.md` or
   `memory/`, stopping at the user's home directory.

Taking the topmost marker rather than the nearest one means running the CLI from
inside a repository still searches the whole workspace. Use `--root` to narrow
the scope deliberately. `stats` prints the resolved root so the scope of a query
is never ambiguous.

`schema.sql` is resolved relative to the script, not relative to the root, so the
CLI works from any directory without each repository carrying its own copy.

## Collections

A workspace may hold several memory archives. Every directory that owns a
`memory/` subdirectory is indexed as its own collection: the root, plus each
repository beneath it (searched to a depth of 4, skipping VCS, dependency and
build directories, and skipping the CLI's own directory).

One database at `<root>/.oldhand/oldhand.db` holds all collections. Record `id`
values must be unique across the whole workspace, not just within one
repository. Each collection gets its own generated `memory/MEMORY_INDEX.md`.

Restrict a query to one archive with `--collection <name>`, where the name is
the path shown by `stats` (`.` relative, for example `services/catalog`).

### Excluding paths with `.oldhandignore`

An optional `.oldhandignore` file at the archive root lists paths Oldhand
treats as absent. They are not discovered as collections, validated, indexed or
searched, so an invalid record there no longer blocks write commands such as
`status` or `topic`.

```text
# a project whose notes must never be indexed (leading / = only at the root)
/private-project/
# backups of memory/ kept inside the workspace
backups/*
# a scratch folder inside the root archive
memory/scratch
# any folder named drafts, at any depth
drafts
```

- One pattern per line, using `fnmatch` syntax (`*`, `?`, `[...]`). Blank
  lines and lines starting with `#` are skipped.
- As in gitignore, a pattern that starts with `/` (or `./`), or has a `/` in
  the middle, is anchored to the root. It is matched against the root-relative
  path and each of its ancestors, so `/private-project` covers everything
  beneath it but not `memory/private-project`.
- Any other pattern, such as `drafts` or `drafts/`, matches a single path
  component at any depth.
- A trailing `/` makes no difference. Negation (`!pattern`) is not supported,
  and such lines are skipped.
- Editing the file makes the index stale, so the next read rebuilds it.
  Without the file, nothing changes.

## Search behavior

Default search:

- uses SQLite FTS5 (`porter unicode61 remove_diacritics 2`) rather than asking the LLM to scan files;
- filters English query stopwords (falling back cleanly when a query contains only stopwords);
- expands camelCase, snake_case, dotted, and `SCREAMING_SNAKE_CASE` identifiers symmetrically across both indexing and `fts_query()`, while boosting contiguous double-quoted phrases (`"exact phrase"`) and exact identifier hits inside the bounded text-score range;
- scores section rows without duplicating parent title terms so short tangent sections do not hijack dedicated records while deep sections remain reachable;
- weights multi-term matches by atomic query-term coordination so matching more distinct query terms outranks single-term repetition;
- excludes `superseded`, `deprecated`, and expired (`expires_at` in the past) records unless `--history` or `--status` is specified;
- surfaces active `contradicts` warnings and `caused_by`/`depends_on` context inline, with optional `--expand` for 1-hop active causal/dependency neighbor expansion;
- lists up to five [linked notes](#linked-notes) after the results;
- returns ranked summaries rather than full bodies;
- blends saturated and min-max normalized BM25 relevance, then combines it with topic, importance, risk, durability, status, and optional scope;
- gives recency no authority in v1.

Use `--strict-phrase` to require exact phrases. Every double-quoted phrase must
appear within a single title, summary, or heading-bounded section; matching
ignores case and collapses whitespace. If nothing is quoted, the whole query is
treated as one phrase. Without the flag, quoted phrases only boost ranking.

### Retrieval profiles

`--profile legacy` uses the `0.6.0b1` tokenizer, index layout, and ranking.
`--profile default` uses the current ones. `OLDHAND_RETRIEVAL_PROFILE` sets the
same choice for every command, and an explicit `--profile` overrides it.

The index stores its profile, and searches keep using it. Switching rebuilds the
index. A plain `oldhand rebuild`, and commands that run a full rebuild, return
to `default`, so set `OLDHAND_RETRIEVAL_PROFILE=legacy` to stay on `legacy`.
Canonical Markdown is never changed.

### Filters and output

Use `--type <type>` to restrict results to one record type, such as
`constraint`, `decision`, or `lesson`. The filter applies before ranking, so
scores are normalised only across records that can actually be returned.

Use `--topic <topic>` for an exact, case-insensitive topic match. Unlike adding
the topic words to the query, this is a true filter: records without that topic
never enter the ranking pool. Type, topic, collection, and history filters can
be combined.

Use `--status <status>` to select one lifecycle state exactly. An explicit
status overrides the default active-only behavior and `--history`, so
`--status superseded` returns only superseded records.

Use `--importance <level>` to restrict the candidate pool to one exact
importance level. It composes with every other search filter.

Pass `--json` when another tool or agent will consume the results. Oldhand emits
one JSON document with the query, active filters, result count, and result
objects. Each result includes its score, metadata, topics, collection, path,
token estimate, and complete summary. A miss is also a successful JSON
document and includes the number of records searched plus suggested topics.
Diagnostics still go to stderr, so stdout remains directly parseable.

Pass `--budget N` to cap rendered `search` or `show` output to an approximate
output token ceiling (`token_estimate`). When truncated, Oldhand keeps valid JSON
and record identity intact and surfaces an explicit notice (`budget_exceeded`
when even minimal output exceeds `--budget`). Retrieval events written to
`.oldhand/retrieval.jsonl` use schema 2 with `event_id`, `output_tokens`,
`budget`, `truncated`, `partial`, and bounded 15-minute `from_event_id`
search-to-show attribution.

`show <id>` prints the canonical Markdown record. Pass `--section HEADING`
(or an ancestry path such as `"Knowledge > Retries"`) to read only a matching
`##`/`###`/`####` excerpt while clearly marking partial scope and omitting
other sections. Pass `--budget N` to cap the rendered text or JSON excerpt. With
`--json`, `show` emits one structured object containing every indexed
frontmatter field, topics, anchors, outgoing relations, collection, path, token
estimate, summary, body (or `matches` and `available_sections` when `--section`
is given), and `event_id` (plus `from_event_id` if opened within 15 minutes of a
search that surfaced it). Both text and JSON modes record the same `"show"`
retrieval event.

`oldhand context` proactively retrieves active records relevant to edited or
specified files (`--files PATH...` and/or `--git-diff`), combining structured
`anchors:` matches, path/filename mentions, and path-token FTS5 hits, with
optional `--expand`, `--collection`, `--limit`, and `--json`. It does not
write to `.oldhand/retrieval.jsonl`.

`oldhand anchor ID --add PATH` and `--remove PATH` curate relative POSIX code
anchors on a record in one validated atomic write (`new --anchors` sets them
at creation). `doctor` and `conflicts` flag missing anchors and files with git
commits newer than the record's `updated_at`.

`backlinks <id>` inspects the record graph from both directions. It reports
each incoming and outgoing relation with the other record's title and status;
`--json` emits stable `incoming` and `outgoing` arrays for automation. A record
that names another without a relation between them appears with type `mentions`.

## Linked notes

A record links to another in two ways:

- **a relation**, added with `oldhand relate` or `oldhand supersede`;
- **a mention**, when its text names the other record. An id counts when it
  contains an underscore or two hyphens, or is written as `` `code` ``. A file
  counts when written with its folder (`memory/fixes/x.md`) or as a Markdown link.

`oldhand search` lists up to five active records that are one link from the
results and not among them. Each says how it is tied to a result: `named in
result 2` means that result names it, and `names result 2` means it names that
result. With `--json` they are in `linked_notes`, each with `id`, `title`,
`relation`, `direction` (seen from the result) and `result_id`. Linked notes
never change which records match or their order, and under `--budget` they
appear only when every result fits and there is room left. `--collection`
applies to them; other filters do not. `oldhand hook prompt` adds up to two, never skills.

Mentions are read from the text and never stored as relations, so `conflicts`
still reports a pair where one record only names the other. `oldhand rename`
updates relations but not ids written in text.

`oldhand links` reports how many records are linked and suggests pairs with
similar titles, summaries and topics that nobody has linked. `oldhand links ID`
does this for one record. It prints an `oldhand relate` command for each pair and
writes nothing: similar wording is a hint, so read both records first. Pairs that
may repeat or contradict each other are left to `oldhand conflicts`, because a
relation would remove them from its report. Skills and retired records are
skipped. `oldhand rebuild` prints up to three suggestions for records written in
the last 30 minutes, unless more than five files changed.

## List and browse

`oldhand list` browses records deterministically by title, then id, without
inventing a full-text query. It excludes superseded and deprecated records by
default; pass `--history` to include them. Exact type, topic, and collection
filters can be combined, and `--limit` bounds the output (50 by default).
An explicit `--status` selects that state exactly and overrides the active-only
default, including for retired states.
Use `--importance` to inventory one importance tier without a text query.

Human output is a compact catalog with metadata, topics, and summaries.
`--json` returns the matching count separately from the number returned, so a
caller can detect truncation. Listing is not written to the retrieval log:
that log measures intentional searches and record opens, not archive
administration.

`oldhand topics` discovers the vocabulary needed by exact topic filters. It lists
topics attached to active records, ordered by record count and then name.
Repeated topic names remain separate across collections. Use `--collection`
to narrow the catalog, `--limit` to bound it, and `--json` for a document that
separates the total matching count from the number returned.

`oldhand topic ID --add TOPIC` and `--remove TOPIC` safely curate a canonical
record's vocabulary. Matching is case-insensitive and space/hyphen aware;
Oldhand refuses to remove the final topic.

`oldhand classify ID` updates one or more ranking and governance fields in a
single validated write. Enum choices are enforced by the CLI parser.

`oldhand compact --into TARGET SOURCE...` is deliberately conservative: prepare
the target's canonical prose first, then Oldhand atomically marks every source
`superseded` and adds the reverse `supersedes` edges to the target. It never
merges or deletes prose. Use `--dry-run --json` to inspect the complete plan.

`oldhand collections` lists every indexed collection with its kind, active and
total record counts, and topic count. The command is the discovery companion
to `--collection`: its names are the exact values accepted by search, list,
topics, and new. Pass `--json` for one structured document.

Ranking runs in **two passes**:

1. a bounded relevance pool (the best 500 matches by BM25);
2. an **unbounded** safety pass over records that are `critical` importance, or
   `critical` risk with `invariant` durability.

The safety pass exists because a bounded pool alone silently breaks the
"critical knowledge always surfaces" guarantee as the archive grows: a critical
record that matches the query but ranks below the pool cut would never be
considered at all.

BM25 relevance is transformed via a query-independent saturation curve (`60 * strength / (strength + 4.0)`) onto a 0 to 60 range. Metadata contributes at most 44 on top, and that ceiling is deliberate:
**metadata breaks ties between comparable matches, it never decides the
ranking.** Criticality is a scoring weight and a display marker (`!`), not a
sort key.

The ceiling exists because the alternative was measured. An earlier build let
importance, risk and durability sum to 60, the entire text range, so a single
`critical` label was worth as much as a perfect textual match. On a
117-record archive, recall@5 fell from 92% to 33% once a quarter of records
carried that label, and nothing in the design resists label inflation: every
agent believes its own finding is critical.

Rebalancing fixed the collapse. Measured on the build that capped metadata at
52, the same corpus and queries held 83% to 67% across that range instead of
falling to 17%. The cap is 44 today, lowered when sweeping the importance
contribution from 12 to 4 raised findability from 92% to 95% and changed eval
recall and MRR by nothing at all. That sweep was measured; the full inflation
curve has not been re-run since, so read 83% to 67% as the figure for the 52
build rather than for this one.

`oldhand selftest` asserts these invariants. Run it after changing any scoring
constant; a single hand-checked query will not catch this class of regression,
because the failure is distributional rather than per-query.

Evidence contributes to the score. `verified` versus `inferred` is the only
metadata distinction that is checkable at write time rather than predicted,
which makes it the one worth trusting.

## Identifier expansion

`oldhand rename OLD NEW` changes a canonical record id and every incoming
relation reference in one validated transaction. It rejects collisions and
invalid portable ids; filenames are intentionally left stable.

Code identifiers are indexed by their component words as well as whole.
FTS5's tokenizer splits on punctuation and nothing else, so `totalCost` is the
single token `totalcost`, and the words "total" and "cost" do not match it.
Verified directly against the tokenizer:

```
"totalcost"  -> MATCH
"total"      -> no match
"cost"       -> no match
```

In an archive written alongside code that is not an edge case, it is most of
the vocabulary: `purchaseInfo`, `chainId`, `rulesVersion`, `resolvedPublisher`,
`ContractStatus`. Someone asking "the stored total cost looks wrong" could not
reach the record that says `EntitlementRecords.purchaseInfo.totalCost`, and
the empty result gave no hint why. It reads as the knowledge not existing.

Expansion is added to the column the identifier came from, so a name in a
title keeps title weight. Only identifier-shaped strings are touched: an
internal case change, an underscore, or a dot. Plain prose is never split,
because splitting it would invent terms the author did not write.

Measured on a 293-record archive: the `sam` collection went from 71% to 86%
recall@1 and `productdiscovery` from 88% to 100%, at the cost of three
prose-heavy queries slipping one rank each.

## Section indexing

`rebuild` indexes each record twice over: once whole, and once per `##`/`###`
section that names a finding and is long enough to be one. Every extra row
carries its parent's id, and search deduplicates by record, so the archive
gains reach without gaining results.

This exists because granularity, not size, was the real problem. Measured on a
293-record archive, querying the internal headings of large records returned
the right record only **36%** of the time: a record is one indexable unit
however many things it says, so its fourth finding competes using the whole
document's vocabulary and loses. With sections indexed that rose to **82%**,
and eval recall@3 went from 77% to 95%.

The alternative was splitting those records, and it is worse. Splitting is
irreversible, and the grouping is information: a record that gathers five
findings under one investigation is asserting they belong together. Retrieval
granularity should not dictate how knowledge is filed.

Section matches are discounted by a few points against whole-record matches.
Without it, long records won on breadth rather than relevance: the repository
collections carry 19.6 index rows per record against the workspace
collection's 2.5, one record has 48, and a record with 48 chances to match
outranks a record with one even when the latter is the definitive answer. A
main-row match means the record IS about the query; a section match means one
part of it mentions the query. Both should surface the record, only the first
should win a close contest.

The value is swept against eval, findability and reachability together, since
a penalty big enough to flatter eval undoes the reason sections exist.

Section rows carry the parent record's title alongside the section heading.
Without it, sections competed with their own parent and findability by record
title fell from 95% to 91%; with it, it rose to 98% and large records stopped
being penalised at all.

Nothing on disk changes. This is derived state, rebuilt from the same
Markdown, and deleting the database still loses nothing.

## Rebuild

`rebuild` recreates `.oldhand/oldhand.db`, populates FTS5, and regenerates each
collection's `memory/MEMORY_INDEX.md`.

It is **fail-open**: invalid records are skipped and listed on stderr, and the
rest of the archive is still indexed and searchable. One malformed record must
never take the whole archive offline. Pass `--strict` to exit non-zero when
anything was skipped, for CI.

Because fail-open must not mean fail-silent, `search`, `show`, and `stats` print
a note on stderr when the index was built with records excluded.

A **stale** index is reindexed automatically rather than warned about. A stale
index answers "No matching memory", which reads exactly like "this knowledge
does not exist", and that is the one wrong answer a memory system must never
give.

## Retrieval log

Every `search` and `show` appends one line to `.oldhand/retrieval.jsonl`:
timestamp, action, query, and the ids returned.

This is the only way to answer the questions that decide whether an archive is
working: which records are ever returned, which returned records are ever
opened, and how often a search finds nothing. The characteristic failure of a
memory archive is accumulating records nothing ever retrieves, which cost
tokens and add ranking noise forever, and that failure is invisible without
this log. It is derived state, local, and ignored by Git with the rest of
`.oldhand/`.

Diagnostic searches are not logged. `doctor` issues one search per record and
`eval` one per query; recording those would bury genuine traffic under tooling
and make `usage` measure itself. Only a search someone asked for is recorded.

A search with no hits reports how many records were searched and the busiest
topics in the archive, so an empty result can be told apart from a wording
miss. "No matching memory" on its own reads as "this knowledge does not
exist", which is the one wrong answer a memory system must never give.

## Metrics

Available-log provenance includes existence, accepted/malformed/blank row counts
and chronological first/last accepted calendar dates (null if none). Dates are
recorded date prefixes, not timezone-normalized instants or lifetime coverage.
Malformed dates/shapes are excluded visibly; date-only legacy events remain valid.
These additive schema-2 fields preserve old history and the content-free export
audit.

Archive commands upsert one snapshot per day in `metrics/daily.jsonl` after they
finish. Snapshot recording failures do not fail the command.

```bash
oldhand metrics                      # today
oldhand metrics --full               # plus findability and eval
oldhand metrics --export mine.json   # a bundle safe to share
oldhand metrics --since 2026-11-01 --until 2026-11-14
```

The export carries counts, rates, percentiles and scores, and never titles,
ids, paths, summaries, query text, topic names or collection names. Topic and
collection names are excluded specifically because they describe products and
team structure more precisely than almost anything else in an archive.

Both date options are required when specifying a range. Bounds are inclusive
and use recorded calendar dates. Missing snapshot days are unknown coverage.
Without date options, retrieval totals use the available log and snapshot
coverage spans the saved history. An export adds `snapshot_coverage` and, if
requested, `observation_window`. A range also filters `history`. The `latest`
snapshot still describes the current archive and available log. Older schema-1
history remains readable, and new snapshots and bundles use schema 2. See
[`METRICS.md`](METRICS.md) for field details.

This is enforced rather than promised: before writing, every string value in
the bundle must be a version, an ISO date or timestamp, the platform name, a schema
enum or the fixed disclosure note. Anything else and the export refuses to
write and names the field. On a 293-record archive the bundle held eleven
string values in total; everything else was numbers.

Diagnostic searches are excluded from the retrieval log that feeds these
numbers, so metrics never measure their own tooling. See `METRICS.md`.

## Doctor

`oldhand doctor` runs health checks that need no hand-written ground truth. The
eval set only measures questions someone thought to write down; doctor asks
what the archive can answer about itself.

The core check is **findability**: every record is queried by its own title,
and should come back first. One that loses to another record on its own title
will not be reached by a real question phrased in other words, and the winner
is named so the fix is a specific edit rather than a global knob.

It also flags summaries too thin to rank on, summaries that only restate the
title, and records large enough to behave like several.

Findability is the better tuning signal of the two, because it covers every
record and cannot be gamed by writing friendly queries. Check both before
changing a weight: a value that improves one and wrecks the other is fitted to
the measure, not to retrieval.

## Conflicts

`oldhand conflicts` finds records that disagree with each other or with
themselves. Run it after migrating an existing archive and before trusting the
result; see `RECONCILING_AN_EXISTING_ARCHIVE.md`.

Three classes, in descending order of how badly they mislead:

1. **The summary does not carry the correction.** The body corrects a claim
   the summary still states. Search shows summaries, so the stale claim is
   what gets returned and the correction is invisible to anything that does
   not open the record.
2. **Declared stale, still marked current.** The text says superseded or
   outdated; the status does not agree, so it still ranks as live knowledge.
3. **Near-duplicate subjects.** Vocabulary overlap on title and summary.
   Cross-collection pairs are marked, being the usual result of merging
   archives that were maintained separately.

Near-duplicate scoring uses Jaccard (shared tokens over total tokens), not
containment. Containment divides by the smaller record, so an eight-token
summary scored 75% against anything sharing six words, and one such record
produced four of eighteen reported pairs on its brevity alone.

Record resolutions in `reconcile.jsonl` at the archive root so a re-migration
does not discard them; see `RECONCILING_AN_EXISTING_ARCHIVE.md`.

A pair joined by any relation is not reported again. Someone read both records
and decided, and re-raising a settled question on every run is how a report
teaches people to stop reading it. Suppressed pairs are counted on their own
line rather than hidden, so "no conflicts" stays distinguishable from "all
conflicts already handled".

**Nothing is applied automatically.** An earlier version auto-retired class 2
and was wrong on two of four real candidates, because a record can announce
that it is stale and still be the live answer. Detection is automated;
resolution is not, and that asymmetry is deliberate: a wrong detection costs a
minute of reading, a wrong resolution costs knowledge, silently.

## Obsidian

`oldhand obsidian` enables graph navigation on the archive's **original
Markdown records**. Open the same archive root as a vault in Obsidian, then
open Graph view or a record's local graph. No plugin, copied vault, or
conversion is required. Frontmatter remains Oldhand's canonical metadata;
Obsidian's properties UI does not support its nested `relations` mapping.

Each valid record receives an owned section delimited by
`<!-- oldhand:graph:start -->` and `<!-- oldhand:graph:end -->`. Relative,
URL-encoded Markdown links connect it to topic hubs and outgoing relationship
targets, including records with identical filenames in other collections.
Relation types remain visible beside the links; Obsidian's native graph draws
unlabelled edges. Retired records remain visible as history.

The command also generates owned `HOME.md` and `_topics/*.md` navigation notes
and stores enablement in `_topics/.oldhand.json`. This marker survives deletion
of the derived `.oldhand/` SQLite directory. Enabled archives refresh before
each index rebuild; CLI authoring commands keep the graph current. Manual
edits to topics, relationships, or file locations need `oldhand rebuild` or
another command that refreshes the index. No background watcher is installed.

Only the owned section of a record is refreshed; its other bytes and metadata
timestamps are preserved. Parsed retrieval content excludes generated sections
so links do not distort ranking. Generated navigation notes are outside
`memory/` and never indexed as records. User notes and Obsidian settings are
preserved, and conflicting output files or symlink paths are refused before
writing. An invalid archive blocks explicit synchronization; automatic refresh
failures warn without disabling the existing fail-open rebuild behavior.

See [OBSIDIAN.md](OBSIDIAN.md) for the full workflow and legacy navigation-note
handling. Native record links are included in `0.6.0b2` and later; PyPI
`0.6.0b1` has the older topic-hub generator.

## Eval

`oldhand eval` measures retrieval against `eval/queries.jsonl`, one JSON object
per line: `{"q": "...", "expect": ["<id>", ...]}` (or `"expect": []` for
negative/abstention queries where returning zero records is the expected answer).

```bash
oldhand eval --save baseline       # record where things stand
oldhand eval --against baseline    # after a change: what moved, and which way
```

It reports recall@1/3/5 and MRR, marks queries that ranked worse than the
saved run with `!`, and exits non-zero when anything regressed, so it works as
a CI gate.

Saved runs include `eval_set_sha256`, a SHA-256 fingerprint of the questions
and their expected record IDs. JSON formatting, line endings, comments and
row order do not affect it. A single expected ID has the same fingerprint
whether written as a string or a one-element list. Expected-ID order within
each row and duplicate rows are preserved.

A changed fingerprint exits with status 1 before reporting deltas or saving
over the baseline. Use a new baseline when the questions or expected answers
change. Older saved runs remain comparable with a warning that their
evaluation-set provenance is unknown.

Saved runs also record `corpus_sha256` (logical content, metadata, relations,
topics, and anchors, excluding volatile timestamps), `corpus_records`,
`corpus_active_records`, `ranker_id`, `ranker_sha256`, and `ranker_config`.
`oldhand eval --against NAME` classifies each comparison on stdout as
`fixed-input`, `archive-changed`, `ranker-changed`, `archive-and-ranker-changed`,
or `legacy baseline` along with improvement/regression counts.

With more than one collection it also reports a per-collection breakdown.
Read that rather than the total: an archive can average 70% while one
collection sits at 50% and another at 88%, and the average sends you to tune
the ranker when the real problem is the summaries in one repository.

This is a regression harness, not an unbiased benchmark. Whoever writes the
queries knows the archive, so the absolute numbers flatter it. What it
measures honestly is change. Add a row every time a search in real work should
have found something and did not; those rows are worth more than any seeded
set, because nobody wrote the record with them in mind.

The first thing an eval set usually reveals is that some apparent retrieval
failures are badly worded queries. Check which before changing any weight.

## Usage

`oldhand usage` reads `.oldhand/retrieval.jsonl` and answers the question that
decides whether the archive is working: how much of it anything has ever
retrieved.

It reports searches run, shows, rendered output tokens (explicitly separating
legacy events without `output_tokens`), budgeted/truncated counts, the share of
searches that found nothing, records never returned, and records returned but
never opened, plus recent `event_id`s for `oldhand feedback`. A record nothing
retrieves costs tokens to write, adds noise to every ranking afterwards, and has
never been useful, and that is invisible from the record itself. It also counts
the linked notes listed after searches, and how many were opened within 15
minutes although no recent search had returned them: the test of whether links help.

The never-retrieved list is withheld until 50 searches have been logged.
Before that, "nothing has returned this" mostly means "nobody has asked yet",
and acting on it would retire useful records on no evidence.

## Feedback

`oldhand feedback EVENT_ID --label LABEL` attaches an optional controlled
usefulness judgment (`useful`, `irrelevant`, `stale`, `missed`, `absent`),
sufficiency (`summary_sufficient`, `full_read_needed`, `unknown`),
`--changed-task` (`yes`, `no`, `unknown`), and `--judge` (`human`, `agent`,
`unknown`) to a logged retrieval event (or `latest`). Feedback rows are stored
durably at `feedback/events.jsonl` outside `.oldhand/`, with latest-wins
correction semantics per `(event_id, judge)`. `oldhand feedback-summary`
reports aggregate counts and rates; `oldhand feedback-propose` generates
read-only draft cases for `eval/queries.jsonl` (or `--split holdout`) from
`missed` feedback judgments without mutating any eval file; `oldhand metrics`
exports content-free feedback aggregates without any event IDs, query strings,
or free text.

`stats` warns when more than 10% of the archive is marked `critical`. That is
the measured point where the label stops discriminating; see the budget rule
in `agent/MEMORY_POLICY.md`.

## Validate

`validate` is the strict gate and exits 1 on any error. It checks:

- required metadata, enum values, unique IDs across all collections;
- required `## Summary` and `## Knowledge` sections;
- relation types, relation targets, and self-referencing relations;
- **supersession consistency**: a record declaring `supersedes: X` is an error
  unless `X` has status `superseded` or `deprecated`.

Without that last check, supersession is a two-step manual edit that nothing
verifies, and a replaced record keeps outranking the record that replaced it.

It also emits non-blocking warnings, for example a record marked `superseded`
that no other record claims to supersede.

## New

`oldhand new` writes a well-formed skeleton and generates the bookkeeping the
model should not be hand-writing: the `id`, both timestamps, the file location
derived from the entry type, and the required section headings.

```bash
oldhand new \
  --type constraint --importance critical \
  --risk critical --durability invariant --scope repository --evidence verified \
  --topics "kafka,partitioning" \
  --title "Producer must set a partition key" \
  --collection services/inventory
```

The command refuses to overwrite an existing file and prints the path and id.
Fill in `## Knowledge`, `## Verification` and `## References`, then run
`rebuild`. Hand-written frontmatter was the main source of records that failed
validation, which is why this is the intended write path.

Pass `--json` to receive a single object containing `created`, `dry_run`, id,
path, and collection instead of the human follow-up instructions. Pass
`--dry-run` to print the exact proposed Markdown without creating directories
or files. Combining both returns the Markdown in the JSON object's `content`
field with `created: false`.

Use `--id ID` when an automation or migration needs a deterministic identity.
Portable ids are 1-128 characters, start with a letter or number, and contain
only letters, numbers, dots, underscores, and hyphens. Collisions are refused;
without `--id`, Oldhand keeps generating a unique id from the title.

## Relationship maintenance

`oldhand relate SOURCE TYPE TARGET` adds one typed relationship to the canonical
source record. Both ids must exist, self-relations are rejected, duplicates
are idempotent, and `supersedes` is reserved for the atomic lifecycle command
unless the target is already retired. Oldhand refuses to mutate an archive that
does not currently validate, updates `updated_at`, validates the proposed
state, publishes with rollback protection, and rebuilds the derived index.

`oldhand unrelate SOURCE TYPE TARGET` removes one existing relationship and
prunes the relation type when its final target is removed. Missing ids and
missing relationships are errors; successful changes use the same validation,
rollback, timestamp, and rebuild path as `relate`.

`oldhand supersede OLD --by NEW` performs the two sides of supersession together:
it changes `OLD` to `status: superseded` and adds `NEW supersedes OLD`. Both
ids and the replacement's active status are checked before anything is
written. Both files receive the same timestamp, validation sees the complete
transition, and any publication failure restores both originals.

`oldhand status ID STATUS` changes ordinary lifecycle states with the same safe
mutation path. It accepts `current`, `resolved`, `deprecated`, and `historical`.
`superseded` is intentionally excluded: that state is only valid together
with a replacement's `supersedes` relationship, so use the atomic command.
An idempotent status request succeeds without rewriting the file.

## Offline writing guide

In the unreleased source version, `oldhand guide` lists topics and `oldhand guide TOPIC`
prints packaged guidance. It requires no source checkout, network, workspace or
index and writes no archive metrics. Unknown topics exit 2 with valid choices.
`oldhand guide lifecycle` includes a disposable create/find/retire walkthrough.
Installed guides and compact setup guidance are available in source; independent
fresh-user and native-platform observation remain separate acceptance evidence.
