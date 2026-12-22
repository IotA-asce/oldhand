"""Oldhand: search layer. Split out of the former single-file CLI."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any
import hashlib
import json
import re
import subprocess
import sys

from .constants import (
    ATTRIBUTION_WINDOW_SECONDS,
    BM25_MINMAX_BLEND,
    BM25_SATURATION_K,
    DURABILITY_BOOST,
    EVIDENCE_BOOST,
    EVIDENCE_THRESHOLD,
    EXACT_MATCH_BOOST,
    GRAPH_EXPAND_DECAY,
    IMPORTANCE_BOOST,
    INDEX_LAYOUT_VERSION,
    QUERY_COORD_FLOOR,
    QUERY_STOPWORDS,
    QUERY_WORD_RE,
    RELEVANCE_POOL,
    RETIRED_STATUSES,
    RISK_BOOST,
    SCOPE_MATCH_BOOST,
    SECTION_MARKER,
    SECTION_PENALTY,
    STATUS_BOOST,
    TEXT_WEIGHT,
    TOKENIZER_SIGNATURE,
    TOPIC_BOOST_CAP,
    TOPIC_BOOST_PER_HIT,
)
from .records import check_anchor_drift, extract_sections, is_expired
from .workspace import display_path
from .links import MENTION, linked_notes, mention_edges, render_linked
from .indexing import (
    _IDENT,
    ensure_db,
    expand_identifiers,
    find_recent_search_event,
    log_retrieval,
    new_event_id,
    resolve_retrieval_profile,
    token_estimate,
    warn_index_state,
)


def _truncate_to_chars(text: str, max_chars: int, suffix: str = "...") -> tuple[str, bool]:
    """Deterministically clip text to at most `max_chars` characters."""
    if len(text) <= max_chars:
        return text, False
    if max_chars <= 0:
        return "", True
    if max_chars <= len(suffix):
        return text[:max_chars], True
    cut = max_chars - len(suffix)
    min_word_cut = int(cut * 0.8)
    space_idx = text.rfind(" ", min_word_cut, cut)
    if space_idx > min_word_cut:
        cut = space_idx
    clipped = text[:cut].rstrip()
    return (clipped + suffix)[:max_chars], True


def _finalize_budget_json(payload: dict[str, Any]) -> str:
    """Serialize JSON payload with stabilized `output_tokens`."""
    payload["output_tokens"] = token_estimate(json.dumps(payload, ensure_ascii=False, indent=2))
    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    tok = token_estimate(rendered)
    if tok != payload["output_tokens"]:
        payload["output_tokens"] = tok
        rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    return rendered


def _extract_query_signals(raw_query: str) -> tuple[list[str], list[str]]:
    """Extract multi-word double-quoted phrases and compound identifiers from `raw_query`."""
    phrases: list[str] = []
    seen_phrases: set[str] = set()
    for raw_phrase in re.findall(r'"([^"]+)"', raw_query):
        norm = " ".join(raw_phrase.strip().lower().split())
        if len(QUERY_WORD_RE.findall(norm)) >= 2 and norm not in seen_phrases:
            seen_phrases.add(norm)
            phrases.append(norm)
    exact_idents: list[str] = []
    seen_idents: set[str] = set()
    for match in _IDENT.finditer(raw_query):
        ident = match.group(0).lower()
        if ident not in seen_idents:
            seen_idents.add(ident)
            exact_idents.append(ident)
    return phrases, exact_idents


def _extract_strict_phrases(raw_query: str) -> list[str]:
    """Extract double-quoted phrases (1+ words), or full normalized query if none quoted."""
    phrases: list[str] = []
    seen: set[str] = set()
    for raw_phrase in re.findall(r'"([^"]+)"', raw_query):
        norm = " ".join(raw_phrase.strip().lower().split())
        if norm and norm not in seen:
            seen.add(norm)
            phrases.append(norm)
    if not phrases:
        fallback = " ".join(raw_query.strip().lower().split())
        if fallback:
            phrases.append(fallback)
    return phrases


def _phrase_in_segment(phrase: str, segment: str) -> bool:
    """Case-insensitive whitespace-normalized phrase match respecting word boundaries."""
    norm_seg = " ".join(segment.lower().split())
    if not norm_seg:
        return False
    prefix = r"(?<!\w)" if phrase[0].isalnum() or phrase[0] == "_" else ""
    suffix = r"(?!\w)" if phrase[-1].isalnum() or phrase[-1] == "_" else ""
    return re.search(prefix + re.escape(phrase) + suffix, norm_seg) is not None


def _row_matches_strict_phrases(row: Any, phrases: list[str]) -> bool:
    """Require every phrase to match within a single field or heading-bounded section."""
    segments: list[str] = [str(row["title"]), str(row["summary"])]
    body = str(row["body"])
    # Split on markdown headings so phrases cannot span separate sections.
    for part in re.split(r"(?m)^#{1,6}\s+", body):
        stripped = part.strip()
        if stripped:
            segments.append(stripped)
    return all(any(_phrase_in_segment(p, seg) for seg in segments) for p in phrases)


def _term_stem_key(word: str) -> str:
    """Lightweight deterministic stem key for query-term coverage scoring."""
    w = word.lower()
    if len(w) <= 3:
        return w
    if w.endswith(("ies", "ied")) and len(w) > 4:
        w = w[:-3] + "i"
    elif w.endswith("ing") and len(w) > 5:
        w = w[:-3]
    elif w.endswith("es") and len(w) > 4 and not w.endswith(("ss", "us", "is")):
        w = w[:-2]
    elif w.endswith("ed") and len(w) > 4:
        w = w[:-2]
    elif w.endswith("s") and len(w) > 3 and not w.endswith(("ss", "us", "is")):
        w = w[:-1]
    if w.endswith("e") and len(w) >= 4:
        w = w[:-1]
    elif w.endswith("y") and len(w) >= 4:
        w = w[:-1] + "i"
    return w


def _row_term_coverage(row: Any, atomic_qwords: set[str], from_section: bool) -> float:
    """Fraction of atomic query terms covered by this FTS candidate row."""
    if len(atomic_qwords) <= 1:
        return 1.0
    if from_section:
        text = f"{row['fts_summary']} {row['fts_body']} {row['fts_topics']}"
    else:
        text = (
            f"{row['title']} {row['summary']} {row['body']} "
            f"{row['fts_summary']} {row['fts_topics']}"
        )
    text_lower = text.lower()
    row_words = set(re.findall(r"[a-z0-9]+", text_lower))
    row_stems = {_term_stem_key(w) for w in row_words}
    hits = 0
    for term in atomic_qwords:
        t_low = term.lower()
        if t_low in row_words or _term_stem_key(t_low) in row_stems or (
            re.search(r"[._:/-]", t_low) and t_low in text_lower
        ):
            hits += 1
    return hits / len(atomic_qwords)


def legacy_fts_query(text: str) -> tuple[str, set[str]]:
    """v0.6.0b1-compatible FTS5 query builder (no stopwords, no identifier expansion)."""
    words = QUERY_WORD_RE.findall(text.lower())
    words = [w for w in words if len(w) > 1]
    if not words:
        raise ValueError("query contains no searchable terms")
    escaped = [f'"{w.replace(chr(34), "")}"' for w in words]
    return " OR ".join(escaped), set(words)


def fts_query(text: str) -> tuple[str, set[str]]:
    phrases, _ = _extract_query_signals(text)
    words = QUERY_WORD_RE.findall(text.lower())
    words = [w for w in words if len(w) > 1]
    if not words:
        raise ValueError("query contains no searchable terms")
    filtered = [w for w in words if w not in QUERY_STOPWORDS]
    chosen = filtered or words
    expanded = [
        w for w in expand_identifiers(text).split()
        if len(w) > 1 and w not in QUERY_STOPWORDS
    ]
    terms: list[str] = []
    seen_terms: set[str] = set()
    for phrase in phrases:
        if phrase not in seen_terms:
            seen_terms.add(phrase)
            terms.append(phrase)
    for w in [*chosen, *expanded]:
        if w not in seen_terms:
            seen_terms.add(w)
            terms.append(w)
    escaped = [f'"{t.replace(chr(34), "")}"' for t in terms]
    return " OR ".join(escaped), set(chosen) | set(expanded)


def _record_graph_context(con: Any, record_id: str) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Return active contradictions and causal/dependency context for a record."""
    contradictions_by_id: dict[str, dict[str, str]] = {}
    for row in con.execute(
        """SELECT e.id, e.title, e.status, e.expires_at
           FROM relations r
           JOIN entries e ON e.id = CASE
               WHEN r.source_entry_id = ? THEN r.target_entry_id
               ELSE r.source_entry_id
           END
           WHERE r.relation_type = 'contradicts'
             AND (r.source_entry_id = ? OR r.target_entry_id = ?)
             AND e.status NOT IN ('superseded', 'deprecated')
           ORDER BY e.id""",
        (record_id, record_id, record_id),
    ).fetchall():
        if is_expired(row["expires_at"]):
            continue
        contradictions_by_id[str(row["id"])] = {
            "id": str(row["id"]),
            "title": str(row["title"]),
            "status": str(row["status"]),
        }

    related_context: list[dict[str, str]] = []
    for row in con.execute(
        """SELECT r.relation_type, e.id, e.title, e.expires_at
           FROM relations r
           JOIN entries e ON e.id = r.target_entry_id
           WHERE r.source_entry_id = ?
             AND r.relation_type IN ('caused_by', 'depends_on')
             AND e.status NOT IN ('superseded', 'deprecated')
           ORDER BY r.relation_type, e.id""",
        (record_id,),
    ).fetchall():
        if is_expired(row["expires_at"]):
            continue
        related_context.append({
            "relation": str(row["relation_type"]),
            "id": str(row["id"]),
            "title": str(row["title"]),
        })

    return list(contradictions_by_id.values()), related_context


def _expand_active_neighbors(
    con: Any,
    seeds: list[tuple[float, bool, Any]],
    seen_ids: set[str],
    status_clause: str,
    collection_clause: str,
    type_clause: str,
    importance_clause: str,
    topic_clause: str,
    filter_tail: tuple[Any, ...],
    exclude_expired: bool,
) -> list[tuple[float, bool, Any, dict[str, str]]]:
    """Return 1-hop active caused_by/depends_on neighbors scaled by GRAPH_EXPAND_DECAY."""
    neighbor_best: dict[str, tuple[float, bool, Any, dict[str, str]]] = {}
    for parent_score, _hard, parent_row in seeds:
        pid = str(parent_row["id"])
        out_neighbors = con.execute(
            f"""SELECT e.*, c.name AS collection_name, r.relation_type AS via_rel
                FROM relations r
                JOIN entries e ON e.id = r.target_entry_id
                JOIN collections c ON c.id = e.collection_id
                WHERE r.source_entry_id = ?
                  AND r.relation_type IN ('caused_by', 'depends_on')
                  {status_clause} {collection_clause} {type_clause}
                  {importance_clause} {topic_clause}""",
            (pid, *filter_tail),
        ).fetchall()
        in_neighbors = con.execute(
            f"""SELECT e.*, c.name AS collection_name, 'caused_by_reverse' AS via_rel
                FROM relations r
                JOIN entries e ON e.id = r.source_entry_id
                JOIN collections c ON c.id = e.collection_id
                WHERE r.target_entry_id = ?
                  AND r.relation_type = 'caused_by'
                  {status_clause} {collection_clause} {type_clause}
                  {importance_clause} {topic_clause}""",
            (pid, *filter_tail),
        ).fetchall()
        for n_row in [*out_neighbors, *in_neighbors]:
            nid = str(n_row["id"])
            if nid in seen_ids:
                continue
            if exclude_expired and is_expired(n_row["expires_at"]):
                continue
            n_score = parent_score * GRAPH_EXPAND_DECAY
            n_hard = (
                n_row["importance"] == "critical"
                or (n_row["risk"] == "critical" and n_row["durability"] == "invariant")
            )
            via = {"relation": str(n_row["via_rel"]), "from_id": pid}
            if nid not in neighbor_best or n_score > neighbor_best[nid][0]:
                neighbor_best[nid] = (n_score, n_hard, n_row, via)
    return list(neighbor_best.values())


def _search_filters_payload(
    history: bool, scope: str | None, collection: str | None,
    entry_type: str | None, topic: str | None,
    status: str | None, importance: str | None,
    min_score: float | None = None,
    min_coverage: float | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "history": history, "scope": scope, "collection": collection,
        "type": entry_type, "topic": topic, "status": status,
        "importance": importance,
    }
    if min_score is not None:
        payload["min_score"] = min_score
    if min_coverage is not None:
        payload["min_coverage"] = min_coverage
    return payload


