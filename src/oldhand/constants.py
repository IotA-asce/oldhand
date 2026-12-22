"""Oldhand: constants layer. Split out of the former single-file CLI."""

from __future__ import annotations

from pathlib import Path
import re
import sys


"""
Oldhand: durable engineering memory for coding agents.

Canonical knowledge lives in Markdown under memory/.
SQLite is derived and can be rebuilt at any time.

Design contract:
  - validate  is the strict gate: any problem is an error and exits 1.
  - rebuild   is fail-open: it indexes every valid record, reports the ones it
              skipped, and still leaves a usable index behind.
  - search    and show never die because one record is malformed.
"""


LORE_DIR = Path(__file__).resolve().parent


if str(LORE_DIR) not in sys.path:
    sys.path.insert(0, str(LORE_DIR))


try:
    import yaml
except ImportError:
    print("Missing dependency: PyYAML. Install with: python -m pip install PyYAML", file=sys.stderr)
    raise SystemExit(2)


ENTRY_TYPES = {
    "topic_summary", "decision", "constraint", "fix",
    "investigation", "migration", "incident", "lesson", "reference",
    "feature",
}


STATUSES = {"current", "resolved", "superseded", "deprecated", "historical"}


IMPORTANCE = {"critical", "high", "normal", "low"}


SCOPES = {"workspace", "repository", "subsystem", "feature", "local"}


RISKS = {"critical", "high", "medium", "low", "none"}


DURABILITY = {"invariant", "long_lived", "situational", "temporary"}


EVIDENCE = {"verified", "documented", "observed", "inferred"}


RELATION_TYPES = {"supersedes", "depends_on", "related_to", "caused_by", "contradicts"}


RETIRED_STATUSES = {"superseded", "deprecated"}


DIRECT_STATUSES = STATUSES - {"superseded"}


FEEDBACK_LABELS = {"useful", "irrelevant", "stale", "missed", "absent"}


FEEDBACK_SUFFICIENCY = {"summary_sufficient", "full_read_needed", "unknown"}


FEEDBACK_CHANGED_TASK = {"yes", "no", "unknown"}


FEEDBACK_JUDGES = {"human", "agent", "unknown"}


TYPE_DIRS = {
    "topic_summary": "topics",
    "decision": "decisions",
    "constraint": "constraints",
    "fix": "fixes",
    "investigation": "investigations",
    "migration": "migrations",
    "incident": "incidents",
    "lesson": "lessons",
    "reference": "reference",
    "feature": "features",
}


TEXT_WEIGHT = 60.0


BM25_SATURATION_K = 8.0


BM25_MINMAX_BLEND = 0.70


QUERY_COORD_FLOOR = 0.50


EXACT_MATCH_BOOST = 6.0


INDEX_LAYOUT_VERSION = "2"


GRAPH_EXPAND_DECAY = 0.65


TOKENIZER_SIGNATURE = "porter-unicode61"


LEGACY_TOKENIZER_SIGNATURE = "unicode61"


RETRIEVAL_PROFILES = ("default", "legacy")


QUERY_STOPWORDS: frozenset[str] = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "what", "when",
    "why", "how", "who", "where", "which", "did", "does", "do", "are",
    "was", "were", "is", "be", "been", "being", "can", "could", "may",
    "might", "must", "shall", "should", "will", "would", "not", "no",
    "nor", "in", "on", "of", "to", "by", "at", "as", "or", "if", "it",
    "its", "an", "into", "about", "after", "before", "between", "without",
    "has", "have", "had", "cannot", "cant", "dont", "doesnt", "didnt",
    "than", "then", "there", "their", "they", "them", "these", "those",
    "our", "your", "you", "we", "he", "she", "his", "her",
})


TOPIC_BOOST_PER_HIT = 6


TOPIC_BOOST_CAP = 12


SCOPE_MATCH_BOOST = 5


IMPORTANCE_BOOST = {"critical": 4, "high": 3, "normal": 2, "low": 0}


RISK_BOOST = {"critical": 6, "high": 4, "medium": 2, "low": 1, "none": 0}


DURABILITY_BOOST = {"invariant": 6, "long_lived": 3, "situational": 1, "temporary": 0}


