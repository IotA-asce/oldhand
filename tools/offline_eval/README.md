# Oldhand Privacy-Preserving Offline Evaluation

Run retrieval comparisons (`legacy` vs `default`) against a local archive without modifying the source directory, without retaining temporary indexes, and without exporting identifying information.

## Usage

```bash
# 1. Dry run (validates inputs and environment; makes no copies or indexes)
PYTHONPATH=src python3 tools/offline_eval/run_offline_eval.py \
  --source /path/to/archive --queries /path/to/queries.json --dry-run

# 2. Full offline evaluation with reviewed aggregate-only export
PYTHONPATH=src python3 tools/offline_eval/run_offline_eval.py \
  --source /path/to/archive --queries /path/to/queries.json \
  --export /path/to/aggregate_report.json
```

## Privacy Guarantees
- Source files are opened read-only; `.oldhand/` and `.git/` are never copied or mutated.
- All indexing and scoring happen inside a disposable temporary directory deleted in `finally`.
- Exported JSON contains only aggregate counts, recall/MRR/latency metrics, and anonymized slices (`>= 5` queries; smaller slices are suppressed). Zero queries, paths, titles, record IDs, excerpts, credentials, raw logs, or archive fingerprints are exported.