def _render_empty_search(
    con: Any, root: Path, query: str, history: bool,
    scope: str | None, collection: str | None, entry_type: str | None,
    topic: str | None, status: str | None, importance: str | None,
    status_clause: str, collection_clause: str, type_clause: str,
    importance_clause: str, topic_clause: str, filter_params: tuple[Any, ...],
    exclude_expired: bool, json_output: bool, budget: int | None, log: bool,
    min_score: float | None = None, filtered_below_min_score: int = 0,
    min_coverage: float | None = None, filtered_below_min_coverage: int = 0,
) -> int:
    all_matching = con.execute(
        f"""SELECT e.id, e.expires_at FROM entries e
            JOIN collections c ON c.id=e.collection_id
            WHERE 1=1 {status_clause} {collection_clause} {type_clause}
            {importance_clause} {topic_clause}""",
        filter_params,
    ).fetchall()
    if exclude_expired:
        total = len({str(r["id"]) for r in all_matching if not is_expired(r["expires_at"])})
    else:
        total = len(all_matching)
    topic_base = f"""FROM topics t
        JOIN entry_topics et ON et.topic_id=t.id
        JOIN entries e ON e.id=et.entry_id
        JOIN collections c ON c.id=e.collection_id
        WHERE 1=1 {status_clause} {collection_clause} {type_clause}
        {importance_clause} {topic_clause}"""
    topics = [r["topic_key"] for r in con.execute(
        f"""SELECT t.topic_key, COUNT(DISTINCT et.entry_id) n {topic_base}
            GROUP BY t.topic_key ORDER BY n DESC, t.topic_key LIMIT 15""",
        filter_params,
    ).fetchall()]
    ntopics = con.execute(
        f"SELECT COUNT(DISTINCT t.topic_key) n {topic_base}", filter_params
    ).fetchone()["n"]
    event_id = new_event_id() if log else None
    truncated = False
    if json_output:
        payload: dict[str, Any] = {
            "query": query,
            "filters": _search_filters_payload(
                history, scope, collection, entry_type, topic, status, importance,
                min_score=min_score, min_coverage=min_coverage,
            ),
            "count": 0,
            "searched": total,
            "suggested_topics": topics,
            "results": [],
        }
        if min_score is not None:
            payload["filtered_below_min_score"] = filtered_below_min_score
        if min_coverage is not None:
            payload["filtered_below_min_coverage"] = filtered_below_min_coverage
        if event_id is not None:
            payload["event_id"] = event_id
        if budget is None:
            rendered = json.dumps(payload, ensure_ascii=False, indent=2)
        else:
            payload["budget"] = budget
            payload["truncated"] = False
            payload["budget_exceeded"] = False
            rendered = _finalize_budget_json(payload)
            if token_estimate(rendered) > budget:
                truncated = True
                kept_topics = list(topics)
                while kept_topics and token_estimate(rendered) > budget:
                    kept_topics.pop()
                    payload["suggested_topics"] = kept_topics
                    payload["truncated"] = True
                    rendered = _finalize_budget_json(payload)
                if token_estimate(rendered) > budget:
                    minimal_empty: dict[str, Any] = {
                        "query": query,
                        "count": 0,
                        "searched": total,
                        "results": [],
                        "budget": budget,
                        "truncated": True,
                        "budget_exceeded": False,
                        "notice": "Suggested topics omitted to stay within --budget.",
                    }
                    if min_score is not None:
                        minimal_empty["filtered_below_min_score"] = filtered_below_min_score
                    if min_coverage is not None:
                        minimal_empty["filtered_below_min_coverage"] = filtered_below_min_coverage
                    if event_id is not None:
                        minimal_empty["event_id"] = event_id
                    rendered = _finalize_budget_json(minimal_empty)
                    if token_estimate(rendered) > budget:
                        minimal_empty["budget_exceeded"] = True
                        rendered = _finalize_budget_json(minimal_empty)
        print(rendered)
    else:
        reasons: list[str] = []
        if min_score is not None and filtered_below_min_score > 0:
            reasons.append(f"{filtered_below_min_score} below min-score {min_score:g}")
        if min_coverage is not None and filtered_below_min_coverage > 0:
            reasons.append(f"{filtered_below_min_coverage} below min-coverage {min_coverage:g}")
        if reasons:
            header = f"No matching records ({', '.join(reasons)}). Searched {total} record(s)."
        else:
            header = f"No matching record. Searched {total} record(s)."
        lines = [header]
        if topics:
            more = f", +{ntopics - len(topics)} more" if ntopics > len(topics) else ""
            lines.append(f"Busiest topics: {', '.join(topics)}{more}")
            lines.append("If the answer should exist, retry using the archive's own terms.")
        rendered = "\n".join(lines)
        if budget is not None and token_estimate(rendered) > budget:
            truncated = True
            trimmed_topics = list(topics)
            while trimmed_topics:
                trimmed_topics.pop()
                candidate_lines = [header]
                if trimmed_topics:
                    candidate_lines.append(f"Busiest topics: {', '.join(trimmed_topics)}")
                candidate_lines.append(
                    f"[TRUNCATED: omitted remaining suggested topics to fit ~{budget} token budget]"
                )
                candidate = "\n".join(candidate_lines)
                if token_estimate(candidate) <= budget:
                    rendered = candidate
                    break
            else:
                minimal_text = (
                    f"{header}\n"
                    f"[TRUNCATED: omitted topics within ~{budget} token budget]"
                )
                if token_estimate(minimal_text) <= budget:
                    rendered = minimal_text
                else:
                    rendered = (
                        f"{header}\n"
                        f"[BUDGET EXCEEDED: budget ~{budget} tokens]"
                    )
        print(rendered)
    if log:
        log_retrieval(
            root, "search", query, [],
            event_id=event_id,
            output_tokens=token_estimate(rendered),
            budget=budget,
            truncated=truncated,
            partial=False,
        )
    return 0


def _render_search_text_item(
    idx: int, score: float, hard: bool, r: Any, via_graph: dict[str, str] | None,
    multi: bool, contradictions: list[dict[str, str]],
    related_context: list[dict[str, str]], max_summary_chars: int | None = 360,
) -> str:
    marker = " !" if hard else ""
    expired_tag = " | EXPIRED" if is_expired(r["expires_at"]) else ""
    via_tag = (
        f" [via {via_graph['relation']} {via_graph['from_id']}]"
        if via_graph is not None else ""
    )
    lines = [
        f"{idx}. [{r['importance'].upper()} | {r['status']}{expired_tag} | {r['evidence']}]"
        f"{marker} {r['title']}{via_tag}",
        f"   id: {r['id']}",
    ]
    location = f"{r['collection_name']}/{r['path']}" if multi else r["path"]
    lines.append(f"   path: {location}")
    lines.append(
        f"   scope={r['scope']} risk={r['risk']} durability={r['durability']} "
        f"~{r['token_estimate']} tokens score={score:.0f}"
    )
    for c_item in contradictions:
        lines.append(f"   WARNING: contradicts {c_item['id']} ({c_item['title']})")
    for rc in related_context[:3]:
        lines.append(f"   related: {rc['relation']} {rc['id']} ({rc['title']})")
    if max_summary_chars is None or max_summary_chars > 0:
        summary = " ".join(str(r["summary"]).split())
        if max_summary_chars is not None and len(summary) > max_summary_chars:
            summary, _ = _truncate_to_chars(summary, max_summary_chars)
        lines.append(f"   {summary}")
    return "\n".join(lines)


