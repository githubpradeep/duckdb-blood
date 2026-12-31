# Differential fuzzer — DuckDB CLI vs duckblood CLI

Seeded random SQL differential testing over an identical NULL-heavy dataset.
The goal is to find **wrong results**, one-sided errors, traps, and timeouts
outside the fixed TPC-H/OLAP query sets.

## How it works

1. Builds the same three small tables (`t1`, `t2`, `t3`) with NULLs, duplicate
   join keys, negative numbers, dates, booleans, and strings in both DuckDB and
   duckblood persistent databases.
2. Generates random SQL from the supported subset:
   - projections, filters, arithmetic, `CASE`, `COALESCE`, string functions
   - `IN`, `BETWEEN`, `LIKE`, `IS NULL`, `AND`/`OR`
   - `GROUP BY`, `HAVING`, aggregates, `DISTINCT`
   - `JOIN` / `LEFT JOIN`
   - CTEs, uncorrelated scalar/`IN` subqueries, correlated `EXISTS`
3. Runs both CLIs and compares cells with numeric tolerance; unordered queries
   compare as multisets, deterministic `ORDER BY` queries compare in order.
4. Writes failing SQL with both result sets to `out/failures.json`; the full
   run is in `out/last_run.json`.

## Usage

```sh
examples/differential_fuzz/run_fuzz.py --queries 100 --seed 1
examples/differential_fuzz/run_fuzz.py --queries 500 --seed 42 --timeout 5
```

Options: `--duckblood`, `--duckdb-cli`, `--out`, `--queries`, `--seed`,
`--timeout`, `--rebuild`.

Latest runs (seeds 2–8, 150–200 queries each): **1,100/1,100 generated queries
matched** (0 mismatches, 0 one-sided errors, 0 timeouts). This generator is a
first pass; it does not yet generate window functions, all scalar/date edge
cases, or DML/transaction sequences.
