# Metrics

Every number in this repository came from one archive. That is the honest
limit of what is known about Oldhand, and the only way past it is archives that
are not this one.

So Oldhand measures itself, in a form that is safe to hand to a stranger.

## What happens automatically

Archive commands record or update one snapshot per day in `metrics/daily.jsonl`
after the command finishes. If the snapshot write fails, the command still works.
Offline guides and setup previews do not need or create archive metrics.

This is automatic on purpose. Daily metrics that depend on someone remembering
to run a command are not daily metrics.

## Looking at it

```bash
oldhand metrics          # today, at a glance
oldhand metrics --full   # plus findability and eval, several hundred searches
oldhand metrics --since 2026-11-01 --until 2026-11-14
```

Historical example from 0.4.2 (the unreleased source clarifies these labels below):

```
oldhand 0.4.2   2026-09-15T00:59:42+05:30

  records            293 across 4 collection(s)
  index rows         3751 (12.8 per record)
  record tokens      p50 2070  p90 5704  max 13439
  summary chars      p50 335  thin 0
  critical share     4/293 (1%)

  searches           47 over 9 day(s) (5.2/day)
  found nothing      6%
  archive coverage   31% of records returned at least once
  open rate          22% of returned records were opened
```

Retrieval totals default to the **available retrieval log**. Supply both
`--since` and `--until` in `YYYY-MM-DD` format to count only valid events
within that inclusive window. Dates use each event's recorded calendar date.
Archive shape and `--full` scores describe the current archive. Retrieval
metrics describe observed activity.

- **searches per day** near zero means nothing reaches for it, and ranking
  quality is then irrelevant;
- **found nothing** above roughly 15% means queries and records are using
  different vocabulary;
- **coverage** is the share of currently indexed records returned in scope;
- **distinct open rate** is the fraction of distinct returned records that also
  have a show event in scope. This measures distinct records, and it includes
  direct opens by ID.

The unreleased source prints exact empty-search and distinct-open numerators
and denominators. Rates retain their precision in JSON; a nonzero rate smaller
than 0.01% prints `<0.01%` instead of an exact zero. An unavailable denominator
prints `N/A`, while no searches yields a null rate in the snapshot.

Read coverage patiently. Early on it only means "nobody has asked yet", which
is why `oldhand usage` withholds its never-retrieved verdict until 50 searches.

### Daily snapshot coverage

Oldhand counts calendar days with a valid saved snapshot and lists gaps as
unknown coverage. A gap can be an idle day or a day with incomplete history.
An explicit range includes gaps at either end. With no range, coverage spans
the earliest and latest saved snapshots. With no saved snapshots and no range,
there is no known coverage period. The report reads saved history before the
usual end-of-command update for today's date.

## Sharing it

```bash
oldhand metrics --export mine.json
oldhand metrics --since 2026-11-01 --until 2026-11-14 --export fortnight.json
```

Then send the file. That is the whole protocol.

### What it contains

Counts, rates, percentiles and scores. Specifically:

- archive shape: record and collection counts, collection **sizes**, index
  rows, token and summary-length percentiles, distributions across every
  schema dimension
- retrieval: searches, shows, active days, empty-search count/rate, coverage,
  distinct returned/opened record counts, distinct open rate, rendered output
  tokens (`search_output_tokens`, `show_output_tokens`, `total_output_tokens`),
  legacy event unknown counts (`events_without_output_tokens`), budgeted and
  truncated event counts, partial shows, and search-to-show attributions
- feedback: aggregate counts and useful rate (`judgments`, `raw_events`,
  `corrections`, `useful_rate`, `by_label`, `by_sufficiency`,
  `by_changed_task`, `by_judge`) without `event_id`s or free-form notes
- health: findability, thin summaries, invalid records
- eval scores, if you keep an eval set
- Oldhand version, Python version, operating system name

### Export versions

New snapshots use `schema: 2`, and new bundles use `metrics_schema: 2`. The
additive retrieval fields include `zero_result_searches`,
`distinct_records_opened`, `search_output_tokens`, `show_output_tokens`,
`total_output_tokens`, `events_with_output_tokens`,
`events_without_output_tokens`, `budgeted_events`, `truncated_events`,
`partial_shows`, and `attributed_shows`, along with content-free `feedback`
aggregates. Legacy retrieval events without `output_tokens` stay explicitly
counted under `events_without_output_tokens` rather than being guessed from
current record sizes. Schema-1 daily snapshots, including the legacy
`lore_version` spelling, remain readable and retain their original fields in
exported history. Export does not rewrite old history to add missing counters.

The additive provenance fields are `log_available`, `valid_events`,
`malformed_events`, `blank_lines`, `first_event_date`, and `last_event_date`.
Missing and present-but-empty logs are distinguished. Bounds use the earliest
and latest accepted calendar-date prefixes in scope, regardless of file order
or timezone offset.
Date-only legacy events remain accepted. A valid event has search/show action,
a real ISO calendar-date prefix, and a list of string returned IDs. Blank lines
are separate from malformed JSON, non-object rows, unsupported actions and
invalid shapes/dates. Legacy rows with ignored extra fields are supported.
No accepted events means null bounds, including an all-malformed log.
The CLI prints these counts and bounds even when there were no searches.

Bundles add `snapshot_coverage` with `start_date`, `end_date`, `calendar_days`,
`snapshot_days`, `unknown_days` and inclusive `missing_ranges`. Dates and day
totals that require an unknown period are null. When a range is requested,
`history` contains only saved snapshots within it, and `days` counts those rows.
`observation_window` records the requested dates and retrieval metrics computed
from valid events in the window. `latest` retains current archive statistics and
available-log totals. Its malformed and blank counts apply to the whole log
because those rows have no reliable event date.

### What it never contains

Record titles, ids, paths, summaries, bodies. Query text. Topic names.
Collection names. File names, usernames, hostnames, absolute paths.

Topic and collection names are excluded specifically because they describe a
company's products and team structure more precisely than almost anything else
in an archive.

### Why you can believe that

Because it is enforced, not promised. Before writing, the export checks every
string value in the bundle against a rule: it must be a version, an ISO
date or timestamp, the platform name, a schema enum, or the fixed disclosure note.
Anything else and it refuses to write and names the offending field.

On a 293-record archive the resulting bundle contained **eleven string
values** in total. Everything else was numbers. A count cannot carry a
sentence.

The file is also plain, indented JSON, deliberately short enough to read
before you send it. A privacy guarantee nobody can verify is not a guarantee,
so read it. If you find anything in there that identifies your work, that is a
bug in Oldhand and worth reporting on its own.

## What would actually help

If you are trying Oldhand, the useful thing is two weeks of ordinary use and then
one export. Not a clean archive, not a demonstration: the real one, including
the days you forgot it existed.

The questions that cannot be answered from a single archive:

- Does the importance budget hold when the writer is not the person who
  designed the rule?
- Does the zero-result rate fall with archive size, or rise?
- Is the section-match discount right for archives whose records are short?
- What share of records does a healthy archive never retrieve? Nobody knows.
  It might be 70% and fine.
- Does anything reach for search without being told to?

The last one matters most and is the one a single archive can never answer,
because its author cannot forget that the archive exists.
