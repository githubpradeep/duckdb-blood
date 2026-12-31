# DuckDB benchmark suite runner for duckblood

This directory runs **official DuckDB benchmark definitions** from the upstream
DuckDB checkout (`../duckdb/benchmark/**/*.benchmark`) against both DuckDB CLI
and duckblood CLI.

## Sources studied

- DuckDB 1.4 performance benchmarks guide: uses TPC-H data (generated via the
  DuckDB `tpch` extension) and the LDBC BI SF300 Comment table (20 GB `.tar.zst`
  / 4 GB Parquet). The guide explicitly says these are not official TPC/LDBC
  results.
- DuckDB 2.0 developer benchmark guide: DuckDB's benchmark suite consists of
  `.benchmark` files with `init` / `load` / `run` / `result` sections and a
  `benchmark_runner` that executes them. This runner consumes those official
  files directly (without modifying them).
- DuckDB blog “Benchmarking Ourselves over Time”: H2O.ai group-by/join
  benchmarks at 5 GB and 50 GB scale, plus import/export and window-function
  benchmarks.

## What was run

### TPC-H

The official 22 queries and official dbgen data are covered by
[`../tpch_bench/`](../tpch_bench/README.md):

- SF 0.01: **22/22 results match DuckDB**; **21/22 match upstream answer CSVs**
  (Q11 is a DuckDB v2.0.1 extension-vs-answer baseline difference affecting
  both engines equally).
- Includes multi-way joins, correlated subqueries, a scalar subquery, window
  functions, `EXTRACT`, `SUBSTRING`, and `DATE` filters.

### Official DuckDB microbenchmarks

Run from the repository root:

```sh
examples/duckdb_bench/run_bench.py \
  --max-load-cells 200000 --timeout 5
```

The runner parses each upstream `.benchmark` file, executes its `init`/`load`
SQL once in fresh DuckDB and duckblood databases, then runs its `run` query
through both CLIs and compares result rows. It skips files using
`template`/`include`/`require` or loads larger than `--max-load-cells`.

Latest run: **117 benchmarks executed**, 438 skipped (templates/includes/
external dependencies or too-large loads):

- **11 MATCH** (ordinary result comparison)
- **1 EXPLAIN_OK** (`optimizer/correlated_exists_planning`; plan output is not
  row-compared)
- **0 MISMATCH**
- **22 duckblood errors** — primarily unsupported DuckDB functions/features:
  `repeat`, `strlen`, `write_log`, `SETSEED`, `POW`, `INT32` type names,
  lambdas/list comprehensions, `checkpoint`, `CALL`, `ENUM (SELECT ...)`,
  `ASOF JOIN`, `SEMI/ANTI` syntax, `FROM`-first syntax, and window/aggregate
  `ORDER BY` inside functions.
- **25 timeouts** at a 5s per-query/load limit, including
  `join/blockwise_nl_join_global_dictionary` (DuckDB 200ms),
  `join/range_join`, `join/range_join_big_result`,
  `window/window_sum` (duckblood 2.5s vs DuckDB 70ms when run alone),
  pushdown/logger/order benchmarks with large loads.
- **29 DuckDB/runner errors** — mostly upstream benchmark SQL using syntax or
  functions newer than the bundled DuckDB CLI v2.0.1, plus a few runner parser
  limitations (e.g. `EXPLAIN` metadata, `PREPARE ... FROM query(getvariable(...))`,
  `match_recognize`, compression benchmarks).

Matched microbenchmarks include:
`catalog/add_column_empty`, `join/many_inner_joins`, `join/many_left_joins`,
`list/list_extract`, `list/list_value_nested_list`, `list/unnest`,
`list/unnest_constant_range`, `list/unnest_constant_varchar_range`,
`optimizer/many_distinct_aggregates`, `view/many_values`,
`window/window_sum`.

## Not run locally (dataset / scale)

- **LDBC BI SF300** (20 GB CSV archive / 4 GB Parquet) from the 1.4 benchmark
  guide — too large for a local run.
- **H2O.ai 5 GB/50 GB** benchmark from the 2024 “benchmarks over time” blog —
  external multi-GB dataset and export-to-Arrow/Pandas workflows; not available
  locally.
- **ClickBench** and the full microbenchmark suite's large-load, compression,
  logger, lambda, and list-heavy workloads — the runner supports them, but this
  run used `--max-load-cells 200000` to keep the run local.

## Notes

- Timings here are **CLI end-to-end** (process startup + database load + query),
  matching the existing terminal demo; DuckDB's `benchmark_runner` reports
  in-process query timings and is not directly comparable.
- This runner executes official benchmark definitions; it is not a replacement
  for DuckDB's C++ `benchmark_runner`, and skipped/failed benchmarks are
  reported rather than hidden.
