# Performance Goal — make duckblood fast on OLAP Arena

**Goal statement:** Make duckblood **at least 10× faster** on the OLAP Arena
workloads while preserving exact DuckDB result parity, the existing SQL subset,
and every current test. Stretch goal: **25× faster** and a low-single-digit
speed gap to the DuckDB CLI on the same queries.

This is an optimisation goal for the real engine, not a benchmark rewrite:
same dataset, same SQL, same CLI path, same result verification, and honest
timings. Speedups must come from better execution and storage, not from
result caching or special-casing the demo queries.

## Baseline (200,000 sales rows, prebuilt persistent databases)

Terminal CLI capture (`examples/olap_arena/out/terminal_results.json`):

| Query | DuckDB CLI | duckblood CLI | Speed gap |
|---|---:|---:|---:|
| filter_group_aggregate | 0.062s | 2.292s | 37.2× |
| multi_join_aggregate | 0.054s | 5.454s | 101.4× |
| cte_window_rank | 0.048s | 1.287s | 26.8× |
| subquery_case_agg | 0.047s | 2.405s | 51.1× |
| **total** | **0.210s** | **11.438s** | **47.7× geomean** |

Dashboard harness (`examples/olap_arena/out/results.json`), for reference:

- duckblood total: 8.628s; DuckDB total: 0.010s; geomean gap: 793.9×.
- All 4/4 result sets match exactly in both harnesses.

## Target (this performance phase)

| Metric | Baseline | Target | Stretch |
|---|---:|---:|---:|
| Terminal CLI duckblood total | 11.438s | **≤ 1.15s (10×)** | ≤ 0.46s (25×) |
| Terminal CLI geomean gap | 47.7× | **≤ 5×** | ≤ 2× |
| Dashboard duckblood total | 8.628s | **≤ 0.86s (10×)** | ≤ 0.35s (25×) |
| Result parity | 4/4 MATCH | 4/4 MATCH | 4/4 MATCH |

Per-query terminal budgets for the 10× target:

- `filter_group_aggregate`: ≤ 0.229s
- `multi_join_aggregate`: ≤ 0.545s
- `cte_window_rank`: ≤ 0.129s
- `subquery_case_agg`: ≤ 0.241s

## Benchmark scope note

OLAP Arena is a custom four-query showcase, not an industry-standard benchmark.
The TPC-H harness in [`examples/tpch_bench/`](examples/tpch_bench/README.md)
runs the unmodified official 22 queries from the upstream DuckDB checkout on
DuckDB dbgen data and reports every match/timeout/error. Latest run at SF 0.01
with a 10s timeout: **22/22 matched** against DuckDB CLI; the slowest query is
now roughly 0.17s including CLI startup versus roughly 0.04s for DuckDB CLI,
after semi/anti-join decorrelation and keyed scalar aggregate caching. This is
a self-run readiness harness, not a certified TPC-H benchmark result.

## Status — achieved + faster than DuckDB CLI (2026-12-31)

Phase 2 goal: **beat the DuckDB CLI on the same OLAP Arena workload**.

Terminal CLI (`examples/olap_arena/out/terminal_results.json`, warm run):

| Query | DuckDB CLI | duckblood CLI | duckblood/DuckDB | Result |
|---|---:|---:|---:|---|
| filter_group_aggregate | 0.0348s | 0.0275s | **0.79× (faster)** | MATCH |
| multi_join_aggregate | 0.0369s | 0.0310s | **0.84× (faster)** | MATCH |
| cte_window_rank | 0.0404s | 0.0389s | **0.96× (faster)** | MATCH |
| subquery_case_agg | 0.0371s | 0.0358s | **0.96× (faster)** | MATCH |
| **total** | **0.1492s** | **0.1332s** | **0.89× geomean (faster)** | **4/4 MATCH** |

- duckblood total improved **11.438s → 0.133s (86× faster)** versus the
  original baseline; geomean time ratio **47.7× → 0.89×** (duckblood now
  faster than DuckDB CLI on every query in this run).