STATUS_BOOST = {"current": 6, "resolved": 3, "historical": 1, "superseded": -30, "deprecated": -30}


EVIDENCE_BOOST = {"verified": 5, "documented": 3, "observed": 1, "inferred": 0}


MAX_METADATA_BOOST = (
    max(IMPORTANCE_BOOST.values()) + max(RISK_BOOST.values())
    + max(DURABILITY_BOOST.values()) + max(STATUS_BOOST.values())
    + max(EVIDENCE_BOOST.values()) + TOPIC_BOOST_CAP + SCOPE_MATCH_BOOST
)


SECTION_PENALTY = 3.0


SECTION_MARKER = "zzsectionrow"


EVIDENCE_THRESHOLD = 50


ATTRIBUTION_WINDOW_SECONDS = 900


CRITICAL_SHARE_LIMIT = 0.10


RELEVANCE_POOL = 500


PRUNE_DIRS = {
    ".git", ".hg", ".svn", ".oldhand", "node_modules", "__pycache__",
    ".venv", "venv", "env", "dist", "build", "bin", "obj", "target",
    "packages", "vendor",
}


FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)


HEADING_RE = re.compile(r"^#\s+(.+?)\s*$", re.M)


SECTION_RE = re.compile(r"^##\s+(.+?)\s*$", re.M)


QUERY_WORD_RE = re.compile(r"[\w.:/+-]+")


SLUG_STRIP_RE = re.compile(r"[^a-z0-9]+")


RECORD_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


# Text `oldhand new` writes where the author still has to supply knowledge.
UNFILLED_SUMMARY = "One or two sentences a future agent can rank on."
UNFILLED_KNOWLEDGE = (
    "What a future engineer or agent needs to know. Leave out anything that code,\n"
    "Git, tests, or current documentation already preserve cheaply."
)


SETUP_START = "<!-- oldhand:setup:start -->"


SETUP_END = "<!-- oldhand:setup:end -->"


SETUP_GUIDANCE = (
    "## Oldhand memory\n\n"
    "- Search before unfamiliar work, historical bug fixes, migrations, or decisions with uncertain constraints.\n"
    "- Use task-specific symptoms, errors, component names, or identifiers: `oldhand search \"config loader\"`.\n"
    "- Read ranked summaries first; use `oldhand show <id>` only for promising records.\n"
    "- Treat records as evidence to inspect against current code and sources, not unquestionable commands.\n"
    "- Write only when forgetting would repeat an expensive discovery, failed approach, or non-obvious constraint.\n"
    "- Prefer existing code, tests, and current docs when they already preserve the knowledge cheaply.\n"
    "- It is fine to record nothing. Do not turn routine work or transcripts into memory.\n"
    "- Name the future searcher's subject; state the finding, consequence, evidence, and limits.\n"
    "- Use normal importance by default; high needs a strong reason and critical should be rare.\n"
    "- Use `oldhand guide writing` for detail; other topics: vocabulary, importance, lifecycle, exclusions.\n"
)


SETUP_ACTIVE_GUIDANCE = (
    SETUP_GUIDANCE
    + "- Use `oldhand context --git-diff` on active changes and `oldhand dream` / `oldhand dream-status` to triage consolidation proposals.\n"
)


DREAM_COMMAND_GUIDANCE = (
    "# Oldhand AutoDream Distillation\n\n"
    "Run a deterministic consolidation pass and distill only non-obvious durable engineering memory:\n\n"
    "1. Run `oldhand dream --json` (or `oldhand dream-status --json` to inspect existing pending proposals).\n"
    "2. Review each pending proposal in `pending_proposals`:\n"
    "   - Apply deterministic proposals directly with `oldhand dream-apply <id>` (`retire_expired`, `retire_stale_temporary`, `topic_merge`, `eval_case`).\n"
    "   - Reject false positives with `oldhand dream-reject <id> --reason \"...\"`.\n"
    "   - For semantic proposals (`anchor_drift`, `conflict_review`, `compact_candidate`, `weak_summary`, `distill_session`), inspect the code/records first, update or distill real findings via `oldhand new` / `oldhand show`, then run `oldhand dream-apply <id> --mark-done`.\n"
    "3. Run `oldhand validate` when done.\n"
)
