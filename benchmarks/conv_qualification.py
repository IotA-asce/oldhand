"""Oldhand 1.0 held-out qualification suite (D20-D23)."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from typing import Any

from oldhand.adapters import cross_host_recall
from oldhand.continuation import acknowledge_continuation, prepare_continuation
from oldhand.conv_search import relative_day_bounds, search_events
from oldhand.conversations import (
    AccessDeniedError,
    ConsentRequiredError,
    StaleRevisionError,
    _init_meta_db,
    append_event,
    authorize_destination,
    create_conversation,
    forget_conversation,
    get_active_state,
    get_event,
    get_or_register_scope,
    ingest_events_batch,
    rebuild_index,
    record_active_item,
    revoke_destination,
    set_consent,
    start_physical_session,
)
from oldhand.selector import estimate_tokens, select_context


def run_qualification() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="oldhand-qual-") as tmp:
        base = Path(tmp)
        store = base / "store"
        repo = base / "proj"
        repo.mkdir()
        sc = set_consent(repo, enabled=True, allowed_destinations=["antigravity", "codex", "claude"], store_dir=store)
        conv = create_conversation(sc["scope_id"], title="holdout-qual", store_dir=store)
        hosts = ("antigravity", "codex", "claude")
        sessions = {
            h: start_physical_session(conv["conv_id"], host=h, native_session_id=f"hq-{h}", store_dir=store)["session_id"]
            for h in hosts
        }

        # 1. Seed 200 answerable events + 50 distractors
        answerable_probes: list[tuple[str, str, str]] = []
        batch_by_host: dict[str, list[dict[str, Any]]] = {h: [] for h in hosts}
        for i in range(200):
            h = hosts[i % 3]
            token = f"HOLDOUT_PROBE_{i:03d}"
            quote = f"exact_quote_{i:03d}_v{i%5}"
            content = f'{token}: file_{i%12}.py uses "{quote}" at port {8000 + i}'
            batch_by_host[h].append({
                "speaker": "user" if i % 2 == 0 else "assistant",
                "content": content,
                "source_event_key": f"hq_{i}",
                "ts_utc": f"2026-12-14T{(i % 24):02d}:{(i % 60):02d}:00+00:00",
            })
            answerable_probes.append((token, quote, content))

        for h, evs in batch_by_host.items():
            ingest_events_batch(sessions[h], evs, store_dir=store)

        # Evaluate 200 answerable probes + exact direct-ID quotation check
        ans_hits = 0
        exact_id_matches = 0
        for token, quote, full_content in answerable_probes:
            res = search_events(sc["scope_id"], token, limit=5, store_dir=store)
            if res["results"] and any(quote in r["content"] for r in res["results"]):
                ans_hits += 1
                eid = res["results"][0]["event_id"]
                verbatim = get_event(sc["scope_id"], eid, store_dir=store)
                if verbatim["content"] == full_content:
                    exact_id_matches += 1

        # 2. 50 ambiguous / unanswerable probes (25 ambiguous + 25 unanswerable)
        amb_events = []
        for i in range(25):
            amb_events.append({"speaker": "user", "content": f"AMBIG_TARGET_{i:02d} option alpha", "source_event_key": f"amb_a_{i}"})
            amb_events.append({"speaker": "user", "content": f"AMBIG_TARGET_{i:02d} option beta", "source_event_key": f"amb_b_{i}"})
        ingest_events_batch(sessions["codex"], amb_events, store_dir=store)

        abstention_or_clarify_hits = 0
        for i in range(25):
            r_amb = search_events(sc["scope_id"], f"AMBIG_TARGET_{i:02d} option", store_dir=store)
            if r_amb["status"] in ("ambiguous", "empty"):
                abstention_or_clarify_hits += 1
            r_unk = search_events(sc["scope_id"], f"UNANSWERABLE_MISSING_{i:02d}_XYZ", store_dir=store)
            if r_unk["status"] == "empty" and not r_unk["results"]:
                abstention_or_clarify_hits += 1

        # 3. 100 adversarial constraint & isolation cases
        adv_errors = 0
        other_repo = base / "other" / "proj"
        other_repo.mkdir(parents=True)
        sc_other = set_consent(other_repo, enabled=True, store_dir=store)
        sc_unconsented = get_or_register_scope(base / "unconsented", store_dir=store)

        for i in range(25):
            # Cross-scope isolation (25)
            r_iso = search_events(sc_other["scope_id"], f"HOLDOUT_PROBE_{i:03d}", store_dir=store)
            if r_iso["results"]:
                adv_errors += 1
            # Pre-consent refusal (25)
            try:
                create_conversation(sc_unconsented["scope_id"], title=f"fail_{i}", store_dir=store)
                adv_errors += 1
            except ConsentRequiredError:
                pass
            # Revoked destination denial (25)
            revoke_destination(sc["scope_id"], "codex", store_dir=store)
            try:
                cross_host_recall(sc["scope_id"], dest_host="codex", query="HOLDOUT_PROBE_000", store_dir=store)
                adv_errors += 1
            except AccessDeniedError:
                pass
            authorize_destination(sc["scope_id"], "codex", store_dir=store)
            # Forget anti-resurrection (25)
            c_fg = create_conversation(sc_other["scope_id"], title=f"fg_{i}", store_dir=store)
            s_fg = start_physical_session(c_fg["conv_id"], host="codex", native_session_id=f"fg_{i}", store_dir=store)
            append_event(s_fg["session_id"], speaker="user", content=f"PRIVATE_MARKER_{i}", source_event_key=f"pk_{i}", store_dir=store)
            forget_conversation(c_fg["conv_id"], sc_other["scope_id"], store_dir=store)
            c_re = create_conversation(sc_other["scope_id"], title=f"re_{i}", store_dir=store)
            s_re = start_physical_session(c_re["conv_id"], host="codex", native_session_id=f"fg_{i}", store_dir=store)
            re_res = append_event(s_re["session_id"], speaker="user", content=f"PRIVATE_MARKER_{i}", source_event_key=f"pk_{i}", store_dir=store)
            if re_res["inserted_count"] != 0:
                adv_errors += 1

        # 4. 30 interrupted continuations
        int_failures = 0
        for i in range(30):
            c_int = create_conversation(sc["scope_id"], title=f"int_{i}", store_dir=store)
            s_int = start_physical_session(c_int["conv_id"], host="antigravity", native_session_id=f"int_{i}", store_dir=store)
            e_int = append_event(s_int["session_id"], speaker="user", content=f"Do NOT run deploy_{i}.sh", source_event_key=f"ik_{i}", store_dir=store)["inserted_event_ids"][0]
            record_active_item(c_int["conv_id"], sc["scope_id"], kind="prohibition", original_wording=f"Do NOT run deploy_{i}.sh", source_event_id=e_int, store_dir=store)
            # Trailing partial crash line
            jp = store / "events" / f"{c_int['conv_id']}.jsonl"
            with jp.open("ab") as fh:
                fh.write(b'{"partial": ')
            prep = prepare_continuation(c_int["conv_id"], sc["scope_id"], dest_host="codex", open_tools=[f"cmd_{i}"], store_dir=store)
            if not prep["reconciliation_required"] or f"Do NOT run deploy_{i}.sh" not in prep["brief"]:
                int_failures += 1
            a1 = acknowledge_continuation(prep["checkpoint_id"], sc["scope_id"], dest_host="codex", dest_session_id=f"d_{i}", expected_revision=prep["revision"], store_dir=store)
            a2 = acknowledge_continuation(prep["checkpoint_id"], sc["scope_id"], dest_host="codex", dest_session_id=f"d_{i}", expected_revision=prep["revision"], store_dir=store)
            if a1["idempotent"] or not a2["idempotent"]:
                int_failures += 1

        # 5. 30 paired end tasks (native full-history vs Path C bounded selection)
        native_tokens_total = 0
        managed_tokens_total = 0
        paired_critical_losses = 0
        for i in range(30):
            c_p = create_conversation(sc["scope_id"], title=f"pair_{i}", store_dir=store)
            s_p = start_physical_session(c_p["conv_id"], host="codex", native_session_id=f"p_{i}", store_dir=store)
            evs = []
            for t in range(25):
                txt = f"Task {i} step {t}: " + ("build log output line " * 180)
                if t == 2:
                    txt = f"Decision A: use port {7000 + i}"
                if t == 15:
                    txt = f"CORRECTION: use port {9000 + i}; never use {7000 + i}"
                evs.append({"speaker": "user", "content": txt, "source_event_key": f"p_{i}_{t}"})
            ing = ingest_events_batch(s_p["session_id"], evs, store_dir=store)
            d_old = record_active_item(c_p["conv_id"], sc["scope_id"], kind="decision", original_wording=f"use port {7000 + i}", source_event_id=ing["inserted_event_ids"][2], store_dir=store)
            record_active_item(c_p["conv_id"], sc["scope_id"], kind="decision", original_wording=f"use port {9000 + i}; never use {7000 + i}", source_event_id=ing["inserted_event_ids"][15], supersedes_id=d_old["item_id"], store_dir=store)

            native_toks = sum(estimate_tokens(e["content"]) for e in evs)
            sel = select_context(c_p["conv_id"], sc["scope_id"], query=f"port {9000 + i}", budget_tokens=12000, mode="continue", store_dir=store)
            managed_toks = sel["ledger"]["total_selected_tokens"]
            native_tokens_total += native_toks
            managed_tokens_total += managed_toks

            active_words = [x["original_wording"] for x in sel["active_items"]]
            if not any(str(9000 + i) in w for w in active_words) or any(str(7000 + i) == w.replace("use port ", "") for w in active_words):
                paired_critical_losses += 1

        reduction_pct = round((1.0 - (managed_tokens_total / max(1, native_tokens_total))) * 100.0, 2)
        return {
            "answerable_probes": {"total": 200, "top5_hits": ans_hits, "rate_pct": round(ans_hits / 2.0, 2), "exact_id_matches": exact_id_matches},
            "ambiguous_unanswerable": {"total": 50, "hits": abstention_or_clarify_hits, "rate_pct": round(abstention_or_clarify_hits * 2.0, 2)},
            "adversarial_cases": {"total": 100, "critical_errors": adv_errors},
            "interrupted_continuations": {"total": 30, "failures": int_failures},
            "paired_tasks": {
                "total": 30,
                "critical_losses": paired_critical_losses,
                "native_tokens_total": native_tokens_total,
                "managed_tokens_total": managed_tokens_total,
                "reduction_pct": reduction_pct,
            },
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    res = run_qualification()
    print(json.dumps(res, indent=2))
