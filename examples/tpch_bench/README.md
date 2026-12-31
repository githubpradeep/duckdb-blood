# TPC-H benchmark harness — DuckDB CLI vs duckblood CLI

This is the **industry-standard-benchmark track** for duckblood. The
`examples/olap_arena/` four-query demo is a custom showcase and is **not**
TPC-H, TPC-DS or ClickBench.

## Provenance

- **Benchmark:** TPC-H (Decision Support benchmark definition, 22 queries).
- **Queries:** unmodified official query files from the upstream DuckDB checkout:
  `../duckdb/extension/tpch/dbgen/queries/q01.sql` … `q22.sql`.
- **Data generator:** DuckDB's `tpch` extension (`CALL dbgen(sf=...)`), which
  wraps the official TPC-H dbgen generator. Default scale factor is `0.01`
  (60,175 lineitem rows) so the harness is practical on a laptop; use
  `--scale 0.1`/`1` for larger runs.
- **Fairness:** both engines load the **same generated CSV bytes** into their
  own persistent databases. Both run as separate CLI processes per query. Query
  text is not modified or filtered: all 22 TPC-H queries are attempted and every
  timeout/error/mismatch is reported.
- **Official answers:** when the upstream checkout has
  `extension/tpch/dbgen/answers/sf<scale>/qNN.csv`, results are also compared
  against the official TPC-H answer files for both engines (use
  `--no-official` to skip). Current SF 0.01 run: **22/22 DuckDB matches**, and
  **21/22 official-answer matches**; Q11 differs between the DuckDB CLI v2.0.1
  `tpch` extension's generated data and the upstream answer CSV for both
  engines (reported as `official=BASELINE-DIFF`, not a duckblood mismatch).

This is a self-run TPC-H implementation check, not a certified/audited TPC-H
benchmark result under the TPC's formal pricing and ACID rules.

## Run

Requires the DuckDB CLI (the demo venv has one, or set `DUCKDB_CLI=...`):

```sh
cd duckblood
examples/tpch_bench/run_tpch.py                  # all 22 queries, SF 0.01, 10s timeout
examples/tpch_bench/run_tpch.py --only 1,6,14    # quick subset while developing
examples/tpch_bench/run_tpch.py --scale 0.1 --timeout 30
```

Options: `--duckblood`, `--duckdb-cli`, `--upstream`, `--queries`, `--data`,
`--out`, `--scale`, `--timeout`, `--only`.

Generated data/databases live under `examples/tpch_bench/{data,out}/` and are
untracked.

## Current readiness (SF 0.01, 10s per-query timeout)

Latest harness run — **22/22 matched, 0 mismatch, 0 timeout, 0 error** against the
DuckDB CLI (same generated CSV data, unmodified official queries):

- All 22 queries finish in roughly 65–170ms each including CLI process startup.
  The former correlated-subquery outliers are now Q04 (~100ms), Q20 (~167ms),
  Q21 (~140ms), and Q22 (~131ms), after decorrelating equality-correlated
  `EXISTS`/`NOT EXISTS` filters into hash semi/anti joins and replacing
  correlated scalar aggregates with cached keyed grouped lookups.
- DuckDB CLI is roughly 33–40ms per query including process startup; a 22/22
  result match is a correctness/coverage pass, not TPC-H performance parity or
  a certified TPC-H benchmark result.

Fixes that took TPC-H from 8/22 to 22/22: cross-join/comma-join equality
extraction into hash joins, WHERE-driven join ordering, correlated-subquery
span handling during filter pushdown, partial filter pushdown through column
projections, short-circuit boolean evaluation, cached uncorrelated `IN`/`EXISTS`
subqueries, OR-common join key extraction (Q19), standard `substring(x FROM a
FOR b)` parsing (Q22), and DATE casts for TPC-H CSV columns in the harness.
Subsequent performance work added semi/anti-join decorrelation for correlated
`EXISTS`/`NOT EXISTS` predicates with residual conditions (Q21) and one-time
grouped keyed scalar aggregate lookup for correlated scalar aggregates (Q04/Q20).