def search(root: Path, query: str, history: bool, limit: int, scope: str | None,
           collection: str | None, log: bool = True,
           entry_type: str | None = None, topic: str | None = None,
           json_output: bool = False, status: str | None = None,
           importance: str | None = None, expand: bool = False,
           budget: int | None = None, min_score: float | None = None,
           min_coverage: float | None = None,
           profile: str | None = None,
           strict_phrase: bool = False, links: bool = False) -> int:
    """Ranked search. `log=False` for internal callers.

    `links` adds the notes linked to the results after them. It never changes
    which records match, their order, or what fits in a budget.

    The retrieval log answers which records real work retrieves. `doctor` and
    `eval` issue hundreds of searches between them, and recording those would
    bury genuine traffic under tooling and make `oldhand usage` measure itself.
    """
    requested_profile = resolve_retrieval_profile(profile, default_if_unset=None)
    con = ensure_db(root, profile=requested_profile)
    resolved_profile = requested_profile or con.execute(
        "SELECT value FROM index_meta WHERE key='retrieval_profile'"
    ).fetchone()
    if not isinstance(resolved_profile, str):
        resolved_profile = str(resolved_profile["value"]) if resolved_profile else "default"
    is_legacy = resolved_profile == "legacy"
    try:
        warn_index_state(root, con)
        try:
            fq, qwords = legacy_fts_query(query) if is_legacy else fts_query(query)
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2

        params: list[Any] = [fq]
        if status:
            status_clause = "AND e.status = ?"
            params.append(status)
        else:
            status_clause = "" if history else "AND e.status NOT IN ('superseded','deprecated')"
        collection_clause = ""
        if collection:
            collection_clause = "AND c.name = ?"
            params.append(collection)
        type_clause = ""
        if entry_type:
            type_clause = "AND e.entry_type = ?"
            params.append(entry_type)
        importance_clause = ""
        if importance:
            importance_clause = "AND e.importance = ?"
            params.append(importance)
        topic_clause = ""
        if topic:
            topic_key = topic.lower().strip().replace(" ", "-")
            topic_clause = """AND EXISTS (
                SELECT 1 FROM entry_topics et_filter
                JOIN topics t_filter ON t_filter.id=et_filter.topic_id
                WHERE et_filter.entry_id=e.id AND lower(t_filter.topic_key)=lower(?)
            )"""
            params.append(topic_key)

        select = """SELECT e.*, c.name AS collection_name,
                           f.topics AS fts_topics, f.summary AS fts_summary,
                           f.body AS fts_body,
                           bm25(entry_fts, 0.0, 8.0, 6.0, 1.0, 3.0) AS bm
                    FROM entry_fts f
                    JOIN entries e ON e.id=f.entry_id
                    JOIN collections c ON c.id=e.collection_id
                    WHERE entry_fts MATCH ?"""

        # Pass 1: bounded relevance pool.
        relevance = con.execute(
            f"{select} {status_clause} {collection_clause} {type_clause} "
            f"{importance_clause} {topic_clause} "
            "ORDER BY bm25(entry_fts, 0.0, 8.0, 6.0, 1.0, 3.0) LIMIT ?",
            (*params, RELEVANCE_POOL),
        ).fetchall()

        # Pass 2: unbounded safety net. Critical records and critical invariants
        # that match the query are always candidates, whatever their bm25 rank.
        # Truncating the pool before this check meant the "always surfaces"
        # guarantee quietly stopped holding as the archive grew.
        safety = con.execute(
            f"""{select} {status_clause} {collection_clause} {type_clause}
                {importance_clause} {topic_clause}
                AND (e.importance='critical' OR (e.risk='critical' AND e.durability='invariant'))""",
            tuple(params),
        ).fetchall()

        # Every candidate row, not one per record. A record indexed both whole
        # and by section contributes several rows here and they do not score
        # alike, so the choice between them is deferred until after scoring.
        # Duplicates are harmless: the collapse below keeps the best.
        rows = [*relevance, *safety]
        exclude_expired = not history and not status
        if exclude_expired:
            rows = [r for r in rows if not is_expired(r["expires_at"])]
        if strict_phrase:
            strict_phrases = _extract_strict_phrases(query)
            rows = [r for r in rows if _row_matches_strict_phrases(r, strict_phrases)]

        if not rows:
            return _render_empty_search(
                con, root, query, history, scope, collection,
                entry_type, topic, status, importance,
                status_clause, collection_clause, type_clause,
                importance_clause, topic_clause, tuple(params[1:]),
                exclude_expired, json_output, budget, log,
                min_score=min_score, min_coverage=min_coverage,
            )

        # Saturation transform over raw BM25 strength (-bm25 > 0) paired with
        # query-term coordination and bounded exact phrase/identifier match boost
        # so multi-term relevance stays bounded within [0, TEXT_WEIGHT].
        phrases, exact_idents = _extract_query_signals(query)
        ident_set = set(exact_idents)
        atomic_qwords = {w for w in qwords if w not in ident_set} or set(qwords)
        ranked_with_cov: list[tuple[float, bool, Any, float]] = []
        if is_legacy:
            # v0.6.0b1 min-max normalization over raw bm25 strengths without
            # saturation, coordination penalty, or exact-match boost.
            strengths = [-float(r["bm"]) for r in rows]
            lo, hi = min(strengths), max(strengths)
            span = hi - lo
            for row, strength in zip(rows, strengths):
                text_score = TEXT_WEIGHT if span <= 0 else TEXT_WEIGHT * (strength - lo) / span
                topics = {x.lower() for x in str(row["fts_topics"]).split()}
                from_section = SECTION_MARKER in topics
                topics.discard(SECTION_MARKER)
                coverage = (
                    _row_term_coverage(row, atomic_qwords, from_section)
                    if min_coverage is not None
                    else 1.0
                )
                topic_bonus = min(TOPIC_BOOST_CAP, len(qwords & topics) * TOPIC_BOOST_PER_HIT)
                score = (
                    text_score
                    + topic_bonus
                    + IMPORTANCE_BOOST[row["importance"]]
                    + RISK_BOOST[row["risk"]]
                    + DURABILITY_BOOST[row["durability"]]
                    + STATUS_BOOST[row["status"]]
                    + EVIDENCE_BOOST[row["evidence"]]
                )
                if scope and row["scope"] == scope:
                    score += SCOPE_MATCH_BOOST
                if from_section:
                    score -= SECTION_PENALTY
                hard = (
                    row["importance"] == "critical"
                    or (row["risk"] == "critical" and row["durability"] == "invariant")
                )
                ranked_with_cov.append((score, hard, row, coverage))
        else:
            strengths = [max(0.0, -float(r["bm"])) for r in rows]
            lo, hi = min(strengths), max(strengths)
            span = hi - lo
            for row, strength in zip(rows, strengths):
                minmax_score = (
                    TEXT_WEIGHT
                    if span <= 0
                    else TEXT_WEIGHT * (strength - lo) / span
                )
                sat_score = (
                    TEXT_WEIGHT * (strength / (strength + BM25_SATURATION_K))
                    if strength > 0
                    else 0.0
                )
                raw_text_score = (
                    BM25_MINMAX_BLEND * minmax_score
                    + (1.0 - BM25_MINMAX_BLEND) * sat_score
                )
                topics = {x.lower() for x in str(row["fts_topics"]).split()}
                from_section = SECTION_MARKER in topics
                topics.discard(SECTION_MARKER)
                coverage = _row_term_coverage(row, atomic_qwords, from_section)
                coord = QUERY_COORD_FLOOR + (1.0 - QUERY_COORD_FLOOR) * coverage
                text_score = raw_text_score * coord
                if phrases or exact_idents:
                    if from_section:
                        haystack = f"{row['fts_summary']}\n{row['fts_body']}".lower()
                    else:
                        haystack = f"{row['title']}\n{row['summary']}\n{row['body']}".lower()
                    exact_hits = sum(1 for p in phrases if p in haystack) + sum(
                        1 for ident in exact_idents if ident in haystack
                    )
                    if exact_hits:
                        text_score = min(TEXT_WEIGHT, text_score + EXACT_MATCH_BOOST)
                topic_bonus = min(TOPIC_BOOST_CAP, len(qwords & topics) * TOPIC_BOOST_PER_HIT)
                score = (
                    text_score
                    + topic_bonus
                    + IMPORTANCE_BOOST[row["importance"]]
                    + RISK_BOOST[row["risk"]]
                    + DURABILITY_BOOST[row["durability"]]
                    + STATUS_BOOST[row["status"]]
                    + EVIDENCE_BOOST[row["evidence"]]
                )
                if scope and row["scope"] == scope:
                    score += SCOPE_MATCH_BOOST
                if from_section:
                    score -= SECTION_PENALTY

                # A caution marker for display only. It no longer reorders results:
                # a critical record has to earn its rank on relevance plus weight,
                # instead of pre-empting every better match in the list.
                hard = (
                    row["importance"] == "critical"
                    or (row["risk"] == "critical" and row["durability"] == "invariant")
                )
                ranked_with_cov.append((score, hard, row, coverage))

        # Collapse to one entry per record only now that scores exist. A record
        # can be indexed both whole and by section, and those two rows do not
        # score alike: the section row pays SECTION_PENALTY. Choosing the
        # survivor by bm25 alone discarded the whole-record row whenever a
        # section merely tied it, and the record then paid a penalty it had not
        # earned. On tied bm25 values that choice came down to SQLite row
        # order, so a record could fall out of the results on a coin flip.
        best: dict[str, tuple[float, bool, Any, float]] = {}
        for item in ranked_with_cov:
            rid = str(item[2]["id"])
            if rid not in best or item[0] > best[rid][0]:
                best[rid] = item
        collapsed = sorted(best.values(), key=lambda x: (-x[0], x[2]["title"].lower()))
        coverage_by_id = {str(item[2]["id"]): item[3] for item in collapsed}
        ranked = [(item[0], item[1], item[2]) for item in collapsed]

        filtered_below_min_score = 0
        filtered_below_min_coverage = 0
        if min_score is not None:
            filtered_below_min_score = sum(1 for item in ranked if item[0] < min_score)
            ranked = [item for item in ranked if item[0] >= min_score]
        if min_coverage is not None:
            filtered_below_min_coverage = sum(
                1 for item in ranked if coverage_by_id[str(item[2]["id"])] < min_coverage
            )
            ranked = [
                item for item in ranked if coverage_by_id[str(item[2]["id"])] >= min_coverage
            ]
        if (min_score is not None or min_coverage is not None) and not ranked:
            return _render_empty_search(
                con, root, query, history, scope, collection,
                entry_type, topic, status, importance,
                status_clause, collection_clause, type_clause,
                importance_clause, topic_clause, tuple(params[1:]),
                exclude_expired, json_output, budget, log,
                min_score=min_score,
                filtered_below_min_score=filtered_below_min_score,
                min_coverage=min_coverage,
                filtered_below_min_coverage=filtered_below_min_coverage,
            )

        expanded_entries: list[tuple[float, bool, Any, dict[str, str] | None]] = [
            (score, hard, r, None) for score, hard, r in ranked
        ]
        if expand and ranked:
            seen_ids = {str(r["id"]) for _, _, r in ranked}
            expanded_entries.extend(
                _expand_active_neighbors(
                    con, ranked[:limit], seen_ids,
                    status_clause, collection_clause, type_clause,
                    importance_clause, topic_clause,
                    tuple(params[1:]), exclude_expired,
                )
            )
            expanded_entries.sort(key=lambda x: (-x[0], x[2]["title"].lower()))

        final_ranked = expanded_entries[:limit]

        multi = con.execute("SELECT COUNT(*) c FROM collections").fetchone()["c"] > 1
        event_id = new_event_id() if log else None
        truncated = False
        included_ids: list[str] = []
        shown_links: list[dict[str, str]] = []

        if json_output:
            all_results = []
            for score, hard, r, via_graph in final_ranked:
                topics = [row["display_name"] for row in con.execute(
                    """SELECT t.display_name FROM topics t
                       JOIN entry_topics et ON et.topic_id=t.id
                       WHERE et.entry_id=? ORDER BY t.display_name COLLATE NOCASE""",
                    (r["id"],),
                ).fetchall()]
                contradictions, related_context = _record_graph_context(con, str(r["id"]))
                location = f"{r['collection_name']}/{r['path']}" if multi else r["path"]
                entry_payload = {
                    "id": r["id"], "title": r["title"], "type": r["entry_type"],
                    "status": r["status"], "importance": r["importance"],
                    "scope": r["scope"], "risk": r["risk"],
                    "durability": r["durability"], "evidence": r["evidence"],
                    "expired": bool(is_expired(r["expires_at"])),
                    "topics": topics, "collection": r["collection_name"],
                    "path": location, "token_estimate": r["token_estimate"],
                    "score": round(score, 2),
                    "coverage": round(coverage_by_id.get(str(r["id"]), 0.0), 3),
                    "critical": hard,
                    "contradictions": contradictions,
                    "related_context": related_context,
                    "summary": " ".join(str(r["summary"]).split()),
                }
                if via_graph is not None:
                    entry_payload["via_graph"] = via_graph
                all_results.append(entry_payload)

            filters_payload = _search_filters_payload(
                history, scope, collection, entry_type, topic, status, importance,
                min_score=min_score, min_coverage=min_coverage,
            )
            if budget is None:
                payload = {
                    "query": query,
                    "filters": filters_payload,
                    "count": len(all_results),
                    "results": all_results,
                }
                if min_score is not None:
                    payload["filtered_below_min_score"] = filtered_below_min_score
                if min_coverage is not None:
                    payload["filtered_below_min_coverage"] = filtered_below_min_coverage
                if event_id is not None:
                    payload["event_id"] = event_id
                rendered = json.dumps(payload, ensure_ascii=False, indent=2)
                included_ids = [str(item["id"]) for item in all_results]
                if links:
                    shown_links = linked_notes(con, included_ids, collection=collection)
                    payload["linked_notes"] = shown_links
                    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
            else:
                kept: list[dict[str, Any]] = []
                for idx in range(len(all_results), 0, -1):
                    cand_items = all_results[:idx]
                    omitted = len(all_results) - len(cand_items)
                    cand_payload: dict[str, Any] = {
                        "query": query,
                        "filters": filters_payload,
                        "count": len(cand_items),
                        "budget": budget,
                        "truncated": omitted > 0,
                        "budget_exceeded": False,
                        "omitted_results": omitted,
                        "results": cand_items,
                    }
                    if min_score is not None:
                        cand_payload["filtered_below_min_score"] = filtered_below_min_score
                    if min_coverage is not None:
                        cand_payload["filtered_below_min_coverage"] = filtered_below_min_coverage
                    if event_id is not None:
                        cand_payload["event_id"] = event_id
                    cand_rendered = _finalize_budget_json(cand_payload)
                    if token_estimate(cand_rendered) <= budget:
                        kept = cand_items
                        truncated = omitted > 0
                        rendered = cand_rendered
                        break
                else:
                    # Try fitting the top result with a clipped summary.
                    first_clipped = dict(all_results[0])
                    full_sum = str(first_clipped["summary"])
                    fitted_summary = False
                    for sum_len in (200, 120, 60, 0):
                        if sum_len == 0:
                            first_clipped["summary"] = ""
                        else:
                            first_clipped["summary"], _ = _truncate_to_chars(full_sum, sum_len)
                        first_clipped["summary_truncated"] = True
                        omitted = len(all_results) - 1
                        cand_payload = {
                            "query": query,
                            "filters": filters_payload,
                            "count": 1,
                            "budget": budget,
                            "truncated": True,
                            "budget_exceeded": False,
                            "omitted_results": omitted,
                            "results": [first_clipped],
                        }
                        if event_id is not None:
                            cand_payload["event_id"] = event_id
                        cand_rendered = _finalize_budget_json(cand_payload)
                        if token_estimate(cand_rendered) <= budget:
                            kept = [first_clipped]
                            truncated = True
                            rendered = cand_rendered
                            fitted_summary = True
                            break
                    if not fitted_summary:
                        truncated = True
                        minimal_search: dict[str, Any] = {
                            "query": query,
                            "count": 0,
                            "budget": budget,
                            "truncated": True,
                            "budget_exceeded": True,
                            "omitted_results": len(all_results),
                            "top_match_id": all_results[0]["id"],
                            "notice": "Output budget too small to include results; raise --budget or narrow query.",
                            "results": [],
                        }
                        if event_id is not None:
                            minimal_search["event_id"] = event_id
                        rendered = _finalize_budget_json(minimal_search)
                included_ids = [str(item["id"]) for item in kept]
                if links and included_ids and not truncated:
                    fitted = json.loads(rendered)
                    found = linked_notes(con, included_ids, collection=collection)
                    fitted["linked_notes"] = found
                    with_links = _finalize_budget_json(fitted)
                    if token_estimate(with_links) <= budget:
                        rendered, shown_links = with_links, found
            print(rendered)
        else:
            rendered_blocks: list[str] = []
            for i, (score, hard, r, via_graph) in enumerate(final_ranked, 1):
                contradictions, related_context = _record_graph_context(con, str(r["id"]))
                rendered_blocks.append(
                    _render_search_text_item(
                        i, score, hard, r, via_graph, multi,
                        contradictions, related_context, max_summary_chars=360,
                    )
                )

            if budget is None:
                rendered = "\n\n".join(rendered_blocks) + "\n"
                included_ids = [str(r["id"]) for _, _, r, _ in final_ranked]
                found = linked_notes(con, included_ids, collection=collection) if links else []
                if found:
                    rendered += f"\n{render_linked(found, included_ids)}\n"
                    shown_links = found
                print(rendered)
            else:
                kept_indices: list[int] = []
                chosen_text = ""
                for count in range(len(rendered_blocks), 0, -1):
                    omitted = len(rendered_blocks) - count
                    body_text = "\n\n".join(rendered_blocks[:count])
                    if omitted > 0:
                        footer = (
                            f"\n\n[TRUNCATED: showed {count} of {len(rendered_blocks)} "
                            f"match(es) within ~{budget} token budget; omit --budget or raise it]"
                        )
                        cand_text = body_text + footer
                    else:
                        cand_text = body_text
                    if token_estimate(cand_text) <= budget:
                        kept_indices = list(range(count))
                        truncated = omitted > 0
                        chosen_text = cand_text
                        break
                else:
                    # Try top result with shorter/omitted summary before failing budget.
                    score, hard, first_r, via_graph = final_ranked[0]
                    c_items, rc_items = _record_graph_context(con, str(first_r["id"]))
                    omitted = len(rendered_blocks) - 1
                    fitted_text = False
                    for sum_len in (160, 80, 0):
                        short_block = _render_search_text_item(
                            1, score, hard, first_r, via_graph, multi,
                            c_items, rc_items, max_summary_chars=sum_len,
                        )
                        footer = (
                            f"\n\n[TRUNCATED: summary clipped, showed 1 of {len(rendered_blocks)} "
                            f"match(es) within ~{budget} token budget]"
                        )
                        cand_text = short_block + footer
                        if token_estimate(cand_text) <= budget:
                            kept_indices = [0]
                            truncated = True
                            chosen_text = cand_text
                            fitted_text = True
                            break
                    if not fitted_text:
                        truncated = True
                        chosen_text = (
                            f"[BUDGET EXCEEDED: budget ~{budget} tokens is too small; "
                            f"top match id: {first_r['id']} ({len(rendered_blocks)} omitted)]"
                        )
                rendered = chosen_text
                included_ids = [str(final_ranked[idx][2]["id"]) for idx in kept_indices]
                found = (linked_notes(con, included_ids, collection=collection)
                         if links and included_ids and not truncated else [])
                while found:
                    with_links = f"{rendered}\n\n{render_linked(found, included_ids)}"
                    if token_estimate(with_links) <= budget:
                        rendered, shown_links = with_links, found
                        break
                    found.pop()
                print(rendered)
        if log:
            log_retrieval(
                root, "search", query, included_ids,
                linked=[link["id"] for link in shown_links],
                event_id=event_id,
                output_tokens=token_estimate(rendered),
                budget=budget,
                truncated=truncated,
                partial=False,
            )
        return 0
    finally:
        con.close()


