"""Oldhand: links between records, declared or written in the text.

A record links to another through a declared relation or by naming its id or
file in its own text. Mentions are read from the indexed text when needed and
never stored as relations: `conflicts` takes a relation to mean that someone
has compared the two records, and naming a record does not say that.
"""

from __future__ import annotations

from collections import Counter
from contextlib import closing
import json
import math
from pathlib import Path
import posixpath
import re
import sqlite3
import time
from typing import Any, Iterable

from .constants import RETIRED_STATUSES, SECTION_MARKER, UNFILLED_SUMMARY
from .indexing import ensure_db
from .records import is_expired

MENTION = "mentions"
MAX_LINKED = 5
# How many records that may mention a result are read to confirm it.
MENTION_POOL = 50

# Similar wording is weak evidence of a link, so suggestions stay few and a
# person or agent decides. Tuned by reading pairs from a real archive.
SUGGEST_MIN_SIMILARITY = 0.3
SUGGEST_PER_RECORD = 3
# `conflicts` defaults. Those pairs may need merging or retiring, and linking
# them would remove them from its report.
CONFLICT_OVERLAP = 0.35
CONFLICT_POLARITY_OVERLAP = 0.25

# Two records are compared only if they share a word this uncommon, which keeps
# large archives from comparing every pair.
COMMON_TERM_RECORDS = 20
COMMON_TERM_SHARE = 0.02

RECENT_SECONDS = 30 * 60
# More files than this at once is a clone or an import, not someone writing.
RECENT_MAX = 5

_TOKEN = re.compile(r"(?<![\w./-])[A-Za-z0-9][\w.-]*")
_CODE = re.compile(r"`([^`\s]+)`")
_FILE = re.compile(r"[\w./-]+\.md\b")
_LINK_TARGET = re.compile(r"\]\(([^)\s#]+\.md)")


def _distinctive(record_id: str) -> bool:
    """Whether an id in plain prose can only be a reference to the record."""
    return "_" in record_id or record_id.count("-") >= 2


class _Catalogue:
    """Ids, paths and states of every record, for resolving mentions."""

    def __init__(self, con: sqlite3.Connection):
        self.rows = {str(r["id"]): r for r in con.execute(
            """SELECT e.id, e.title, e.path, e.status, e.expires_at, e.collection_id,
                      c.name AS collection_name
               FROM entries e JOIN collections c ON c.id = e.collection_id""")}
        self.by_path: dict[str, list[str]] = {}
        for rid, row in self.rows.items():
            self.by_path.setdefault(posixpath.basename(row["path"]), []).append(rid)

    def active(self, record_id: str) -> bool:
        row = self.rows[record_id]
        return row["status"] not in RETIRED_STATUSES and not is_expired(row["expires_at"])

    def _at(self, source: str, target: str, bare: bool) -> str | None:
        """The one record a written file path points to."""
        here = self.rows[source]
        relative = posixpath.normpath(posixpath.join(posixpath.dirname(here["path"]), target))
        tail = re.sub(r"^(\.{1,2}/)+", "", target)
        found = []
        for rid in self.by_path.get(posixpath.basename(target), []):
            path = self.rows[rid]["path"]
            same = self.rows[rid]["collection_id"] == here["collection_id"]
            # A bare file name in prose could be any file, so it needs a folder
            # or a Markdown link.
            if same and path == relative and (bare or "/" in target):
                return rid
            if "/" in tail and (f"/{tail}".endswith(f"/{path}") or path.endswith(f"/{tail}")):
                found.append(rid)
        return found[0] if len(found) == 1 else None

    def mentioned(self, record_id: str, text: str) -> set[str]:
        """Records that `text`, belonging to `record_id`, names by id or file."""
        found = set()
        for raw in _TOKEN.findall(text):
            token = raw.rstrip(".-")
            if token in self.rows and _distinctive(token):
                found.add(token)
        found.update(t for t in _CODE.findall(text) if t in self.rows)
        for target in _FILE.findall(text):
            found.add(self._at(record_id, target, bare=False))
        for target in _LINK_TARGET.findall(text):
            found.add(self._at(record_id, target, bare=True))
        return {f for f in found if f and f != record_id}


