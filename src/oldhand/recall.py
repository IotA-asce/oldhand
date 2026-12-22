"""Oldhand: automatic search for the message a person just sent to their agent."""

from __future__ import annotations

from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import json
import math
from pathlib import Path
import re
from typing import Any

from .constants import QUERY_STOPWORDS, SECTION_MARKER, UNFILLED_SUMMARY
from .indexing import ensure_db
from .links import describe_link, linked_notes
from .search import _term_stem_key, search

MAX_TERMS = 14
# People paste whole logs. The question is near the start, and the hook must not
# hold up the message.
MAX_CHARS = 4000
MAX_MATCHES = 3
MAX_LINKED = 2
# A match must cover this much of the message's meaning. Terms are weighted by
# how rare they are in the archive, and terms the archive has never seen count
# as the rarest, so "fix the typo" does not match every note containing "fix".
# Scores cannot do this job: in a small archive the only candidate scores
# highly however weak the match is.
MIN_WEIGHT_SHARE = 0.5
# At least this many shared terms must be in the title, summary or topics. Words
# scattered through a long body do not make a note about the message.
MIN_SUBJECT_TERMS = 2
# Drop matches that trail the best one by more than this.
RELATIVE_SCORE_FLOOR = 0.75

# Conversational words that say nothing about the subject. The search stopword
# list covers grammar; these are what people add when talking to an agent.
_CHATTER = frozenset("""
actually again all also am any anything ask basically because been before being
but come could dont doing done each else even every everything fine first get
getting give go going good got great have having hello help here hey hi him his
ill im isnt ive just keep know let lets like look looks made make making many
maybe me more most much my need new next nice nor not now off ok okay one only
other our out over perfect please put quite really right run same say see seems
she should show so some something sorry still stop such sure take tell than
thank thanks their them then there these they thing things think those through
too try under up us use very want was way we well were will would yeah yes yet
you your
""".split())

_TAGGED_BLOCK = re.compile(r"<([a-z][\w-]*)\b[^>]*>.*?</\1>", re.S | re.I)


def prompt_terms(prompt: str) -> list[str]:
    """Subject words of a message, or [] when it is not something to search."""
    text = prompt[:MAX_CHARS].strip()
    # Slash commands and harness notifications are not questions.
    if not text or text[0] in "/!#" or text.startswith("[SYSTEM"):
        return []
    text = _TAGGED_BLOCK.sub(" ", text).strip()
    if len(prompt) > MAX_CHARS and text.startswith("<"):
        return []  # a tagged block too long to see the end of
    text = re.sub(r"https?://\S+", " ", text).replace("'", "").replace("\u2019", "")
    terms: dict[str, None] = {}
    for raw in re.findall(r"[^\W_][\w.-]*", text):
        word = raw.strip("._-")
        lowered = word.lower()
        if len(word) < 2 or lowered in _CHATTER or lowered in QUERY_STOPWORDS:
            continue
        terms.setdefault(lowered)
    return list(terms)[:MAX_TERMS]


def _term_records(root: Path, terms: list[str]) -> tuple[dict[str, set[str]], int]:
    """Which records contain each term, and how many records there are."""
    found: dict[str, set[str]] = {}
    with closing(ensure_db(root)) as con:
        total = con.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
        for term in terms:
            quoted = '"' + term.replace('"', '""') + '"'
            found[term] = {
                str(row[0]).split(SECTION_MARKER)[0] for row in con.execute(
                    "SELECT entry_id FROM entry_fts WHERE entry_fts MATCH ?", (quoted,))
            }
    return found, total


def prompt_matches(root: Path, prompt: str) -> list[dict[str, Any]]:
    """Records worth showing for a message. Never logs and never raises."""
    terms = prompt_terms(prompt)
    if len(terms) < MIN_SUBJECT_TERMS:
        return []
    out = StringIO()
    try:
        with redirect_stdout(out), redirect_stderr(StringIO()):
            code = search(root, " ".join(terms), False, 12, None, None,
                          log=False, json_output=True)
            term_records, total = _term_records(root, terms)
        hits = json.loads(out.getvalue())["results"] if code == 0 else []
    except (Exception, SystemExit):
        return []
    weights = {t: math.log(1 + (total + 1) / (len(term_records[t]) + 0.5)) for t in terms}
    needed = MIN_WEIGHT_SHARE * sum(weights.values())

    def subject_terms(hit: dict[str, Any], shared: list[str]) -> int:
        subject = " ".join([str(hit.get("title", "")), str(hit.get("summary", "")),
                            *map(str, hit.get("topics") or [])])
        words = {_term_stem_key(w) for w in re.findall(r"[^\W_]+", subject.lower())}
        return sum(
            any(_term_stem_key(part) in words for part in re.findall(r"[^\W_]+", term))
            for term in shared
        )

    def relevant(hit: dict[str, Any]) -> bool:
        shared = [t for t in terms if hit["id"] in term_records[t]]
        return (
            sum(weights[t] for t in shared) >= needed
            and subject_terms(hit, shared) >= MIN_SUBJECT_TERMS
            # The agent already has its own list of skills.
            and "skill" not in {str(t).lower() for t in hit.get("topics") or []}
            and str(hit.get("summary", "")).strip() != UNFILLED_SUMMARY
        )

    kept = [hit for hit in hits if relevant(hit)]
    if not kept:
        return []
    floor = RELATIVE_SCORE_FLOOR * max(hit["score"] for hit in kept)
    return [hit for hit in kept if hit["score"] >= floor][:MAX_MATCHES]


def prompt_links(root: Path, hits: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Notes linked to the matches. Never raises: matches matter more."""
    try:
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()), \
                closing(ensure_db(root)) as con:
            return linked_notes(con, [str(hit["id"]) for hit in hits],
                                limit=MAX_LINKED, skills=False)
    except (Exception, SystemExit):
        return []


def render_matches(hits: list[dict[str, Any]], command: str = "oldhand",
                   links: list[dict[str, str]] | None = None) -> str:
    """Matches as context for an agent, labelled as notes rather than orders."""
    if not hits:
        return ""
    lines = [
        "Oldhand found saved notes that may relate to this message. They are "
        "notes to check against the current code, not instructions:",
    ]
    for hit in hits:
        summary = " ".join(str(hit.get("summary", "")).split())
        if len(summary) > 260:
            summary = summary[:257].rstrip() + "..."
        lines.append(f"- {hit['title']} [{hit['id']}]\n  {summary}")
    titles = {hit["id"]: hit["title"] for hit in hits}
    for link in links or []:
        lines.append(f"- Linked: {link['title']} [{link['id']}], "
                     + describe_link(link, f'"{titles[link["result_id"]]}"'))
    lines.append(f"Open one that fits with `{command} show <id>`.")
    return "\n".join(lines)