def explore_context(root: Path, query: str, workers: int,
                    history_branches: int = 1, per_branch: int = 5,
                    json_output: bool = False) -> int:
    """Build parallel context without forcing directional history on every branch."""
    if history_branches < 0 or history_branches > workers:
        print("history branches must be between zero and workers", file=sys.stderr)
        return 2
    from contextlib import redirect_stdout
    from io import StringIO

    buffer = StringIO()
    with redirect_stdout(buffer):
        rc = search(root, query, history=False,
                    limit=max(50, workers * per_branch), scope=None,
                    collection=None, log=False, json_output=True)
    if rc != 0:
        return rc
    payload = json.loads(buffer.getvalue())
    results = payload["results"]
    guardrails = [item for item in results if (
        (item["type"] == "constraint" and item["importance"] == "critical")
        or (item["risk"] == "critical" and item["durability"] == "invariant")
    )]
    guardrail_ids = {item["id"] for item in guardrails}
    directional = [item for item in results if item["id"] not in guardrail_ids]
    branches = []
    for index in range(workers):
        guided = index < history_branches
        branches.append({
            "worker": index + 1,
            "mode": "history-guided" if guided else "independent",
            "shared_guardrail_ids": [item["id"] for item in guardrails],
            "records": directional[:per_branch] if guided else [],
        })
    context = {
        "query": query, "workers": workers,
        "history_branches": history_branches,
        "shared_guardrails": guardrails,
        "branches": branches,
        "principle": "Guardrails are shared; directional history is isolated to selected branches.",
    }
    if json_output:
        print(json.dumps(context, ensure_ascii=False, indent=2))
    else:
        print(f"Exploration context for {workers} worker(s)")
        print("Shared guardrails: " +
              (", ".join(item["id"] for item in guardrails) or "none"))
        for branch in branches:
            ids = ", ".join(item["id"] for item in branch["records"]) or "none"
            print(f"- worker {branch['worker']} [{branch['mode']}]: {ids}")
    return 0


_GENERIC_BASENAMES = frozenset({
    "index.py", "main.py", "utils.py", "__init__.py", "readme.md",
    "index.ts", "index.js", "main.ts", "main.js", "config.py", "config.json",
})

_GENERIC_PATH_TOKENS = frozenset({
    "src", "lib", "app", "tests", "test", "docs", "utils", "index", "main",
    "init", "config", "py", "ts", "js", "tsx", "jsx", "md", "json", "yaml",
    "yml", "txt", "toml", "sql", "sh",
})


def _normalize_context_path(root: Path, raw: str) -> str:
    candidate = raw.strip().replace("\\", "/")
    while "//" in candidate:
        candidate = candidate.replace("//", "/")
    if candidate.startswith("./"):
        candidate = candidate[2:]
    p = Path(candidate)
    if p.is_absolute():
        try:
            candidate = p.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            candidate = p.name
    return candidate.strip("/")


def _git_changed_files(root: Path) -> list[str]:
    try:
        res = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain", "-uall"],
            capture_output=True, text=True, encoding="utf-8", check=False, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if res.returncode != 0:
        return []
    out: list[str] = []
    for line in res.stdout.splitlines():
        if len(line) < 4:
            continue
        path_part = line[3:].strip()
        if " -> " in path_part:
            path_part = path_part.split(" -> ", 1)[1].strip()
        if path_part.startswith('"') and path_part.endswith('"'):
            path_part = path_part[1:-1]
        if not path_part or path_part.endswith("/"):
            continue
        if path_part.startswith((".oldhand/", "metrics/")):
            continue
        out.append(path_part)
    return out


