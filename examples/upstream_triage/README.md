# Upstream DuckDB sqllogictest triage

Runs duckblood's sqllogictest runner against individual files from the
unmodified upstream DuckDB test corpus (`../duckdb/test/sql/**/*.test`) and
classifies each file in a separate process so a trap or hang cannot stop the
sweep.

## Usage

```sh
# all files (6,185 in a full DuckDB checkout); can take a while
examples/upstream_triage/run_triage.py --jobs 8 --timeout 5

# a directory subset
examples/upstream_triage/run_triage.py --root ../duckdb/test/sql/subquery --jobs 8 --timeout 3

# first N files for a quick smoke run
examples/upstream_triage/run_triage.py --limit 100 --jobs 4 --timeout 3
```

Result statuses:

- `PASS` — runner completed with 0 failed cases
- `FAIL` — runner completed with failed cases (unsupported SQL, result mismatch,
  expected-error mismatch, etc.; `failures` stores the first five `FAIL:` lines)
- `TIMEOUT` — exceeded the per-file timeout
- `CRASH` — non-zero process exit without a runner report (for example a Blood
  trap; stderr/backtrace is preserved)

The JSON report is written to `out/triage.json` with totals for files, cases
passed/failed/skipped, and per-file details.

## Findings from the first sweep

- `test/sql/optimizer` (211 files): 20 PASS, 181 FAIL, 10 TIMEOUT, 0 CRASH
- `test/sql/subquery` (130 files): 33 PASS, 97 FAIL, 0 TIMEOUT, 0 CRASH

The initial sweep found two real traps, both fixed with regression coverage in
`eval.blood`:

- `optimizer/substring_zonemap_pruning.test`: `utf8_boundary` trap because
  substring/string-slice indexed bytes instead of UTF-8 characters (fixed in
  `eval.blood`; now fails only on unsupported `EXPLAIN ANALYZE`/zonemap
  behavior).
- `subquery/any_all/any_all_nested_key_types.test`: `integer_overflow` trap
  comparing timestamps to extreme dates (fixed with overflow-safe date
  conversion in `types.blood`).

Most `FAIL` entries are currently expected unsupported SQL/features (for
example `EXPLAIN ANALYZE`, aggregate state export, `VARIANT`, `ANY/ALL`
subquery syntax), not confirmed wrong results. The JSON report lets us triage
those separately from true traps/mismatches.