- Dashboard harness (`examples/olap_arena/out/results.json`): duckblood CLI
  still runs one process per query (0.143s total) versus DuckDB in-process
  (0.009s total); DuckDB in-process remains much faster — this is an
  in-process-vs-CLI gap, not a result mismatch.
- Correctness verification: 297 Blood tests passing, 984 curated sqllogictest
  cases passing, 308 upstream files / 3,380 cases passing, `blood check` ok,
  `blood lint` exit 0 with 0 warnings, `blood build` ok, upstream `duckdb/`
  untouched.

Key changes that produced the speedup:

- Persistent snapshots moved to the `DBLD10` columnar format (per-column
  varint-encoded primitives, null bitmaps only when needed; legacy `DBLD9`
  remains readable), shrinking the demo database from ~14.7 MB to ~2.7 MB and
  removing the full snapshot copy on load.
- Row-group size raised from 4 to 2048 rows; table scans and decoder writes
  bypass per-row validation/cast/Value boxing.
- CLI skips checkpointing read-only queries; query execution skips full
  database snapshots for read-only statements; uncorrelated scalar subqueries
  are evaluated once and cached for the statement.
- Hash joins specialise single BIGINT keys with native `i64` hash tables and
  skip redundant equality re-checks; direct-column projections clone columns
  instead of evaluating per row.
- Aggregation/grouping reuses key buffers and avoids per-row key vectors;
  filter pushdown now passes through column projections and recursively
  through join trees; cost statistics use bounded sampling and typed integer
  scans; column copying avoids intermediate `Value` boxing; window/sort
  comparators stop cloning sort rows per comparison.
- Phase 2 (closing the remaining gap): bulk column append copies, fused
  filter+scan fast paths for simple predicates, selection-vector materialization
  for filters and inner joins, typed group-key maps (`i64`, `str`, two-key
  structs), raw integer accumulator updates, type-aware vector reservation
  instead of allocating every backing vector per column, and faster varint
  column decoding with inlined hot readers.

## Guardrails / definition of done

- Exact ordered result rows still match DuckDB on 4/4 OLAP Arena queries.
- `BLOOD_TEST_TIMEOUT_MS=600000 blood test`: 297 passing tests.
- Curated sqllogictest suite: 984 cases passing.
- Upstream selected sqllogictest suite: 308 files / 3,380 executed cases passing.
- `blood check`, `blood lint` (0 warnings), and `blood build` all pass.
- Only files under `duckblood/` are modified; `git -C ../duckdb status --short` stays empty.
- Engine core stays free of `Fs`; external I/O stays in the CLI/host layer.
- No changing the demo dataset, SQL, verification rules, or timing methodology to flatter results.
- Memory usage must not regress badly; record peak RSS alongside timings once profiling exists.

## Work plan

1. **Measure first.** Add stage-level timing/profiling for parse, bind, plan,
   scan/decode, join, aggregate, window, sort, and output. Keep a saved baseline
   result and a repeatable perf command.
2. **Kill per-row overhead.** Remove avoidable allocations, string copies,
   boxing/box value churn, redundant expression evaluation, and full-row
   materialisation where column projection is enough.
3. **Optimise the operators in time order.** Start with the multi-way hash join
   (48% of baseline), then subquery/aggregate, filter/group-by, and window rank.
   Improve hash-table sizing/probing, build-side key extraction, aggregate
   updates, and repeated scans.
4. **Compact the data path.** Prefer columnar batches/flat primitive arrays,
   compact string representation/interning where useful, and reduce per-value
   heap traffic. Move the hot path toward vectorised batch processing instead of
   row-at-a-time interpretation.
5. **Checkpoint and verify.** After each meaningful optimisation batch, rerun
   the correctness suites and re-record terminal/dashboard timings. Keep only
   changes that are both correct and measurably faster.

## Non-goals for now

- Full DuckDB SQL/function/catalog parity or file-format compatibility.
- Production readiness, security hardening, or matching DuckDB's mature
  vectorised C++ engine feature-for-feature.
- Parallel execution unless the Blood runtime supports it safely without
  compromising correctness or the portability story.