def _collect_context_matches(
    root: Path,
    files: list[str] | None = None,
    git_diff: bool = False,
    limit: int = 5,
    collection: str | None = None,
    expand: bool = False,
    warn: bool = True,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Collect active records relevant to specified or git-changed files."""
    raw_files = list(files or [])
    if git_diff:
        raw_files.extend(_git_changed_files(root))

    target_files: list[str] = []
    seen_paths: set[str] = set()
    for item in raw_files:
        norm = _normalize_context_path(root, item)
        if norm and norm not in seen_paths:
            seen_paths.add(norm)
            target_files.append(norm)

    if not target_files:
        return [], []

    con = ensure_db(root)
    try:
        if warn:
            warn_index_state(root, con)
        status_clause = "AND e.status NOT IN ('superseded','deprecated')"
        collection_clause = "AND c.name = ?" if collection else ""
        filter_params: tuple[Any, ...] = (collection,) if collection else ()

        active_rows = con.execute(
            f"""SELECT e.*, c.name AS collection_name
                FROM entries e
                JOIN collections c ON c.id = e.collection_id
                WHERE 1=1 {status_clause} {collection_clause}""",
            filter_params,
        ).fetchall()
        active_by_id = {
            str(row["id"]): row for row in active_rows
            if not is_expired(row["expires_at"])
        }
        if not active_by_id:
            return target_files, []

        anchors_by_id: dict[str, list[str]] = {}
        for row in con.execute("SELECT entry_id, anchor_path FROM entry_anchors").fetchall():
            eid = str(row["entry_id"])
            if eid in active_by_id:
                anchors_by_id.setdefault(eid, []).append(str(row["anchor_path"]))

        lexical_scores: dict[str, float] = {}
        path_tokens: list[str] = []
        seen_tok: set[str] = set()
        for fpath in target_files:
            for part in re.findall(r"[A-Za-z0-9]+", fpath.lower()):
                if len(part) > 2 and part not in _GENERIC_PATH_TOKENS and part not in QUERY_STOPWORDS:
                    if part not in seen_tok:
                        seen_tok.add(part)
                        path_tokens.append(part)
        if path_tokens:
            fq = " OR ".join(f'"{t}"' for t in path_tokens)
            fts_rows = con.execute(
                f"""SELECT e.id, bm25(entry_fts, 0.0, 8.0, 6.0, 1.0, 3.0) AS bm
                    FROM entry_fts f
                    JOIN entries e ON e.id = f.entry_id
                    JOIN collections c ON c.id = e.collection_id
                    WHERE entry_fts MATCH ? {status_clause} {collection_clause}
                    ORDER BY bm25(entry_fts, 0.0, 8.0, 6.0, 1.0, 3.0) LIMIT ?""",
                (fq, *filter_params, RELEVANCE_POOL),
            ).fetchall()
            for frow in fts_rows:
                eid = str(frow["id"])
                if eid not in active_by_id:
                    continue
                strength = max(0.0, -float(frow["bm"]))
                lscore = (
                    TEXT_WEIGHT * (strength / (strength + BM25_SATURATION_K))
                    if strength > 0 else 0.0
                )
                if eid not in lexical_scores or lscore > lexical_scores[eid]:
                    lexical_scores[eid] = lscore

        scored: list[tuple[float, bool, Any, list[str], dict[str, str] | None]] = []
        for eid, row in active_by_id.items():
            reasons: list[str] = []
            anchor_hits = 0
            rec_anchors = anchors_by_id.get(eid, [])
            for tf in target_files:
                tf_low = tf.lower()
                if any(
                    a.lower() == tf_low
                    or a.lower().endswith("/" + tf_low)
                    or tf_low.endswith("/" + a.lower())
                    for a in rec_anchors
                ):
                    anchor_hits += 1
            anchor_bonus = min(75.0, anchor_hits * 50.0)
            if anchor_hits:
                reasons.append("anchor")

            haystack = f"{row['summary']}\n{row['body']}".lower()
            mention_hit = False
            for tf in target_files:
                tf_low = tf.lower()
                base = PurePosixPath(tf_low).name
                if tf_low in haystack or (
                    len(base) >= 5 and base not in _GENERIC_BASENAMES and base in haystack
                ):
                    mention_hit = True
                    break
            mention_bonus = 25.0 if mention_hit else 0.0
            if mention_hit:
                reasons.append("mention")

            lex_bonus = lexical_scores.get(eid, 0.0)
            if lex_bonus > 0:
                reasons.append("lexical")

            if not reasons:
                continue

            total_score = (
                anchor_bonus + mention_bonus + lex_bonus
                + IMPORTANCE_BOOST[row["importance"]]
                + RISK_BOOST[row["risk"]]
                + DURABILITY_BOOST[row["durability"]]
                + STATUS_BOOST[row["status"]]
                + EVIDENCE_BOOST[row["evidence"]]
            )
            hard = (
                row["importance"] == "critical"
                or (row["risk"] == "critical" and row["durability"] == "invariant")
            )
            scored.append((total_score, hard, row, reasons, None))

        scored.sort(key=lambda x: (-x[0], x[2]["title"].lower()))
        if expand and scored:
            seen_ids = {str(item[2]["id"]) for item in scored}
            seed_items = [(item[0], item[1], item[2]) for item in scored[:limit]]
            for n_score, n_hard, n_row, via in _expand_active_neighbors(
                con, seed_items, seen_ids,
                status_clause, collection_clause, "", "", "",
                filter_params, True,
            ):
                scored.append((n_score, n_hard, n_row, ["graph"], via))
            scored.sort(key=lambda x: (-x[0], x[2]["title"].lower()))

        final = scored[:limit]
        multi = con.execute("SELECT COUNT(*) c FROM collections").fetchone()["c"] > 1
        results: list[dict[str, Any]] = []
        for score, hard, r, reasons, via_graph in final:
            topics = [row["display_name"] for row in con.execute(
                """SELECT t.display_name FROM topics t
                   JOIN entry_topics et ON et.topic_id=t.id
                   WHERE et.entry_id=? ORDER BY t.display_name COLLATE NOCASE""",
                (r["id"],),
            ).fetchall()]
            contradictions, related_context = _record_graph_context(con, str(r["id"]))
            location = f"{r['collection_name']}/{r['path']}" if multi else r["path"]
            item: dict[str, Any] = {
                "id": r["id"], "title": r["title"], "type": r["entry_type"],
                "status": r["status"], "importance": r["importance"],
                "scope": r["scope"], "risk": r["risk"],
                "durability": r["durability"], "evidence": r["evidence"],
                "anchors": anchors_by_id.get(str(r["id"]), []),
                "match_reasons": reasons,
                "topics": topics, "collection": r["collection_name"],
                "path": location, "token_estimate": r["token_estimate"],
                "score": round(score, 2), "critical": hard,
                "contradictions": contradictions,
                "related_context": related_context,
                "summary": " ".join(str(r["summary"]).split()),
            }
            if via_graph is not None:
                item["via_graph"] = via_graph
            results.append(item)
        return target_files, results
    finally:
        con.close()


def top_critical_invariants(
    root: Path,
    limit: int = 2,
    exclude_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Return current, non-expired critical or high-risk invariant records.

    These are injected as standing rules at session start, so only records
    whose status is `current` qualify: historical, resolved, superseded and
    deprecated records stay searchable but are never presented as rules.
    """
    if limit <= 0:
        return []
    skip = exclude_ids or set()
    con = ensure_db(root)
    try:
        rows = con.execute(
            """SELECT e.id, e.title, e.importance, e.risk, e.durability, e.status,
                      e.expires_at, e.summary, e.path, c.name AS collection_name
               FROM entries e
               JOIN collections c ON c.id = e.collection_id
               WHERE e.status = 'current'
                 AND (
                     e.importance = 'critical'
                     OR (e.risk IN ('critical', 'high') AND e.durability = 'invariant')
                 )
               ORDER BY
                 CASE e.importance WHEN 'critical' THEN 0 WHEN 'high' THEN 1 ELSE 2 END,
                 CASE e.risk WHEN 'critical' THEN 0 WHEN 'high' THEN 1 ELSE 2 END,
                 e.title COLLATE NOCASE"""
        ).fetchall()
        multi = con.execute("SELECT COUNT(*) c FROM collections").fetchone()["c"] > 1
        out: list[dict[str, Any]] = []
        for row in rows:
            eid = str(row["id"])
            if eid in skip or is_expired(row["expires_at"]):
                continue
            location = f"{row['collection_name']}/{row['path']}" if multi else str(row["path"])
            out.append({
                "id": eid,
                "title": str(row["title"]),
                "importance": str(row["importance"]),
                "risk": str(row["risk"]),
                "durability": str(row["durability"]),
                "status": str(row["status"]),
                "path": location,
                "summary": " ".join(str(row["summary"]).split()),
            })
            if len(out) >= limit:
                break
        return out
    finally:
        con.close()


def context_for_files(root: Path, files: list[str] | None = None,
                      git_diff: bool = False, limit: int = 5,
                      collection: str | None = None, expand: bool = False,
                      json_output: bool = False) -> int:
    """Proactively retrieve active records relevant to edited or specified files.

    Does not log to `.oldhand/retrieval.jsonl`, which tracks explicit `search`
    and `show` events for `oldhand usage` and `metrics`.
    """
    raw_files = list(files or [])
    if not raw_files and not git_diff:
        print("Provide --files and/or --git-diff.", file=sys.stderr)
        return 2

    target_files, results = _collect_context_matches(
        root,
        files=raw_files,
        git_diff=git_diff,
        limit=limit,
        collection=collection,
        expand=expand,
        warn=True,
    )
    if not target_files:
        if json_output:
            print(json.dumps({
                "files": [], "collection": collection, "count": 0, "results": [],
            }, ensure_ascii=False, indent=2))
        else:
            print("No changed or specified files to match.")
        return 0

    if json_output:
        print(json.dumps({
            "files": target_files, "collection": collection,
            "count": len(results), "results": results,
        }, ensure_ascii=False, indent=2))
    else:
        if not results:
            print(f"No matching context records for {', '.join(target_files)}.")
        for i, item in enumerate(results, 1):
            marker = " !" if item["critical"] else ""
            via_graph = item.get("via_graph")
            via_tag = (
                f" [via {via_graph['relation']} {via_graph['from_id']}]"
                if via_graph is not None else ""
            )
            reasons = ",".join(item["match_reasons"])
            print(
                f"{i}. [{item['importance'].upper()} | {item['status']} | {reasons}]"
                f"{marker} {item['title']}{via_tag}"
            )
            print(f"   id: {item['id']}")
            print(f"   path: {item['path']}")
            for c_item in item["contradictions"]:
                print(f"   WARNING: contradicts {c_item['id']} ({c_item['title']})")
            for rc in item["related_context"][:3]:
                print(f"   related: {rc['relation']} {rc['id']} ({rc['title']})")
            summary = item["summary"]
            if len(summary) > 360:
                summary = summary[:357] + "..."
            print(f"   {summary}")
            print()
    return 0


def _render_show_section_text(row: Any, section: str, matches: list[dict[str, str]]) -> str:
    lines = [
        f"# {row['title']} ({row['id']})",
        (
            f"[PARTIAL EXCERPT: section '{section}'; other sections omitted — "
            f"run `oldhand show {row['id']}` for full record]"
        ),
        f"Summary: {' '.join(str(row['summary']).split())}",
    ]
    for item in matches:
        lines.append("")
        lines.append(f"Ancestry: {item['path']}")
        lines.append(item["content"])
    return "\n".join(lines)


def _fit_show_json_budget(
    base_payload: dict[str, Any],
    *,
    budget: int,
    minimal_payload: dict[str, Any],
    partial: bool,
) -> tuple[str, bool]:
    """Fit `show --json` output into `budget`, preserving valid JSON and identity."""
    base_payload["budget"] = budget
    base_payload["truncated"] = False
    base_payload["budget_exceeded"] = False
    full_rendered = _finalize_budget_json(dict(base_payload))
    if token_estimate(full_rendered) <= budget:
        return full_rendered, False

    candidate = dict(base_payload)
    candidate["truncated"] = True

    if partial:
        matches = [dict(m) for m in candidate.get("matches") or []]
        while len(matches) > 1:
            matches.pop()
            candidate["matches"] = matches
            candidate["omitted_matches"] = len(base_payload.get("matches") or []) - len(matches)
            rendered = _finalize_budget_json(dict(candidate))
            if token_estimate(rendered) <= budget:
                return rendered, True
        if matches:
            orig_content = str(matches[0].get("content", ""))
            for max_len in (800, 400, 160, 60, 0):
                clipped, _ = _truncate_to_chars(orig_content, max_len) if max_len else ("", True)
                matches[0]["content"] = clipped
                matches[0]["content_truncated"] = True
                candidate["matches"] = matches
                rendered = _finalize_budget_json(dict(candidate))
                if token_estimate(rendered) <= budget:
                    return rendered, True
    else:
        orig_body = str(candidate.get("body", ""))
        for max_len in (1600, 800, 400, 160, 60, 0):
            clipped, _ = _truncate_to_chars(orig_body, max_len) if max_len else ("", True)
            candidate["body"] = clipped
            candidate["body_truncated"] = True
            rendered = _finalize_budget_json(dict(candidate))
            if token_estimate(rendered) <= budget:
                return rendered, True
        orig_summary = str(candidate.get("summary", ""))
        for max_len in (160, 60, 0):
            clipped, _ = _truncate_to_chars(orig_summary, max_len) if max_len else ("", True)
            candidate["summary"] = clipped
            candidate["summary_truncated"] = True
            rendered = _finalize_budget_json(dict(candidate))
            if token_estimate(rendered) <= budget:
                return rendered, True

    minimal = dict(minimal_payload)
    minimal["budget"] = budget
    minimal["truncated"] = True
    minimal["budget_exceeded"] = False
    rendered = _finalize_budget_json(dict(minimal))
    if token_estimate(rendered) <= budget:
        return rendered, True
    minimal["budget_exceeded"] = True
    return _finalize_budget_json(minimal), True


def show(root: Path, rid: str, json_output: bool = False,
         section: str | None = None, budget: int | None = None) -> int:
    con = ensure_db(root)
    try:
        warn_index_state(root, con)
        row = con.execute(
            """SELECT e.*, c.name AS collection_name, c.root_path FROM entries e
               JOIN collections c ON c.id=e.collection_id WHERE e.id=?""",
            (rid,),
        ).fetchone()
        if not row:
            print(f"Unknown record id: {rid}", file=sys.stderr)
            return 1

        from_event_id = find_recent_search_event(root, rid)
        event_id = new_event_id()
        truncated = False
        is_partial = section is not None

        if section is not None:
            matches, available = extract_sections(str(row["body"]), section)
            if not matches:
                avail_text = ", ".join(available) if available else "none"
                print(
                    f"No section matching '{section}' in '{rid}'. "
                    f"Available sections: {avail_text}",
                    file=sys.stderr,
                )
                return 1
            excerpt_tokens = token_estimate("\n\n".join(m["content"] for m in matches))
            if json_output:
                topics = [item["display_name"] for item in con.execute(
                    """SELECT t.display_name FROM topics t
                       JOIN entry_topics et ON et.topic_id=t.id
                       WHERE et.entry_id=? ORDER BY t.display_name COLLATE NOCASE""",
                    (rid,),
                ).fetchall()]
                anchors = [item["anchor_path"] for item in con.execute(
                    "SELECT anchor_path FROM entry_anchors WHERE entry_id=? ORDER BY anchor_path",
                    (rid,),
                ).fetchall()]
                payload: dict[str, Any] = {
                    "schema_version": row["schema_version"], "id": row["id"],
                    "title": row["title"], "type": row["entry_type"],
                    "status": row["status"], "importance": row["importance"],
                    "scope": row["scope"], "risk": row["risk"],
                    "durability": row["durability"], "evidence": row["evidence"],
                    "topics": topics, "anchors": anchors,
                    "collection": row["collection_name"], "path": row["path"],
                    "partial": True, "section_query": section,
                    "omitted_other_sections": True,
                    "summary": row["summary"],
                    "available_sections": available,
                    "matches": matches,
                    "token_estimate": excerpt_tokens,
                    "full_token_estimate": row["token_estimate"],
                    "event_id": event_id,
                }
                if from_event_id is not None:
                    payload["from_event_id"] = from_event_id
                if budget is None:
                    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
                else:
                    minimal: dict[str, Any] = {
                        "id": row["id"],
                        "title": row["title"],
                        "collection": row["collection_name"],
                        "path": row["path"],
                        "partial": True,
                        "section_query": section,
                        "event_id": event_id,
                        "notice": "Output budget too small for full section excerpt; raise --budget.",
                    }
                    if from_event_id is not None:
                        minimal["from_event_id"] = from_event_id
                    rendered, truncated = _fit_show_json_budget(
                        payload, budget=budget, minimal_payload=minimal, partial=True,
                    )
                print(rendered)
            else:
                rendered = _render_show_section_text(row, section, matches)
                if budget is not None and token_estimate(rendered) > budget:
                    truncated = True
                    header = (
                        f"# {row['title']} ({row['id']})\n"
                        f"[PARTIAL EXCERPT: section '{section}'; other sections omitted]"
                    )
                    footer = (
                        f"\n[TRUNCATED: output capped at ~{budget} tokens; "
                        f"omit --budget or narrow --section]"
                    )
                    max_body_chars = budget * 4 - len(header) - len(footer) - 2
                    if max_body_chars >= 24:
                        body_chunk = "\n\n".join(
                            f"Ancestry: {m['path']}\n{m['content']}" for m in matches
                        )
                        clipped, _ = _truncate_to_chars(body_chunk, max_body_chars)
                        rendered = f"{header}\n\n{clipped}{footer}"
                    else:
                        rendered = (
                            f"# {row['title']} ({row['id']})\n"
                            f"[BUDGET EXCEEDED: budget ~{budget} tokens too small for section '{section}']"
                        )
                print(rendered)
            log_retrieval(
                root, "show", rid, [rid],
                event_id=event_id,
                output_tokens=token_estimate(rendered),
                budget=budget,
                truncated=truncated,
                partial=True,
                from_event_id=from_event_id,
            )
            return 0
        if json_output:
            topics = [item["display_name"] for item in con.execute(
                """SELECT t.display_name FROM topics t
                   JOIN entry_topics et ON et.topic_id=t.id
                   WHERE et.entry_id=? ORDER BY t.display_name COLLATE NOCASE""",
                (rid,),
            ).fetchall()]
            relations: dict[str, list[str]] = {}
            for item in con.execute(
                """SELECT relation_type, target_entry_id FROM relations
                   WHERE source_entry_id=? ORDER BY relation_type, target_entry_id""",
                (rid,),
            ).fetchall():
                relations.setdefault(str(item["relation_type"]), []).append(
                    str(item["target_entry_id"])
                )
            anchors = [item["anchor_path"] for item in con.execute(
                "SELECT anchor_path FROM entry_anchors WHERE entry_id=? ORDER BY anchor_path",
                (rid,),
            ).fetchall()]
            payload = {
                "schema_version": row["schema_version"], "id": row["id"],
                "title": row["title"], "type": row["entry_type"],
                "status": row["status"], "importance": row["importance"],
                "scope": row["scope"], "risk": row["risk"],
                "durability": row["durability"], "evidence": row["evidence"],
                "topics": topics, "anchors": anchors, "created_at": row["created_at"],
                "updated_at": row["updated_at"], "expires_at": row["expires_at"],
                "relations": relations, "collection": row["collection_name"],
                "path": row["path"], "token_estimate": row["token_estimate"],
                "summary": row["summary"], "body": row["body"],
                "event_id": event_id,
            }
            if from_event_id is not None:
                payload["from_event_id"] = from_event_id
            if budget is None:
                rendered = json.dumps(payload, ensure_ascii=False, indent=2)
            else:
                minimal = {
                    "id": row["id"],
                    "title": row["title"],
                    "collection": row["collection_name"],
                    "path": row["path"],
                    "event_id": event_id,
                    "notice": "Output budget too small for full record; raise --budget or use --section.",
                }
                if from_event_id is not None:
                    minimal["from_event_id"] = from_event_id
                rendered, truncated = _fit_show_json_budget(
                    payload, budget=budget, minimal_payload=minimal, partial=False,
                )
            print(rendered)
        else:
            raw_text = (Path(row["root_path"]) / row["path"]).read_text(encoding="utf-8")
            rendered = raw_text
            if budget is not None and token_estimate(rendered) > budget:
                truncated = True
                header = f"# {row['title']} ({row['id']})"
                footer = (
                    f"\n[TRUNCATED: output capped at ~{budget} tokens; "
                    f"omit --budget or use --section <heading>]"
                )
                max_body_chars = budget * 4 - len(header) - len(footer) - 2
                if max_body_chars >= 24:
                    clipped, _ = _truncate_to_chars(str(row["body"]).strip(), max_body_chars)
                    rendered = f"{header}\n\n{clipped}{footer}"
                else:
                    rendered = (
                        f"# {row['title']} ({row['id']})\n"
                        f"[BUDGET EXCEEDED: budget ~{budget} tokens too small; raise --budget]"
                    )
            print(rendered)
        log_retrieval(
            root, "show", rid, [rid],
            event_id=event_id,
            output_tokens=token_estimate(rendered),
            budget=budget,
            truncated=truncated,
            partial=is_partial,
            from_event_id=from_event_id,
        )
        return 0
    finally:
        con.close()


def list_records(root: Path, history: bool, limit: int, entry_type: str | None,
                 topic: str | None, collection: str | None,
                 json_output: bool = False, status: str | None = None,
                 importance: str | None = None) -> int:
    """Browse record metadata without requiring a full-text query."""
    con = ensure_db(root)
    try:
        warn_index_state(root, con)
        clauses = []
        params: list[Any] = []
        if status:
            clauses.append("e.status = ?")
            params.append(status)
        elif not history:
            clauses.append("e.status NOT IN ('superseded','deprecated')")
        if entry_type:
            clauses.append("e.entry_type = ?")
            params.append(entry_type)
        if importance:
            clauses.append("e.importance = ?")
            params.append(importance)
        if topic:
            clauses.append("""EXISTS (
                SELECT 1 FROM entry_topics et_filter
                JOIN topics t_filter ON t_filter.id=et_filter.topic_id
                WHERE et_filter.entry_id=e.id AND t_filter.topic_key=?
            )""")
            params.append(topic.lower().strip().replace(" ", "-"))
        if collection:
            clauses.append("c.name = ?")
            params.append(collection)
        where = " AND ".join(clauses) if clauses else "1=1"
        base = f"""FROM entries e
            JOIN collections c ON c.id=e.collection_id
            WHERE {where}"""
        all_rows = con.execute(
            f"""SELECT e.*, c.name AS collection_name {base}
                ORDER BY e.title COLLATE NOCASE, e.id""",
            tuple(params),
        ).fetchall()
        exclude_expired = not history and not status
        if exclude_expired:
            all_rows = [row for row in all_rows if not is_expired(row["expires_at"])]
        total = len(all_rows)
        rows = all_rows[:limit]
        records = []
        for row in rows:
            topics = [item["display_name"] for item in con.execute(
                """SELECT t.display_name FROM topics t
                   JOIN entry_topics et ON et.topic_id=t.id
                   WHERE et.entry_id=? ORDER BY t.display_name COLLATE NOCASE""",
                (row["id"],),
            ).fetchall()]
            records.append({
                "id": row["id"], "title": row["title"],
                "type": row["entry_type"], "status": row["status"],
                "importance": row["importance"], "scope": row["scope"],
                "risk": row["risk"], "durability": row["durability"],
                "evidence": row["evidence"], "expired": bool(is_expired(row["expires_at"])),
                "topics": topics,
                "collection": row["collection_name"], "path": row["path"],
                "token_estimate": row["token_estimate"],
                "updated_at": row["updated_at"], "summary": row["summary"],
            })
        if json_output:
            print(json.dumps({
                "filters": {
                    "history": history, "type": entry_type,
                    "topic": topic, "collection": collection, "status": status,
                    "importance": importance,
                },
                "count": total, "returned": len(records), "records": records,
            }, ensure_ascii=False, indent=2))
        else:
            multi = con.execute("SELECT COUNT(*) c FROM collections").fetchone()["c"] > 1
            print(f"{total} record(s); showing {len(records)}.")
            for index, record in enumerate(records, 1):
                expired_tag = " | EXPIRED" if record["expired"] else ""
                print(
                    f"{index}. [{record['type']} | {record['importance']} | "
                    f"{record['status']}{expired_tag}] {record['title']}"
                )
                print(f"   id: {record['id']}")
                location = (f"{record['collection']}/{record['path']}"
                            if multi else record["path"])
                print(f"   path: {location}")
                if record["topics"]:
                    print(f"   topics: {', '.join(record['topics'])}")
                print(f"   {' '.join(str(record['summary']).split())}")
                print()
        return 0
    finally:
        con.close()


def backlinks(root: Path, record_id: str, json_output: bool = False) -> int:
    """Show every indexed edge touching a record."""
    con = ensure_db(root)
    try:
        record = con.execute(
            "SELECT id, title FROM entries WHERE id=?", (record_id,)
        ).fetchone()
        if record is None:
            print(f"Unknown record id: {record_id}", file=sys.stderr)
            return 1
        incoming = [dict(row) for row in con.execute(
            """SELECT r.relation_type AS type, e.id, e.title, e.status
               FROM relations r JOIN entries e ON e.id=r.source_entry_id
               WHERE r.target_entry_id=? ORDER BY r.relation_type, e.id""",
            (record_id,),
        ).fetchall()]
        outgoing = [dict(row) for row in con.execute(
            """SELECT r.relation_type AS type, e.id, e.title, e.status
               FROM relations r JOIN entries e ON e.id=r.target_entry_id
               WHERE r.source_entry_id=? ORDER BY r.relation_type, e.id""",
            (record_id,),
        ).fetchall()]
        # Naming a record in the text is a link too, unless a relation already
        # joins the two in that direction.
        named, named_by = mention_edges(con, record_id)
        for edges, ids in ((incoming, named_by), (outgoing, named)):
            for other in sorted(ids - {edge["id"] for edge in edges}):
                row = con.execute(
                    "SELECT id, title, status FROM entries WHERE id=?", (other,)).fetchone()
                edges.append({"type": MENTION, **dict(row)})
        payload = {
            "id": record_id, "title": record["title"],
            "incoming": incoming, "outgoing": outgoing,
        }
        if json_output:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"{record['title']} ({record_id})")
            for label, edges in (("Incoming", incoming), ("Outgoing", outgoing)):
                print(f"\n{label} ({len(edges)}):")
                if not edges:
                    print("  none")
                for edge in edges:
                    print(f"  {edge['type']}: {edge['id']} — {edge['title']} [{edge['status']}]")
        return 0
    finally:
        con.close()


