<div align="center">

# Oldhand

### Your code remembers what survived. Oldhand remembers why.

**Git-tracked institutional memory for coding agents.**

Reviewed constraints, decisions, failed approaches and operational hazards,
stored as readable Markdown and retrieved locally.

[![CI](https://github.com/IotA-asce/oldhand/actions/workflows/ci.yml/badge.svg)](https://github.com/IotA-asce/oldhand/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/oldhand?style=flat-square&labelColor=0d1117&color=bc8cff)](https://pypi.org/project/oldhand/)
[![license](https://img.shields.io/badge/license-MIT-3fb950?style=flat-square&labelColor=0d1117)](https://github.com/IotA-asce/oldhand/blob/main/LICENSE)
[![python](https://img.shields.io/badge/python-3.10%2B-58a6ff?style=flat-square&labelColor=0d1117)](https://github.com/IotA-asce/oldhand/blob/main/requirements.txt)
[![network](https://img.shields.io/badge/network-none-39c5cf?style=flat-square&labelColor=0d1117)](https://github.com/IotA-asce/oldhand#what-oldhand-promises)
[![source](https://img.shields.io/badge/source-Markdown-f0883e?style=flat-square&labelColor=0d1117)](https://github.com/IotA-asce/oldhand#two-kinds-of-memory)

*Keep the scar tissue. Preserve the reasoning. Replay the search.*

</div>

![Markdown knowledge and replayable experience flow through Oldhand into the next engineering task](https://raw.githubusercontent.com/IotA-asce/oldhand/main/docs/img/architecture.svg)

An engineering session leaves behind more than a diff. It leaves the constraint
that nearly broke production, the approach that failed for a non-obvious reason,
and the tiny piece of context that made the final solution possible. Most tools
preserve the result. Oldhand preserves the expensive part of getting there.

```bash
oldhand search "why did the consumer test pass without running"
oldhand show a-green-test-that-never-ran
```

Oldhand stores durable knowledge as ordinary Markdown, indexes it locally with
SQLite FTS5, and records structured discovery runs that can be replayed without
rerunning an agent or evaluator. Delete `.oldhand/`; the source survives.

> The point is not to remember everything. It is to stop paying twice for what
> mattered.

## What changed in 0.10.0b3

- **Linked notes.** Name another note's id in your text and the two are linked.
  Search lists linked notes below its results, and automatic search in Claude
  Code adds up to two. The ranking of matches is unchanged.
- **`oldhand links` suggests links** between similar notes. You decide which to
  accept.

From `0.10.0b2`:

- **One command to start.** `oldhand quickstart` creates the archive, connects
  Claude Code to your project, and checks that a real search works.
- **Automatic search in Claude Code.** Each message you send brings up the few
  notes that share its subject.
- **`setup` writes to your project,** no longer to the archive folder.

From `0.10.0b1`:

- **Search ranking is fixed.** Versions `0.7.0b1` through `0.9.0b1` could place
  an important but loosely related record above an exact match. Upgrading
  rebuilds the local index on the first search; your Markdown is untouched.
  Set `OLDHAND_RETRIEVAL_PROFILE=legacy` to keep the `0.6.0b1` ranking.
- **Require an exact phrase.** `oldhand search '"exact phrase"' --strict-phrase`
  returns only records that contain it.
- **Leave paths out of the archive.** List them in an optional
  [`.oldhandignore`](https://github.com/IotA-asce/oldhand/blob/main/docs/CLI_SPEC.md#excluding-paths-with-oldhandignore).
- **Keep a private conversation archive, if you want one.** `oldhand conv` is
  off until you enable it, and stores data outside your repositories. See
  [CONVERSATIONAL_MEMORY.md](https://github.com/IotA-asce/oldhand/blob/main/docs/CONVERSATIONAL_MEMORY.md).

![Synthetic CLI excerpts showing filtered search, a completed run and score-greedy replay](https://raw.githubusercontent.com/IotA-asce/oldhand/main/docs/img/cli-tour.svg)

## Why Oldhand exists

Agents work inside bounded sessions. When the window closes, the most valuable
context is often the least likely to appear in code: rationale, rejected paths,
operational hazards, and exceptions to the obvious rule.

| If you need to know… | Look in… |
|---|---|
| What changed? | Git, CI, tickets |
| How does it work now? | Current documentation |
| What am I doing right now? | Temporary task state |
| **What is dangerous or expensive to rediscover?** | **Oldhand** |

Routine work should leave no Oldhand record. If code, tests, Git, or current docs
already preserve a fact cheaply, they will usually keep it current better. Oldhand
is for the knowledge that would otherwise disappear between sessions.

## See it work

![A recorded terminal session: an agent asks why a config loader cannot be simplified, and the reviewed constraint comes back from the local archive](https://raw.githubusercontent.com/IotA-asce/oldhand/main/docs/img/oldhand-demo.gif)

Everything above is real output from `examples/run_demo.py`, which runs
offline against a synthetic project. The image is generated from that command,
so it cannot drift from what the tool actually does:

```bash
python3 -B examples/run_demo.py     # the scenario
python3 -B docs/make_demo_svg.py    # redraw the image from its output
```

## Install

```bash
pipx install oldhand==0.10.0b3     # or: pip install --upgrade --pre oldhand
cd my-project
oldhand quickstart
```

`quickstart` lists the files it will write and asks first. It creates the
archive in your project, connects Claude Code to it, then runs a real search
through the installed hook to show that it works. From the next session, Claude
Code searches your notes with every message you send and sees the few that fit.
Nothing is written to your shell profile or your global Claude settings.

To keep one archive for several projects, run
`oldhand quickstart --archive ~/knowledge` in each of them.

> This is a **beta** (`0.10.0b3`), so `pip` needs `--pre` unless you pin the
> version.

Python 3.10+ on Windows, macOS, and Linux. No account, server, API key, model,
or network connection for core use. See
[INSTALL.md](https://github.com/IotA-asce/oldhand/blob/main/INSTALL.md).

Then make the first memory:

```bash
oldhand new \
  --id config-replacement-semantics \
  --title "Config files replace instead of merge" \
  --type constraint \
  --importance high \
  --anchors "src/config_loader.py" \
  --topics "configuration,deployment"

oldhand search "why did one new setting remove the old ones"
```

Using Antigravity, Codex, Cursor or OpenCode? Run `oldhand init ~/knowledge`,
`export OLDHAND_ROOT=~/knowledge`, then `oldhand setup <harness>` in your
project. `setup` writes nothing without `--apply`. Automatic search is for
Claude Code only. See [INSTALL.md](https://github.com/IotA-asce/oldhand/blob/main/INSTALL.md) for a from-source install, shell
profile setup, and uninstalling.

## Why not just log everything?

Most agent-memory tools capture activity automatically and replay it back.
Oldhand does the opposite, for three reasons.

**It stores judgement, not transcripts.** A record exists because someone
decided a finding would be expensive to rediscover. Routine work leaves
nothing behind. An archive that captures everything ranks everything, and
ranking everything is how retrieval stops being useful.

**Markdown is canonical and the index is disposable.** Records are ordinary
files in your repository, reviewed in pull requests and diffed in Git. Delete
`.oldhand/` and nothing is lost; the next command rebuilds it. No database is
the source of truth, so there is nothing to migrate or export.

**Nothing leaves the machine.** No account, API key, embedding model, hosted
service, or background daemon. Retrieval is SQLite FTS5 over local files.

The distinction that matters in one line:

> Activity-capture tools remember what the agent did. Task trackers remember
> what work remains. Oldhand remembers what the engineering team learned and
> why it still constrains the code.

## The everyday loop

![Oldhand moves from discovery through retrieval, creation, curation, consolidation, and measurement](https://raw.githubusercontent.com/IotA-asce/oldhand/main/docs/img/curation.svg)

1. **Discover** the collections, topics, and lifecycle states already present.
2. **Retrieve** ranked summaries before doing non-trivial work.
3. **Create** only when a finding would be expensive to rediscover.
4. **Curate** identity, taxonomy, classification, and relationships.
5. **Consolidate** prepared knowledge without silently merging prose.
6. **Measure** findability and archive health, then repeat.

The source Markdown is always canonical. SQLite is only the lens that makes it
fast to search.

### Search before solving

```bash
oldhand search "gateway retries"
oldhand search '"exact error phrase" RETRY_LIMIT' --budget 400 --expand
oldhand search "gateway retries" --type decision --importance high --json
oldhand context --git-diff                     # or: --files src/gateway.py
oldhand show gateway-retry-policy --section "Knowledge > Timeout bounds" --budget 300
oldhand backlinks gateway-retry-policy
oldhand links                                  # suggest links between similar notes
```

Search returns ranked summaries first (with exact-phrase, identifier, and optional graph expansion) and accepts `--budget N` so an agent stays within an explicit output budget. `oldhand context` surfaces records anchored or relevant to touched files, `show --section` extracts individual subtrees without loading an entire long note, and `backlinks` exposes incoming and outgoing links. Type, topic, collection, status, and importance filters run before ranking.

Name another note's id in your text and the two are linked. Search lists linked notes below its results, so a note that uses different words can still be found. See [linked notes](https://github.com/IotA-asce/oldhand/blob/main/docs/CLI_SPEC.md#linked-notes).

### Write for the future question

```bash
oldhand new \
  --id producer-partition-key \
  --title "Producer must set a partition key" \
  --type constraint \
  --importance critical \
  --risk critical \
  --durability invariant \
  --evidence verified \
  --anchors "src/producer.py" \
  --expires-at "2027-06-01" \
  --topics "kafka,partitioning"

oldhand new --title "Preview me" --type lesson --importance normal --dry-run
```

The summary is the primary retrieval surface. Name the surprise, the consequence,
and the action. Do not write a diary entry. Optional `anchors:` bind a record to
specific files for proactive `context` lookup and git-drift detection; optional
`expires_at:` hides expired temporary notes from default search without deleting
history. The measured guidance lives in
[WRITING_RECORDS.md](https://github.com/IotA-asce/oldhand/blob/main/WRITING_RECORDS.md).

### Keep truth alive

```bash
oldhand topic producer-partition-key --add reliability
oldhand anchor producer-partition-key --add src/partitioner.py
oldhand classify producer-partition-key --importance high --evidence verified
oldhand rename producer-partition-key kafka-producer-partition-key
oldhand relate checkout-timeout caused_by gateway-retry-policy
oldhand supersede old-cache-model --by current-cache-model

oldhand compact --into current-auth-model \
  old-auth-model legacy-auth-notes --dry-run --json

oldhand feedback latest --label useful --judge human
oldhand feedback-propose --split regression
```

Compaction never invents a synthesis. Prepare the target record first; Oldhand then
retires the sources and adds reverse `supersedes` edges atomically. Old truth is
not deleted—it becomes history. You can also record retrieval usefulness with
`oldhand feedback` (`useful`, `irrelevant`, `stale`, `missed`, `absent`), turn
confirmed misses into read-only draft cases via `feedback-propose`, and track
corpus/ranker provenance and abstention checks (`"expect": []`) with
`oldhand eval --save` and `--against`.

### Explore memory in Obsidian

```bash
oldhand --root /path/to/archive obsidian
```

Open that folder as a vault in Obsidian, then open **Graph view**. The graph
connects your original, editable memory notes through topics and typed record
relationships. Open a note's **local graph** to explore its neighbours. No
Obsidian plugin is needed.

The command adds a marked navigation section to each record and generates
`HOME.md` and topic hubs. Once enabled, links refresh when Oldhand rebuilds its
index, including after authoring commands. Run `oldhand rebuild` after editing
topics or relationships in Obsidian. Authored content and metadata stay intact;
generated navigation is excluded from retrieval text.

Native record links are included in `0.6.0b2` and later. See the [Obsidian guide](https://github.com/IotA-asce/oldhand/blob/main/docs/OBSIDIAN.md) for setup,
ownership, and graph limitations.

## Active operation and AutoDream

Passive archives degrade when agents forget to search, topics proliferate, or
temporary notes stay `current` forever. Starting in `0.8.0b1`, Oldhand can run
as an active harness companion—keeping all hook and triage logic fast,
deterministic, and zero-LLM inside the `oldhand` binary itself.

![Record maintenance, optional session hooks and gated AutoDream review](https://raw.githubusercontent.com/IotA-asce/oldhand/main/docs/img/workflow.svg)

### Active hooks during sessions

`oldhand hook <session-start|post-tool|stop>` integrates directly with coding
agent lifecycle hooks without writing to retrieval metrics:

- **`session-start`** injects a token-bounded (`--budget N`) brief matching your
  dirty `git diff` anchors plus critical invariants and any pending AutoDream
  queue (`--harness claude|antigravity|generic`).
- **`post-tool`** quietly records repo-relative file touches and tool errors into
  gitignored `.oldhand/sessions.jsonl` while ignoring outside paths and `.oldhand/`.
- **`stop`** logs turn completion and checks the AutoDream trigger gate, honoring
  Claude Code's `stop_hook_active` guard to suppress repeat prompts. Stop does not run the sweep.

### Offline AutoDream consolidation

`oldhand dream` runs a lock-guarded consolidation sweep under `.oldhand/dream/`:

- Enforces cooldown, new-signal, and pending-backlog gates (`--if-due`, or
  `--force` to run immediately).
- Checks expired records, stale procedures, stale `temporary` notes, singleton
  topic-sprawl merge candidates, drifted code anchors, conflict/polarity hints,
  `compact` near-duplicates, thin summaries, unindexed missed-search evals, and
  repeated session friction or unanchored file hotspots.
- Writes `latest-dossier.json` / `latest-dossier.md` and stages reviewable
  proposals. Safe deterministic housekeeping (`retire_expired`, `topic_merge`)
  can apply automatically with `--auto-apply`; semantic rewrites stay gated for
  human or agent review via `/oldhand-dream`.

```bash
oldhand setup claude --active --apply     # wires rules, hooks, and /oldhand-dream
oldhand dream                             # run consolidation & stage proposals
oldhand dream-status                      # inspect gate & pending queue
oldhand dream-apply <proposal-id>         # apply deterministic fix (--mark-done for semantic)
oldhand dream-reject <proposal-id> --reason "keep separate"
```

## Proof, not vibes

Oldhand’s published evidence comes from one real archive. That makes the numbers
useful engineering evidence, not a universal benchmark. The disclosure-safe
metrics format exists so independent archives can test whether these findings
travel.

### Observed archive snapshot

These are operational measurements from `METRICS.md`, not controlled benchmark
results.

| Signal | Observed value | What it says |
|---|---:|---|
| Records | **293** across **4** collections | one workspace, several knowledge domains |
| Index rows | **3,751** · 12.8 per record | section indexing exposes secondary findings |
| Record tokens | p50 **2,070** · p90 **5,704** · max **13,439** | the archive contains substantial records |
| Summary length | p50 **335** characters · **0** thin summaries | the retrieval surface is maintained |
| Searches | **47** over **9** active days | real usage, not synthetic query volume |
| Search misses | **6%** | most queries returned at least one candidate |
| Full-record open rate | **22%** | summaries usually prevented unnecessary opens |
| Archive coverage | **31%** | most records had not yet appeared in retrieval logs |
| Critical records | **4 / 293** · 1% | critical remains a scarce signal |

Coverage and open rate describe behavior, not quality. A low open rate may mean
excellent summaries—or weak user engagement. Oldhand reports the signal and avoids
inventing the story.

### Controlled interventions

The experiments in `LESSONS.md` isolate specific retrieval and curation changes.

| Intervention | Measured effect |
|---|---:|
| Reject metadata blocks masquerading as summaries | **126** records repaired |
| Index meaningful sections, not only whole records | secondary reachability **36% → 82%** |
| Split code identifiers into searchable words | two collections reached **100% recall@1** |
| Rewrite one weak summary | **unfindable → rank 1** |
| Tune the ranker for three rounds | one collection’s recall@1 changed by **0** |
| First-pass conflict detection | **4** genuine defects among **29** flags |

![Retrieval before and after summary, identifier, and section-indexing improvements](https://raw.githubusercontent.com/IotA-asce/oldhand/main/docs/img/beforeafter.svg)

The lesson was not “tune harder.” It was that the shape of the knowledge—good
summaries, searchable identifiers, reachable sections—matters more than another
round of ranking arithmetic.

### Critical cannot mean everything

In a controlled inflation test, recall@5 fell from **92%** with no records marked
critical to **17%** when half the archive carried that label.

![Recall declines as the share of critical records rises from zero to half the archive](https://raw.githubusercontent.com/IotA-asce/oldhand/main/docs/img/inflation.svg)

That result shaped Oldhand’s two-pass ranking model: a bounded text-relevance pool
plus an unbounded safety pass for truly critical knowledge. Text relevance can
contribute 60 points; all metadata combined is capped at 44. Metadata breaks
ties between plausible matches—it cannot make an unrelated record win.

![Text relevance has a larger scoring budget than all metadata signals combined](https://raw.githubusercontent.com/IotA-asce/oldhand/main/docs/img/budget.svg)

Health tools are intentionally advisory. The first conflict detector was right
only four times in 29 flags; automatic “cleanup” would have damaged the archive.

![Four genuine defects were found among 29 initial conflict flags](https://raw.githubusercontent.com/IotA-asce/oldhand/main/docs/img/precision.svg)

## Integrations

```bash
oldhand setup claude          # also: antigravity, codex, cursor, opencode
oldhand setup claude --active --apply
```

By default, `setup` prints an exact diff and writes nothing without `--apply`.
Without `--active`, it adds a small, marked instruction block telling the agent to search
before non-trivial work, never touching hooks or MCP settings, and `--undo
--apply` removes only content Oldhand owns.

Passing `--active --apply` opts in to project-scoped active operation:

- **`claude`** creates `.claude/rules/oldhand.md`, merges lifecycle hooks into
  `.claude/settings.json` while preserving user hooks/permissions, and installs
  `.claude/commands/oldhand-dream.md`. For automatic search too, use
  `oldhand quickstart`, which keeps its hooks in your personal
  `.claude/settings.local.json`.
- **`antigravity`** creates `.agents/rules/oldhand.md`, merges `oldhand-active`
  into `.agents/hooks.json` while preserving existing hook groups, and installs
  `.agents/skills/oldhand-dream/SKILL.md`.
- **`cursor`** creates `.cursor/rules/oldhand.mdc` and `.cursor/rules/oldhand-dream.mdc`
  (printing a reminder to trigger `oldhand dream` directly since Cursor hooks
  are not auto-installed).
- **`codex` / `opencode`** update an existing root `AGENTS.md` with active and
  AutoDream guidance cleanly (`--undo --apply` removes only Oldhand's block).

Any harness that can run a shell command can use Oldhand without a plugin:
`oldhand search "..."` and `oldhand context --git-diff` are the core interface.

## Two kinds of memory

Oldhand separates what happened from what deserves to endure.

```text
workspace/
├── memory/                  durable, reviewed Markdown
│   ├── constraints/
│   ├── decisions/
│   └── lessons/
├── experience/runs/         discovery trees, frozen on completion
│   └── planner-v1.json
├── feedback/                durable retrieval usefulness judgments
│   └── events.jsonl
└── .oldhand/                local index, logs and proposal state
    ├── oldhand.db
    ├── retrieval.jsonl
    ├── sessions.jsonl
    └── dream/
```

**Durable memory** is the compact, reviewed truth future work should retrieve.
**Experience** is the larger tree of proposals, evaluations, costs, and outcomes
that lets Oldhand study *how* the answer was found. They meet only when a human
chooses to distill an evaluated result.

![A discovery task becomes a trace, is replayed under candidate policies, and can be distilled into durable memory](https://raw.githubusercontent.com/IotA-asce/oldhand/main/docs/img/replay-loop.svg)

The editable source is
[docs/diagrams/replay-loop.drawio](https://github.com/IotA-asce/oldhand/blob/main/docs/diagrams/replay-loop.drawio).

## Replay discovery, not just conclusions

Oldhand 0.5.0 integrates the history-as-simulator insight from
[Dream-RSI](https://arxiv.org/abs/2609.14858): a grounded search history can be
reused to compare exploration policies offline. Oldhand adopts the practical idea,
not autonomous self-modification.

```bash
oldhand run-start --id planner-v1 --task "Tune query planner" \
  --evaluator bench-v2 --policy breadth --workers 4

oldhand attempt-add planner-v1 --id branch-a --parent root \
  --proposal "Replace nested scan with indexed lookup"

oldhand attempt-evaluate planner-v1 branch-a --score 81.4 --correct \
  --outcome success --cost 2 --diagnostics-ref results/branch-a.json

oldhand run-finish planner-v1
oldhand replay planner-v1 --policy depth --budget 20 --json
oldhand policy-compare depth score-greedy --incumbent breadth \
  --budget 20 --holdout 1 --evaluator bench-v2
```

A replay policy sees only the prefix it has revealed, never the full future
tree. Breadth, depth, and score-greedy baselines are deterministic. Comparison
keeps the incumbent visible, isolates newer histories as a holdout, and never
rewrites or promotes policy code automatically.

For parallel discovery, share guardrails without forcing every worker down the
same remembered path:

```bash
oldhand explore-context "query planner selectivity" \
  --workers 4 --history-branches 1 --json
```

Every worker receives critical constraints and invariants. Only selected
branches receive directional decisions and lessons; the others stay free to
explore. After review, close the loop:

```bash
oldhand run-distill planner-v1 branch-a \
  --title "Indexed lookup avoids nested planner scans" \
  --type lesson --importance high \
  --topics "database,performance" --dry-run
```

Distillation accepts only an evaluated node from a completed run, cites the
canonical trace, and uses the normal collision, validation, and dry-run safety
checks. The human still decides what becomes memory.

## How retrieval works

```text
Markdown records
      │
      ├── whole-record index
      ├── meaningful ## / ### sections
      └── identifier expansion: totalCost → total · cost · totalCost
      │
      ▼
SQLite FTS5 candidate set
      │
      ├── bounded relevance pass
      └── unbounded critical-safety pass
      │
      ▼
score → deduplicate by record → apply optional cutoffs → return summaries
```

Recency has no authority. An old invariant remains authoritative until someone
explicitly resolves, deprecates, or supersedes it. Malformed records are reported
and skipped so one bad note cannot take retrieval offline.

## The CLI, by intent

| Intent | Commands |
|---|---|
| Begin and wire | `quickstart`, `init`, `guide`, `setup`, `validate`, `rebuild`, `selftest` |
| Discover | `collections`, `topics`, `list`, `stats` |
| Retrieve | `search`, `show`, `context`, `backlinks`, `links` |
| Create and classify | `new`, `sync-skills`, `topic`, `anchor`, `classify`, `rename` |
| Connect and retire | `relate`, `unrelate`, `status`, `supersede`, `compact` |
| Active & AutoDream | `hook`, `dream`, `dream-status`, `dream-apply`, `dream-reject` |
| Record experience | `run-start`, `attempt-add`, `attempt-evaluate`, `run-finish` |
| Inspect and replay | `runs`, `run-show`, `run-validate`, `replay`, `policy-compare` |
| Reuse experience | `explore-context`, `run-distill` |
| Diagnose and feedback | `doctor`, `conflicts`, `usage`, `eval`, `feedback`, `feedback-summary`, `feedback-propose`, `metrics`, `obsidian` |

Most agent-facing reads and writes support `--json`; previewable mutations
support `--dry-run`. The complete contract is in
[docs/CLI_SPEC.md](https://github.com/IotA-asce/oldhand/blob/main/docs/CLI_SPEC.md), and `oldhand --help` is
authoritative.

## Record anatomy

```markdown
---
schema_version: 1
id: config-replacement-semantics
type: constraint
status: current
importance: high
scope: repository
risk: high
durability: long_lived
evidence: verified
topics: [configuration, deployment]
anchors: [src/config_loader.py]
created_at: 2026-09-18T10:00:00+05:30
updated_at: 2026-09-18T10:00:00+05:30
expires_at: null
relations:
  depends_on: [deployment-loader]
---

# Config files replace instead of merge

## Summary

Supplying one environment-specific config file replaces the complete base
mapping; it does not merge keys. Restate every required key in the override.

## Knowledge

The loader treats the selected file as the whole configuration source…
```

Stable ids make automation safe. Lifecycle state keeps history without letting
it pollute normal search. Evidence describes how strongly the claim is grounded;
importance describes how costly it is to miss. They are not the same thing.

## What Oldhand promises

- **Local-first.** Indexing, retrieval, replay, and curation require no network.
- **Portable.** Markdown and YAML remain readable without Oldhand.
- **Disposable machinery.** SQLite can always be rebuilt from canonical files.
- **Fail-open reads.** One malformed record does not take healthy memory offline.
- **Fail-closed writes.** Mutations require a valid archive and validate the
  complete result.
- **Rollback protection.** A failed multi-record publication restores every
  original file.
- **Explicit retirement.** Stale knowledge stays inspectable as history.
- **No autonomous promotion.** Replay produces evidence; people choose policy
  and durable memory.
- **Privacy-audited metrics.** Exports exclude titles, ids, paths, summaries,
  queries, topics, and collection names.

Mutation follows one conservative path:

```text
validate archive → resolve ids → build proposed state → publish atomically
                                                        │
                                  failure ───────────────┴──── success
                                     │                           │
                               restore files              rebuild index
```

Oldhand refuses to mutate an archive that is already invalid.

## Privacy and measurement

Active hooks can store relative paths and up to 120 characters of a tool error
in `.oldhand/sessions.jsonl`. Inspect logs before sharing them.

Search and show events remain local in `.oldhand/retrieval.jsonl`. At most one
daily health snapshot is appended to `metrics/daily.jsonl`.

```bash
oldhand usage
oldhand metrics --full
oldhand metrics --export mine.json
```

Exports contain aggregate counts, rates, percentiles, versions, timestamps,
platform, and schema values. Oldhand audits every string and refuses to export
anything outside the disclosure allowlist. The exact contract is in
[METRICS.md](https://github.com/IotA-asce/oldhand/blob/main/docs/METRICS.md).

![Oldhand’s evidence program moves from one archive toward independent validation](https://raw.githubusercontent.com/IotA-asce/oldhand/main/docs/img/stages.svg)

## Honest limits

- Retrieval only helps when someone searches. Give agents a real trigger:
  search before non-trivial work and whenever a surprise feels familiar.
- Replay evaluates policies against recorded trees; it does not execute unseen
  proposals or prove a policy will generalize to a new task.
- Compaction does not synthesize prose. The target must already contain the
  intended canonical knowledge.
- Published measurements come from one archive. They are transparent findings,
  not claims of universal performance.
- Lifecycle commands preserve semantic YAML data but may normalize frontmatter
  formatting when rewriting a record.

<div align="center">

### Build the thing. Keep the reason.

MIT licensed. Local by design. Made for the next mind that opens the repo.

</div>

## Repository map

```text
.
├── memory/                    example canonical archive
├── experience/runs/           replayable discovery trees
├── src/oldhand/
│   ├── active.py              active lifecycle hook handlers
│   ├── analysis.py            conflicts, health, and privacy-audited metrics
│   ├── cli.py                 CLI dispatch and public surface
│   ├── dream.py               AutoDream consolidation and proposal engine
│   ├── experience.py          experience schema and replay logic
│   ├── feedback.py            durable usefulness judgments and eval drafts
│   ├── harness.py             setup --active wiring and canonical mutations
│   ├── skills.py              on-demand skill import and provenance tags
│   ├── indexing.py            incremental FTS5 and section indexing
│   ├── search.py              ranking, budgets, context, doctor, and eval
│   └── schema.sql             disposable SQLite schema
├── tools/migrate/             import and reconciliation tools
├── agent/                     harness-neutral operating policies
├── docs/img/                  rendered README figures
├── docs/diagrams/             editable draw.io sources
└── tools/verify.py            full project verifier
```

| Read next | Purpose |
|---|---|
| [START_HERE.md](https://github.com/IotA-asce/oldhand/blob/main/START_HERE.md) | the five-minute operating guide |
| [WRITING_RECORDS.md](https://github.com/IotA-asce/oldhand/blob/main/WRITING_RECORDS.md) | write records people can find |
| [INSTALL.md](https://github.com/IotA-asce/oldhand/blob/main/INSTALL.md) | install, configure PATH, and uninstall |
| [MIGRATING_AN_ARCHIVE.md](https://github.com/IotA-asce/oldhand/blob/main/docs/MIGRATING_AN_ARCHIVE.md) | adopt Oldhand in phases |
| [RECONCILING_AN_EXISTING_ARCHIVE.md](https://github.com/IotA-asce/oldhand/blob/main/docs/RECONCILING_AN_EXISTING_ARCHIVE.md) | resolve imported contradictions |
| [memory/SCHEMA.md](https://github.com/IotA-asce/oldhand/blob/main/memory/SCHEMA.md) | canonical record schema |
| [LESSONS.md](https://github.com/IotA-asce/oldhand/blob/main/docs/LESSONS.md) | the experiments and what they taught |

## Development

```bash
python3 -B tools/verify.py
python3 -B tools/verify.py --clean-checkout
```

The verifier parses every Python file as Python 3.10, runs unit, migration,
installer, and end-to-end suites, then executes ranking invariants. Clean
checkout mode applies the working patch to a temporary clone without stashing
or resetting the current tree.

