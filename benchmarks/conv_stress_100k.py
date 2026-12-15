"""Oldhand 1.0 100,000-event local overhead and stress benchmark (D27)."""

from __future__ import annotations

import json
from pathlib import Path
import resource
import tempfile
import time

from oldhand.conv_search import search_events
from oldhand.conversations import (
    _init_meta_db,
    create_conversation,
    ingest_events_batch,
    set_consent,
    start_physical_session,
)
from oldhand.selector import select_context


def run_stress_100k() -> dict:
    with tempfile.TemporaryDirectory(prefix="oldhand-100k-") as tmp:
        base = Path(tmp)
        store = base / "store"
        repo = base / "proj"
        repo.mkdir()
        sc = set_consent(repo, enabled=True, store_dir=store)

        t_ing0 = time.perf_counter()
        conv_ids = []
        for c in range(10):
            conv = create_conversation(sc["scope_id"], title=f"c_{c}", store_dir=store)
            conv_ids.append(conv["conv_id"])
            sess = start_physical_session(conv["conv_id"], host="codex", native_session_id=f"s_{c}", store_dir=store)
            for b in range(10):
                batch = [
                    {
                        "speaker": "user" if i % 2 == 0 else "assistant",
                        "content": f"STRESS_C{c}_B{b}_E{i} module_{i%20}.py PRIVATE_MARKER_BODY_NEVER_IN_RECEIPT",
                        "source_event_key": f"k_{c}_{b}_{i}",
                    }
                    for i in range(1000)
                ]
                ingest_events_batch(sess["session_id"], batch, store_dir=store)
        ingest_s = round(time.perf_counter() - t_ing0, 3)

        # Cold start query
        t_c0 = time.perf_counter()
        cold_res = search_events(sc["scope_id"], "STRESS_C5_B5_E500", limit=5, store_dir=store)
        cold_ms = round((time.perf_counter() - t_c0) * 1000.0, 3)

        # Warm 1,000 queries (900 search_events + 100 select_context)
        warm_latencies: list[float] = []
        for q in range(1000):
            c = q % 10
            b = (q // 10) % 10
            e = (q * 7) % 1000
            t0 = time.perf_counter()
            if q % 10 == 0:
                select_context(conv_ids[c], sc["scope_id"], query=f"STRESS_C{c}_B{b}_E{e}", budget_tokens=12000, mode="shadow", store_dir=store)
            else:
                search_events(sc["scope_id"], f"STRESS_C{c}_B{b}_E{e}", limit=5, store_dir=store)
            warm_latencies.append((time.perf_counter() - t0) * 1000.0)

        warm_sorted = sorted(warm_latencies)
        p50 = round(warm_sorted[499], 3)
        p95 = round(warm_sorted[949], 3)
        p99 = round(warm_sorted[989], 3)

        # Disk usage
        events_bytes = sum(p.stat().st_size for p in (store / "events").glob("*.jsonl"))
        meta_bytes = (store / "meta.db").stat().st_size if (store / "meta.db").exists() else 0
        index_bytes = (store / "index.db").stat().st_size if (store / "index.db").exists() else 0

        # Diagnostic privacy: verify planted body marker never appears in receipts
        meta = _init_meta_db(store)
        try:
            leaks = meta.execute(
                "SELECT COUNT(*) FROM receipts WHERE payload_json LIKE '%PRIVATE_MARKER_BODY_NEVER_IN_RECEIPT%'"
            ).fetchone()[0]
        finally:
            meta.close()

        rss_mb = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024), 2)
        return {
            "total_events": 100000,
            "ingest_seconds": ingest_s,
            "ingest_events_per_sec": round(100000 / max(0.001, ingest_s), 1),
            "cold_query_ms": cold_ms,
            "cold_hits": len(cold_res["results"]),
            "warm_1000_queries_ms": {"p50": p50, "p95": p95, "p99": p99},
            "disk_bytes": {"events_jsonl": events_bytes, "meta_db": meta_bytes, "index_db": index_bytes},
            "peak_rss_mb": rss_mb,
            "receipt_privacy_leaks": leaks,
        }


if __name__ == "__main__":
    print(json.dumps(run_stress_100k(), indent=2))
