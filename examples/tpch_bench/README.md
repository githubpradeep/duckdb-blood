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

## Current readiness (SF 0.01, 5s per-query timeout)

Initial harness run — **8/22 matched**, 12 timeouts, 2 errors:

| Result | Queries |
|---|---|
| MATCH | Q01, Q06, Q11, Q12, Q13, Q14, Q15, Q16 |
| TIMEOUT (>5s) | Q02, Q03, Q04, Q05, Q07, Q08, Q09, Q10, Q18, Q19, Q20, Q21 |
| ERROR | Q17 (`internal: outer column index out of range`), Q22 (`expected ')', found 'FROM'`) |

The TPC-H harness exposes real gaps (correlated subqueries over multi-way
joins, complex join plans, some SQL syntax). Until those are fixed, performance
claims should be scoped to the custom OLAP Arena workload; use this harness for
TPC-H progress measured against all 22 official queries.