def list_topics(root: Path, limit: int, collection: str | None,
                json_output: bool = False) -> int:
    """Browse the active topic vocabulary, busiest first."""
    con = ensure_db(root)
    try:
        warn_index_state(root, con)
        collection_clause = "AND c.name = ?" if collection else ""
        params: tuple[Any, ...] = (collection,) if collection else ()
        base = f"""FROM topics t
            JOIN collections c ON c.id=t.collection_id
            JOIN entry_topics et ON et.topic_id=t.id
            JOIN entries e ON e.id=et.entry_id
            WHERE e.status NOT IN ('superseded','deprecated') {collection_clause}"""
        total = con.execute(
            f"""SELECT COUNT(*) n FROM (
                SELECT t.id {base} GROUP BY t.id
            )""", params,
        ).fetchone()["n"]
        rows = con.execute(
            f"""SELECT t.topic_key, t.display_name, c.name AS collection_name,
                       COUNT(et.entry_id) AS record_count
                {base}
                GROUP BY t.id
                ORDER BY record_count DESC, t.display_name COLLATE NOCASE,
                         c.name COLLATE NOCASE
                LIMIT ?""",
            (*params, limit),
        ).fetchall()
        topics = [{
            "key": row["topic_key"], "name": row["display_name"],
            "collection": row["collection_name"], "record_count": row["record_count"],
        } for row in rows]
        if json_output:
            print(json.dumps({
                "collection": collection, "count": total,
                "returned": len(topics), "topics": topics,
            }, ensure_ascii=False, indent=2))
        else:
            print(f"{total} active topic(s); showing {len(topics)}.")
            multi = con.execute("SELECT COUNT(*) c FROM collections").fetchone()["c"] > 1
            for index, topic_row in enumerate(topics, 1):
                location = (f" [{topic_row['collection']}]" if multi else "")
                print(
                    f"{index}. {topic_row['name']}{location} — "
                    f"{topic_row['record_count']} record(s)"
                )
        return 0
    finally:
        con.close()


def list_collections(root: Path, json_output: bool = False) -> int:
    """Describe every indexed collection and its archive footprint."""
    con = ensure_db(root)
    try:
        warn_index_state(root, con)
        rows = con.execute(
            """SELECT c.name, c.kind,
                      (SELECT COUNT(*) FROM entries e
                       WHERE e.collection_id=c.id) AS record_count,
                      (SELECT COUNT(*) FROM entries e
                       WHERE e.collection_id=c.id
                         AND e.status NOT IN ('superseded','deprecated'))
                         AS active_record_count,
                      (SELECT COUNT(*) FROM topics t
                       WHERE t.collection_id=c.id) AS topic_count
               FROM collections c
               ORDER BY c.name COLLATE NOCASE"""
        ).fetchall()
        collections = [{
            "name": row["name"], "kind": row["kind"],
            "record_count": row["record_count"],
            "active_record_count": row["active_record_count"],
            "topic_count": row["topic_count"],
        } for row in rows]
        if json_output:
            print(json.dumps({
                "count": len(collections), "collections": collections,
            }, ensure_ascii=False, indent=2))
        else:
            print(f"{len(collections)} collection(s).")
            for index, item in enumerate(collections, 1):
                print(f"{index}. {item['name']} [{item['kind']}]")
                print(
                    f"   {item['active_record_count']} active / "
                    f"{item['record_count']} total record(s); "
                    f"{item['topic_count']} topic(s)"
                )
        return 0
    finally:
        con.close()