def _text(row: Any) -> str:
    return f"{row['summary']}\n{row['body']}"


def _texts(con: sqlite3.Connection, ids: Iterable[str]) -> dict[str, str]:
    ids = list(ids)
    marks = ",".join("?" * len(ids))
    return {str(r["id"]): _text(r) for r in con.execute(
        f"SELECT id, summary, body FROM entries WHERE id IN ({marks})", ids)}


def mention_edges(con: sqlite3.Connection, record_id: str,
                  catalogue: _Catalogue | None = None) -> tuple[set[str], set[str]]:
    """Records this one names, and records that name it."""
    known = catalogue or _Catalogue(con)
    outgoing = known.mentioned(record_id, _texts(con, [record_id]).get(record_id, ""))
    # The text index narrows down who might name this record; reading their
    # text confirms it.
    stem = posixpath.basename(known.rows[record_id]["path"])
    phrases = [re.sub(r"[^A-Za-z0-9]+", " ", name).strip() for name in (record_id, stem)]
    query = " OR ".join(f'"{p}"' for p in dict.fromkeys(phrases) if p)
    candidates: dict[str, None] = {}
    if query:
        for row in con.execute(
            "SELECT entry_id FROM entry_fts WHERE entry_fts MATCH ? ORDER BY rank LIMIT ?",
            (query, MENTION_POOL * 4),
        ):
            candidates.setdefault(str(row[0]).split(SECTION_MARKER)[0])
    candidates.pop(record_id, None)
    names = [c for c in candidates if c in known.rows][:MENTION_POOL]
    incoming = {
        rid for rid, text in _texts(con, names).items()
        if record_id in known.mentioned(rid, text)
    }
    return outgoing, incoming


def linked_notes(con: sqlite3.Connection, result_ids: list[str], *,
                 collection: str | None = None, limit: int = MAX_LINKED,
                 skills: bool = True) -> list[dict[str, str]]:
    """Active records one link away from the results and not among them.

    Best result first, then declared relations before mentions. `direction` is
    seen from the result: an incoming mention means the note names the result.
    """
    if not result_ids:
        return []
    known = _Catalogue(con)
    skipped = set() if skills else {str(r[0]) for r in con.execute(
        """SELECT et.entry_id FROM entry_topics et JOIN topics t ON t.id = et.topic_id
           WHERE t.topic_key = 'skill'""")}
    found: dict[str, dict[str, str]] = {}
    for result_id in result_ids:
        edges = [(str(r["relation_type"]), str(r["target_entry_id"]), "outgoing")
                 for r in con.execute(
                     "SELECT relation_type, target_entry_id FROM relations "
                     "WHERE source_entry_id=? ORDER BY relation_type, target_entry_id",
                     (result_id,))]
        edges += [(str(r["relation_type"]), str(r["source_entry_id"]), "incoming")
                  for r in con.execute(
                      "SELECT relation_type, source_entry_id FROM relations "
                      "WHERE target_entry_id=? ORDER BY relation_type, source_entry_id",
                      (result_id,))]
        outgoing, incoming = mention_edges(con, result_id, known)
        edges += [(MENTION, rid, "outgoing") for rid in sorted(outgoing)]
        edges += [(MENTION, rid, "incoming") for rid in sorted(incoming)]
        for relation, rid, direction in edges:
            row = known.rows.get(rid)
            if (row is None or rid in found or rid in result_ids or rid in skipped
                    or not known.active(rid)
                    or (collection and row["collection_name"] != collection)):
                continue
            found[rid] = {
                "id": rid, "title": str(row["title"]), "relation": relation,
                "direction": direction, "result_id": result_id,
            }
            if len(found) >= limit:
                return list(found.values())
    return list(found.values())