def _event_time(event: dict[str, Any]) -> datetime:
    """When a logged event happened; the epoch when the stamp is unusable."""
    try:
        parsed = datetime.fromisoformat(str(event.get("at", "")).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.astimezone()
    except (ValueError, OSError):
        return datetime.fromtimestamp(0).astimezone()


def usage(root: Path) -> int:
    """Report what retrieval actually did, from .oldhand/retrieval.jsonl.

    The question that decides whether an archive is earning its keep is not
    how many records it holds, it is how many of them anything has ever
    retrieved. A record nothing returns costs tokens to write, adds noise to
    every ranking afterwards, and has never once been useful. Without this
    command the log is write-only and that question stays unanswerable.
    """
    log = root / ".oldhand" / "retrieval.jsonl"
    if not log.exists():
        print("No retrieval log yet. It is written by `oldhand search` and `oldhand show`.")
        return 0

    searches = 0
    shows = 0
    empty = 0
    returned: dict[str, int] = {}
    opened: dict[str, int] = {}
    empty_queries: list[str] = []
    search_tokens = 0
    show_tokens = 0
    known_token_events = 0
    unknown_token_events = 0
    budgeted_events = 0
    truncated_events = 0
    partial_shows = 0
    attributed_shows = 0
    recent_events: list[tuple[str, str, str]] = []
    linked_shown = 0
    linked_opened = 0
    linked_at: dict[str, datetime] = {}
    for line in log.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        action = rec.get("action")
        if action not in ("search", "show"):
            continue
        eid = rec.get("event_id")
        if isinstance(eid, str) and eid:
            recent_events.append((eid, action, str(rec.get("at", ""))[:10]))
        out_tok = rec.get("output_tokens")
        has_tok = isinstance(out_tok, int) and not isinstance(out_tok, bool) and out_tok >= 0
        if has_tok:
            known_token_events += 1
        else:
            unknown_token_events += 1
        b_val = rec.get("budget")
        if isinstance(b_val, int) and not isinstance(b_val, bool) and b_val > 0:
            budgeted_events += 1
        if rec.get("truncated") is True:
            truncated_events += 1
        if action == "search":
            searches += 1
            if has_tok:
                search_tokens += out_tok
            hits = rec.get("returned") or []
            if not hits:
                empty += 1
                empty_queries.append(str(rec.get("query", "")))
            for rid in hits:
                returned[rid] = returned.get(rid, 0) + 1
            for rid in rec.get("linked") or []:
                linked_shown += 1
                linked_at[rid] = _event_time(rec)
        else:
            shows += 1
            if has_tok:
                show_tokens += out_tok
            if rec.get("partial") is True:
                partial_shows += 1
            from_eid = rec.get("from_event_id")
            if isinstance(from_eid, str) and from_eid:
                attributed_shows += 1
            for rid in rec.get("returned") or []:
                # Only notes the search itself did not return: those are the
                # ones a link made reachable.
                seen = linked_at.get(rid)
                if not from_eid and seen is not None and (
                    0 <= (_event_time(rec) - seen).total_seconds() <= ATTRIBUTION_WINDOW_SECONDS
                ):
                    linked_opened += 1
                opened[rid] = opened.get(rid, 0) + 1

    con = ensure_db(root)
    try:
        all_ids = [str(r["id"]) for r in con.execute("SELECT id FROM entries").fetchall()]
        titles = {str(r["id"]): str(r["title"])
                  for r in con.execute("SELECT id, title FROM entries").fetchall()}
    finally:
        con.close()

    never = [i for i in all_ids if i not in returned]
    surfaced_never_opened = [i for i in returned if i not in opened]

    print(f"searches: {searches}")
    if searches:
        print(f"found nothing: {empty} ({empty / searches:.0%})")
    show_notes: list[str] = []
    if partial_shows:
        show_notes.append(f"{partial_shows} partial")
    if attributed_shows:
        show_notes.append(f"{attributed_shows} linked to search")
    note_suffix = f" ({', '.join(show_notes)})" if show_notes else ""
    print(f"shows: {shows}{note_suffix}")
    if linked_shown:
        print(f"linked notes listed: {linked_shown} ({linked_opened} opened that search "
              "had not returned)")
    if known_token_events:
        print(
            f"rendered output: ~{search_tokens + show_tokens} tokens "
            f"({search_tokens} search, {show_tokens} show)"
        )
    if unknown_token_events:
        print(f"output tokens unknown: {unknown_token_events} legacy event(s)")
    if budgeted_events:
        print(f"budgeted retrievals: {budgeted_events} ({truncated_events} truncated)")
    print(f"records: {len(all_ids)}")
    print(f"never returned by any search: {len(never)}")
    print(f"returned but never opened: {len(surfaced_never_opened)}")

    if returned:
        print()
        print("most returned:")
        for rid, n in sorted(returned.items(), key=lambda x: -x[1])[:8]:
            mark = "" if rid in opened else "   (never opened)"
            print(f"  {n:>3}x {titles.get(rid, rid)}{mark}")

    # A never-retrieved list is only meaningful once enough searching has
    # happened to make absence evidence rather than earliness. Twenty searches
    # in, "nothing has returned this" still mostly means "nobody has asked
    # about it yet", and calling that dead weight would retire useful records
    # on no evidence.
    if never and len(all_ids) >= 10 and searches >= EVIDENCE_THRESHOLD:
        print()
        print(f"never retrieved ({len(never)} of {len(all_ids)}) after {searches} searches:")
        for rid in never[:12]:
            print(f"  - {titles.get(rid, rid)}")
        if len(never) > 12:
            print(f"  ... and {len(never) - 12} more")
        print()
        print("Candidates for dead weight. Either the knowledge was not worth")
        print("keeping, or it is worded in terms nobody searches for. Both are")
        print("worth knowing; neither is visible from the record itself.")
    elif never and searches < EVIDENCE_THRESHOLD:
        print()
        print(f"{len(never)} record(s) not yet returned by any search. Too early to")
        print(f"read anything into that: come back after {EVIDENCE_THRESHOLD} searches "
              f"(you have {searches}).")

    if empty_queries:
        print()
        print("searches that found nothing:")
        for q in empty_queries[-8:]:
            print(f"  - {q}")

    if recent_events:
        print()
        print("recent events (for oldhand feedback):")
        for eid, action, day in recent_events[-3:]:
            print(f"  - {eid} ({action}, {day})")

    return 0


def _eval_path(root: Path) -> Path:
    return root / "eval" / "queries.jsonl"


def _eval_runs_dir(root: Path) -> Path:
    """Saved eval runs live beside the queries, not under .oldhand/.

    A baseline is a measurement record, not derived state. Keeping it in
    .oldhand/ meant any rebuild or reset destroyed the thing you were measuring
    against, which defeats the point of saving it. This directory is meant to
    be kept, and committed if the archive is.
    """
    return root / "eval" / "runs"


def _run_eval(root: Path, cases: list[dict]) -> list[dict]:
    """Search once per case and record where the expected record landed."""
    import io
    from contextlib import redirect_stdout, redirect_stderr

    results = []
    for case in cases:
        query = str(case.get("q", ""))
        expect = case.get("expect") or []
        if isinstance(expect, str):
            expect = [expect]
        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(io.StringIO()):
            search(root, query, history=False, limit=10, scope=None,
                   collection=None, log=False)
        ids = re.findall(r"^   id: (\S+)", buf.getvalue(), re.M)
        rank = 0
        for i, rid in enumerate(ids, 1):
            if rid in expect:
                rank = i
                break
        item: dict[str, Any] = {"q": query, "expect": expect, "rank": rank, "got": ids[:5]}
        if not expect:
            item["abstained"] = not ids
        results.append(item)
    return results


def _eval_case_key(result: dict) -> str:
    return json.dumps([result["q"], result["expect"]], separators=(",", ":"), ensure_ascii=True)


def _eval_scores(results: list[dict]) -> dict:
    answerable = [r for r in results if r.get("expect")]
    abstention = [r for r in results if not r.get("expect")]
    n = len(answerable)
    out: dict[str, Any] = {}
    if n:
        for k in (1, 3, 5):
            out[f"recall@{k}"] = sum(1 for r in answerable if r["rank"] and r["rank"] <= k) / n
        out["mrr"] = sum(1 / r["rank"] for r in answerable if r["rank"]) / n
    else:
        for k in (1, 3, 5):
            out[f"recall@{k}"] = 0.0
        out["mrr"] = 0.0
    if abstention:
        out["abstention_queries"] = len(abstention)
        out["abstention_rate"] = sum(1 for r in abstention if not r.get("got")) / len(abstention)
    return out


def _eval_ranker_info() -> dict[str, Any]:
    """Build deterministic ranker configuration identity and digest."""
    stopwords_sha256 = hashlib.sha256(
        "\n".join(sorted(QUERY_STOPWORDS)).encode("utf-8")
    ).hexdigest()
    config = {
        "index_layout_version": INDEX_LAYOUT_VERSION,
        "tokenizer": TOKENIZER_SIGNATURE,
        "text_weight": TEXT_WEIGHT,
        "bm25_saturation_k": BM25_SATURATION_K,
        "query_coord_floor": QUERY_COORD_FLOOR,
        "exact_match_boost": EXACT_MATCH_BOOST,
        "section_penalty": SECTION_PENALTY,
        "topic_boost_per_hit": TOPIC_BOOST_PER_HIT,
        "topic_boost_cap": TOPIC_BOOST_CAP,
        "scope_match_boost": SCOPE_MATCH_BOOST,
        "importance_boost": IMPORTANCE_BOOST,
        "risk_boost": RISK_BOOST,
        "durability_boost": DURABILITY_BOOST,
        "status_boost": STATUS_BOOST,
        "evidence_boost": EVIDENCE_BOOST,
        "graph_expand_decay": GRAPH_EXPAND_DECAY,
        "relevance_pool": RELEVANCE_POOL,
        "stopwords_sha256": stopwords_sha256,
    }
    encoded = json.dumps(config, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    ranker_sha256 = hashlib.sha256(encoded.encode("ascii")).hexdigest()
    return {
        "ranker_id": f"fts5-{TOKENIZER_SIGNATURE}-{ranker_sha256[:12]}",
        "ranker_sha256": ranker_sha256,
        "ranker_config": config,
    }


def _eval_corpus_info(con: Any) -> dict[str, Any]:
    """Hash logical record content/metadata/relations/anchors (excluding volatile timestamps)."""
    topics_by_id: dict[str, list[str]] = {}
    for row in con.execute(
        """SELECT et.entry_id, t.topic_key
           FROM entry_topics et JOIN topics t ON t.id = et.topic_id
           ORDER BY et.entry_id, t.topic_key"""
    ).fetchall():
        topics_by_id.setdefault(str(row["entry_id"]), []).append(str(row["topic_key"]))

    rels_by_id: dict[str, list[list[str]]] = {}
    for row in con.execute(
        """SELECT source_entry_id, relation_type, target_entry_id
           FROM relations
           ORDER BY source_entry_id, relation_type, target_entry_id"""
    ).fetchall():
        rels_by_id.setdefault(str(row["source_entry_id"]), []).append(
            [str(row["relation_type"]), str(row["target_entry_id"])]
        )

    anchors_by_id: dict[str, list[str]] = {}
    for row in con.execute(
        "SELECT entry_id, anchor_path FROM entry_anchors ORDER BY entry_id, anchor_path"
    ).fetchall():
        anchors_by_id.setdefault(str(row["entry_id"]), []).append(str(row["anchor_path"]))

    rows = con.execute(
        """SELECT e.id, c.name AS coll, e.title, e.entry_type, e.status,
                  e.importance, e.scope, e.risk, e.durability, e.evidence,
                  e.expires_at, e.summary, e.body
           FROM entries e
           JOIN collections c ON c.id = e.collection_id
           ORDER BY e.id"""
    ).fetchall()

    digest = hashlib.sha256()
    active_count = 0
    for row in rows:
        eid = str(row["id"])
        if row["status"] not in RETIRED_STATUSES and not is_expired(row["expires_at"]):
            active_count += 1
        canonical = json.dumps([
            eid,
            str(row["coll"]),
            str(row["title"]),
            str(row["entry_type"]),
            str(row["status"]),
            str(row["importance"]),
            str(row["scope"]),
            str(row["risk"]),
            str(row["durability"]),
            str(row["evidence"]),
            row["expires_at"],
            str(row["summary"]),
            str(row["body"]),
            topics_by_id.get(eid, []),
            rels_by_id.get(eid, []),
            anchors_by_id.get(eid, []),
        ], separators=(",", ":"), ensure_ascii=True)
        digest.update(canonical.encode("ascii"))
        digest.update(b"\n")

    return {
        "corpus_sha256": digest.hexdigest(),
        "corpus_records": len(rows),
        "corpus_active_records": active_count,
    }


def _classify_eval_comparison(
    prior: dict[str, Any],
    corpus_sha256: str,
    ranker_sha256: str,
) -> tuple[str, str]:
    prior_corpus = prior.get("corpus_sha256")
    prior_ranker = prior.get("ranker_sha256")
    if not isinstance(prior_corpus, str) or not isinstance(prior_ranker, str):
        return ("legacy", "legacy baseline (corpus/ranker provenance not recorded)")
    same_corpus = prior_corpus == corpus_sha256
    same_ranker = prior_ranker == ranker_sha256
    if same_corpus and same_ranker:
        return ("fixed-input", "fixed-input (same eval set, corpus, and ranker)")
    if not same_corpus and same_ranker:
        return ("archive-changed", "archive-changed (corpus changed; same eval set and ranker)")
    if same_corpus and not same_ranker:
        return ("ranker-changed", "ranker-changed (ranker changed; same eval set and corpus)")
    return (
        "archive-and-ranker-changed",
        "archive-and-ranker-changed (both corpus and ranker changed)",
    )


def evaluate(root: Path, save: str | None, against: str | None) -> int:
    """Measure retrieval against a set of queries with known correct answers.

    This is a regression harness, not an unbiased benchmark. The queries are
    written by whoever knows the archive, so the absolute numbers flatter it.
    What it measures honestly is *change*: whether an edit to ranking, a
    schema change, or a week of new records made retrieval better or worse on
    questions that actually matter. That is the number worth tracking.

    Add a case every time retrieval disappoints you in real work. A query that
    should have found something and did not is the most valuable row in the
    file, and it costs one line to record while the disappointment is fresh.
    """
    path = _eval_path(root)
    if not path.exists():
        print(f"No eval set at {display_path(root, path)}.")
        print()
        print("Create it with one JSON object per line:")
        print('  {"q": "a question you would really ask", "expect": ["<record-id>"]}')
        print()
        print("`expect` may list several ids if more than one answer is acceptable.")
        return 0

    cases = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            cases.append(json.loads(line))
        except ValueError as e:
            print(f"{display_path(root, path)}:{i}: not valid JSON ({e})", file=sys.stderr)
            return 1
    if not cases:
        print("Eval set is empty.")
        return 0

    results = _run_eval(root, cases)
    case_lines = "\n".join(sorted(_eval_case_key(result) for result in results))
    eval_set_sha256 = hashlib.sha256(case_lines.encode("ascii")).hexdigest()
    scores = _eval_scores(results)
    ranker_info = _eval_ranker_info()

    # Attribute each query to the collection its ANSWER lives in, so a total
    # miss still counts against the right collection.
    con = ensure_db(root)
    try:
        home = {str(r["id"]): str(r["coll"]) for r in con.execute(
            """SELECT e.id, c.name AS coll FROM entries e
               JOIN collections c ON c.id=e.collection_id""")}
        corpus_info = _eval_corpus_info(con)
    finally:
        con.close()
    for r in results:
        r["coll"] = next((home[i] for i in r["expect"] if i in home), "?")

    prior = None
    if against:
        ap = _eval_runs_dir(root) / f"{against}.json"
        if not ap.exists():
            print(f"No saved run named '{against}'. Saved runs: "
                  f"{', '.join(sorted(p.stem for p in _eval_runs_dir(root).glob('*.json'))) or 'none'}",
                  file=sys.stderr)
            return 1
        prior = json.loads(ap.read_text(encoding="utf-8"))
        saved_digest = prior.get("eval_set_sha256")
        if saved_digest is None:
            print(f"Evaluation-set provenance is unknown for '{against}'. "
                  "Interpret this legacy comparison with care.", file=sys.stderr)
        elif saved_digest != eval_set_sha256:
            print(f"The evaluation set differs from '{against}'. "
                  "Save a fresh baseline before comparing ranks.", file=sys.stderr)
            return 1
        comparison_key = _eval_case_key if saved_digest is not None else lambda r: r["q"]
        prior_by_key = {comparison_key(r): r for r in prior["results"]}

    print(f"{'rank':>5}  {'was':>4}  query")
    regressions = 0
    improvements = 0
    for r in results:
        is_abstention = not bool(r["expect"])
        if is_abstention:
            shown = "ok" if not r.get("got") else "fp"
            was = ""
            if prior:
                pr_item = prior_by_key.get(comparison_key(r))
                if pr_item is not None:
                    was_ok = not bool(pr_item.get("got"))
                    was = "ok" if was_ok else "fp"
                    is_ok = not bool(r.get("got"))
                    if was_ok and not is_ok:
                        regressions += 1
                        shown += " !"
                    elif (not was_ok) and is_ok:
                        improvements += 1
        else:
            rank = r["rank"] or 0
            shown = str(rank) if rank else "-"
            was = ""
            if prior:
                pr_item = prior_by_key.get(comparison_key(r))
                if pr_item is not None:
                    pr = pr_item["rank"]
                    was = str(pr) if pr else "-"
                    worse = (pr and rank and rank > pr) or (pr and not rank)
                    better = (not pr and rank) or (pr and rank and rank < pr)
                    if worse:
                        regressions += 1
                        shown += " !"
                    elif better:
                        improvements += 1
        print(f"{shown:>5}  {was:>4}  {r['q'][:58]}")

    print()
    line = "  ".join(
        f"{k} {v:.0%}" for k, v in scores.items()
        if k in ("recall@1", "recall@3", "recall@5")
    )
    abst_note = (
        f"  abstention {scores['abstention_rate']:.0%} ({scores['abstention_queries']} no-answer)"
        if "abstention_rate" in scores else ""
    )
    print(f"{line}  MRR {scores['mrr']:.2f}{abst_note}   ({len(results)} queries)")

    by_coll: dict[str, list] = {}
    for r in results:
        by_coll.setdefault(r["coll"], []).append(r)
    if len(by_coll) > 1:
        print()
        print(f"  {'collection':<20}{'n':>4}{'r@1':>7}{'r@3':>7}{'r@5':>7}{'MRR':>7}")
        for coll, group in sorted(by_coll.items()):
            s = _eval_scores(group)
            print(f"  {coll:<20}{len(group):>4}{s['recall@1']:>7.0%}"
                  f"{s['recall@3']:>7.0%}{s['recall@5']:>7.0%}{s['mrr']:>7.2f}")

    if prior:
        ps = prior["scores"]
        deltas = []
        for k in ("recall@1", "recall@3", "recall@5"):
            d = scores[k] - ps[k]
            deltas.append(f"{k} {d:+.0%}")
        _comp_code, comp_desc = _classify_eval_comparison(
            prior, corpus_info["corpus_sha256"], ranker_info["ranker_sha256"],
        )
        print(f"vs '{against}':  " + "  ".join(deltas) +
              f"  MRR {scores['mrr'] - ps['mrr']:+.2f}")
        print(f"comparison: {comp_desc}")
        print(f"changes: +{improvements} improved, -{regressions} regressed")
        if regressions:
            print(f"\n{regressions} quer(y/ies) ranked worse than '{against}', marked !")

    if save:
        out = _eval_runs_dir(root) / f"{save}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(
            {
                "saved_at": datetime.now().astimezone().replace(microsecond=0).isoformat(),
                "eval_set_sha256": eval_set_sha256,
                "corpus_sha256": corpus_info["corpus_sha256"],
                "corpus_records": corpus_info["corpus_records"],
                "corpus_active_records": corpus_info["corpus_active_records"],
                "ranker_id": ranker_info["ranker_id"],
                "ranker_sha256": ranker_info["ranker_sha256"],
                "ranker_config": ranker_info["ranker_config"],
                "scores": scores,
                "results": results,
            },
            indent=2), encoding="utf-8")
        print(f"\nSaved as '{save}'. Compare later with: oldhand eval --against {save}")

    return 1 if (prior and regressions) else 0


def doctor(root: Path, limit: int | None) -> int:
    """Health checks that need no hand-written ground truth.

    Findability: query each record by its own title and see whether it comes
    back first. A record that loses to something else on its own title is
    effectively invisible, because a real question about its subject will use
    fewer of its exact words, not more. The record that beat it is named, so
    the fix is a concrete edit rather than a global knob.

    Also flags summaries too thin to rank on, summaries that only restate the
    title, and records so large they behave like several.
    """
    import io
    from contextlib import redirect_stdout, redirect_stderr

    con = ensure_db(root)
    try:
        rows = con.execute(
            """SELECT e.id, e.title, e.summary, e.token_estimate, e.expires_at,
                      e.updated_at, c.name AS coll, c.root_path
               FROM entries e JOIN collections c ON c.id=e.collection_id
               WHERE e.status NOT IN ('superseded','deprecated')
               ORDER BY c.name, e.title"""
        ).fetchall()
        anchors_by_id: dict[str, list[str]] = {}
        for item in con.execute(
            "SELECT entry_id, anchor_path FROM entry_anchors ORDER BY anchor_path"
        ).fetchall():
            anchors_by_id.setdefault(str(item["entry_id"]), []).append(str(item["anchor_path"]))
    finally:
        con.close()

    if not rows:
        print("No records to check.")
        return 0

    records = [dict(r) for r in rows]
    if limit:
        records = records[:limit]

    unfindable = []
    thin = []
    echo = []
    huge = []
    expired_active = []
    drifted_anchors = []
    git_cache: dict[tuple[Path, str], str | None] = {}

    for r in records:
        summary = " ".join(str(r["summary"]).split())
        title = str(r["title"])
        rec_anchors = anchors_by_id.get(str(r["id"]), [])
        if rec_anchors:
            drift = check_anchor_drift(
                Path(r["root_path"]), rec_anchors, str(r["updated_at"]), git_cache=git_cache,
            )
            if drift:
                drifted_anchors.append((r, drift))

        if is_expired(r["expires_at"]):
            expired_active.append(r)

        if len(summary) < 60:
            thin.append((r, len(summary)))
        elif summary.lower().rstrip(".").strip() == title.lower().rstrip(".").strip():
            echo.append(r)
        if r["token_estimate"] and r["token_estimate"] > 2500:
            huge.append(r)

        if is_expired(r["expires_at"]):
            continue

        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(io.StringIO()):
            try:
                search(root, title, history=False, limit=3, scope=None,
                       collection=None, log=False)
            except Exception:
                continue
        ids = re.findall(r"^   id: (\S+)", buf.getvalue(), re.M)
        if not ids:
            unfindable.append((r, None))
        elif ids[0] != r["id"]:
            titles = re.findall(r"^1\. \[[^\]]*\]\s*!?\s*(.+)$", buf.getvalue(), re.M)
            unfindable.append((r, titles[0] if titles else ids[0]))

    n = len(records)
    active_checked = n - len(expired_active)
    found = max(0, active_checked - len(unfindable))
    if active_checked:
        print(f"findability: {found}/{active_checked} records are returned first for their own title "
              f"({found/active_checked:.0%})")
    else:
        print("findability: 0/0 active non-expired records")
    print(f"thin summaries (under 60 chars): {len(thin)}")
    print(f"summaries that only restate the title: {len(echo)}")
    print(f"records over 2500 tokens: {len(huge)}")
    print(f"expired active records: {len(expired_active)}")
    print(f"drifted/missing anchored records: {len(drifted_anchors)}")

    if unfindable:
        print()
        print("NOT FINDABLE BY THEIR OWN SUBJECT")
        print("These lose to another record on their own title, so a real question")
        print("phrased differently will not reach them. Sharpen the summary, or")
        print("check whether the winner has swallowed this record's subject.")
        print()
        for r, beaten_by in unfindable[:25]:
            print(f"  {r['coll']}/{r['title'][:58]}")
            print(f"     beaten by: {beaten_by or '(no results at all)'}")
        if len(unfindable) > 25:
            print(f"  ... and {len(unfindable) - 25} more")

    if thin:
        print()
        print("THIN SUMMARIES")
        print("The summary is the retrieval surface and carries 4x the weight of")
        print("the body. Too little text there and the record ranks on nothing.")
        print()
        for r, ln in thin[:12]:
            print(f"  {r['coll']}/{r['title'][:52]}  ({ln} chars)")
        if len(thin) > 12:
            print(f"  ... and {len(thin) - 12} more")

    if echo:
        print()
        print("SUMMARY ONLY RESTATES THE TITLE")
        for r in echo[:10]:
            print(f"  {r['coll']}/{r['title'][:58]}")
        if len(echo) > 10:
            print(f"  ... and {len(echo) - 10} more")

    if huge:
        print()
        print(f"LARGE ({len(huge)} records over 2500 tokens)")
        print("Informational, not a defect. Sections are indexed separately, so a")
        print("question about a record's fourth finding still reaches it: measured")
        print("82% of internal findings reachable, against 36% when only whole")
        print("records were indexed. Split only if a record covers subjects that")
        print("genuinely do not belong together.")
        print()
        for r in sorted(huge, key=lambda x: -x["token_estimate"])[:10]:
            print(f"  {r['token_estimate']:>6} tok  {r['coll']}/{r['title'][:48]}")

    if expired_active:
        print()
        print("EXPIRED ACTIVE RECORDS")
        print("These records are past `expires_at` and excluded from default search.")
        print("Retire them with `oldhand status <id> deprecated` or extend `expires_at`.")
        print()
        for r in expired_active[:20]:
            print(f"  {r['coll']}/{r['title'][:52]}  (expires_at={r['expires_at']})")
        if len(expired_active) > 20:
            print(f"  ... and {len(expired_active) - 20} more")

    if drifted_anchors:
        print()
        print("DRIFTED OR MISSING CODE ANCHORS")
        print("Anchored files changed or disappeared since `updated_at`. Verify the")
        print("record still holds and refresh or update its `anchors` / `updated_at`.")
        print()
        for r, drift in drifted_anchors[:20]:
            detail = ", ".join(f"{d['path']} ({d['state']})" for d in drift[:4])
            print(f"  {r['coll']}/{r['title'][:52]}  [{detail}]")
        if len(drifted_anchors) > 20:
            print(f"  ... and {len(drifted_anchors) - 20} more")

    return 0


def obsidian(root: Path) -> int:
    """Enable native graph links on the original Markdown records."""
    from .obsidian import sync_graph
    from .indexing import rebuild

    try:
        counts = sync_graph(root, enable=True)
    except (OSError, ValueError, UnicodeError) as error:
        print(f"Could not synchronize Obsidian graph: {error}", file=sys.stderr)
        return 1
    result = rebuild(root, strict=True, quiet=True)
    if result:
        return result
    records, topics = counts
    print(f"Linked {records} original record(s) and {topics} topic hub(s).")
    print(f"Open folder as vault in Obsidian: {root.resolve()}")
    print("Open HOME.md, then Graph view or a note's Open local graph command.")
    print("Graph links refresh on Oldhand rebuilds; edit your original memory notes directly.")
    return 0