def describe_link(link: dict[str, str], result: str) -> str:
    """How a linked note relates to `result`, in words."""
    relation, incoming = link["relation"], link["direction"] == "incoming"
    if relation == MENTION:
        return f"names {result}" if incoming else f"named in {result}"
    words = relation.replace("_", " ")
    if relation in ("related_to", "contradicts"):
        return f"{words} {result}"
    return f"{words} {result}" if incoming else f"{result} {words} it"


def render_linked(links: list[dict[str, str]], result_ids: list[str]) -> str:
    lines = ["Linked notes (not matches, but tied to a result above):"]
    for link in links:
        number = result_ids.index(link["result_id"]) + 1
        lines.append(f"- {link['title']} [{link['id']}]: "
                     f"{describe_link(link, f'result {number}')}")
    return "\n".join(lines)


def _all_edges(con: sqlite3.Connection, known: _Catalogue,
               texts: dict[str, str]) -> set[frozenset[str]]:
    edges = {frozenset((str(r[0]), str(r[1]))) for r in con.execute(
        "SELECT source_entry_id, target_entry_id FROM relations")}
    for rid, text in texts.items():
        edges.update(frozenset((rid, other)) for other in known.mentioned(rid, text))
    return edges


def suggest_links(root: Path, only: set[str] | None = None,
                  limit: int = 20) -> dict[str, Any]:
    """Pairs of similar records that nobody has linked, most similar first."""
    from .analysis import _dup_tokens, _summary_polarity
    from .search import _term_stem_key

    with closing(ensure_db(root)) as con:
        known = _Catalogue(con)
        rows = {str(r["id"]): r for r in con.execute(
            "SELECT id, title, summary, body FROM entries")}
        edges = _all_edges(con, known, {rid: _text(r) for rid, r in rows.items()})
        topics: dict[str, set[str]] = {}
        for row in con.execute("""SELECT et.entry_id, t.topic_key FROM entry_topics et
                                  JOIN topics t ON t.id = et.topic_id"""):
            topics.setdefault(str(row[0]), set()).add(str(row[1]))
    pool = [
        rid for rid, row in rows.items()
        if known.active(rid) and "skill" not in topics.get(rid, set())
        and str(row["summary"]).strip() != UNFILLED_SUMMARY
    ]
    plain = {rid: _dup_tokens(f"{rows[rid]['title']} {rows[rid]['summary']}") for rid in pool}
    terms = {
        rid: {_term_stem_key(w) for w in plain[rid]}
        | {f"#{t}" for t in topics.get(rid, set()) if t != "untriaged"}
        for rid in pool
    }
    # Rare shared words count for more, so two notes about one project do not
    # look alike merely because both name the project.
    counts = Counter(term for words in terms.values() for term in words)
    weight = {term: math.log(1 + len(pool) / n) ** 2 for term, n in counts.items()}
    size = {rid: math.sqrt(sum(weight[t] for t in terms[rid])) for rid in pool}
    postings: dict[str, list[str]] = {}
    common = max(COMMON_TERM_RECORDS, COMMON_TERM_SHARE * len(pool))
    for rid in pool:
        for term in terms[rid]:
            if counts[term] <= common:
                postings.setdefault(term, []).append(rid)

    def for_conflicts(a: str, b: str) -> bool:
        shared = len(plain[a] & plain[b]) / (len(plain[a] | plain[b]) or 1)
        if shared >= CONFLICT_OVERLAP:
            return True
        if shared < CONFLICT_POLARITY_OVERLAP:
            return False
        sides = {_summary_polarity(f"{rows[r]['title']} {rows[r]['summary']}") for r in (a, b)}
        return None not in sides and len(sides) == 2

    pairs: dict[frozenset[str], float] = {}
    left_to_conflicts: set[frozenset[str]] = set()
    for rid in pool if only is None else [r for r in pool if r in only]:
        near = {other for term in terms[rid] for other in postings.get(term, ())} - {rid}
        scored = ((sum(weight[t] for t in terms[rid] & terms[other])
                   / (size[rid] * size[other]), other) for other in near)
        close = sorted((item for item in scored if item[0] >= SUGGEST_MIN_SIMILARITY),
                       key=lambda item: (-item[0], item[1]))
        kept = 0
        for score, other in close:
            if kept >= SUGGEST_PER_RECORD:
                break
            pair = frozenset((rid, other))
            if pair in edges:
                continue
            if for_conflicts(rid, other):
                left_to_conflicts.add(pair)
                continue
            pairs[pair] = score
            kept += 1
    linked = {rid for edge in edges for rid in edge}
    suggestions = []
    for pair, score in sorted(pairs.items(), key=lambda p: (-p[1], sorted(p[0])))[:limit]:
        a, b = sorted(pair)
        if only and a not in only:
            a, b = b, a
        suggestions.append({
            "source": a, "source_title": str(rows[a]["title"]),
            "target": b, "target_title": str(rows[b]["title"]),
            "similarity": round(score, 2),
            "command": f"oldhand relate {a} related_to {b}",
        })
    return {
        "records": len(rows), "linked_records": len(linked), "links": len(edges),
        "suggestions": suggestions, "found": len(pairs),
        "left_to_conflicts": len(left_to_conflicts),
    }


def links_command(root: Path, record_id: str | None, limit: int,
                  json_output: bool = False) -> int:
    """Report how connected the archive is and suggest links. Writes nothing."""
    import sys

    if record_id is not None:
        with closing(ensure_db(root)) as con:
            if con.execute("SELECT 1 FROM entries WHERE id=?", (record_id,)).fetchone() is None:
                print(f"Unknown record id: {record_id}", file=sys.stderr)
                return 1
    report = suggest_links(root, {record_id} if record_id else None, limit)
    if json_output:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if record_id is None:
        print(f"{report['linked_records']} of {report['records']} record(s) are linked "
              f"to another, by {report['links']} link(s).")
    if not report["suggestions"]:
        print("No links to suggest.")
    else:
        shown = len(report["suggestions"])
        more = f" (showing {shown})" if report["found"] > shown else ""
        print(f"{report['found']} possible link(s){more}. These notes use similar words. "
              "Read both before linking, and skip pairs that only sound alike:\n")
        for item in report["suggestions"]:
            print(f"- {item['source_title']}\n  {item['target_title']}\n  {item['command']}")
        print("\nUse depends_on or caused_by instead of related_to when that is what "
              "you mean.")
    if report["left_to_conflicts"]:
        print(f"\n{report['left_to_conflicts']} more pair(s) may repeat or contradict each "
              "other. Settle those with `oldhand conflicts`.")
    return 0


def recent_suggestions(root: Path, now: float | None = None) -> list[dict[str, Any]]:
    """Suggestions for the few records written in the last half hour."""
    since = (time.time() if now is None else now) - RECENT_SECONDS
    with closing(ensure_db(root)) as con:
        rows = con.execute("""SELECT e.id, e.path, c.root_path FROM entries e
                              JOIN collections c ON c.id = e.collection_id""").fetchall()
    recent = set()
    for row in rows:
        try:
            if (Path(row["root_path"]) / row["path"]).stat().st_mtime >= since:
                recent.add(str(row["id"]))
        except OSError:
            continue
    if not recent or len(recent) > RECENT_MAX:
        return []
    return suggest_links(root, recent, limit=3)["suggestions"]


def print_recent_suggestions(root: Path) -> None:
    """After a rebuild, offer links for new records. Never fails the rebuild."""
    try:
        found = recent_suggestions(root)
    except (OSError, sqlite3.Error, ValueError):
        return
    if found:
        print("Possible links for the records you just wrote. Read both first:")
        for item in found:
            print(f"- {item['source_title']} / {item['target_title']}\n  {item['command']}")
