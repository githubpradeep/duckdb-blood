# DuckDB study notes and Blood mapping

Source studied: `../duckdb/` at commit `963fdefcd10` ("Keep a cast to a geometry type with a
coordinate system unbound when serializing it for storage before v2.0.0 (#30957)"). The upstream
tree has 1,757 C++ files under `duckdb/src/` (about 1.0 GB checkout), so the rewrite targets the
core query path and storage model rather than extensions and optimization breadth.

## DuckDB layers (as read)

| Layer | DuckDB evidence | What it does |
|---|---|---|
| Parser | `duckdb/src/README.md`; `duckdb/src/parser/parser.cpp` (`Parser::ParseQuery` at line 114 uses the compiled PEG grammar/tokenizer); `query_node`, `expression`, `statement`, `tableref` directories | Turns SQL text into `SQLStatement`, `QueryNode`, `Expression` and `TableRef` trees |
| Planner / binder | `duckdb/src/planner/planner.cpp:273` `Planner::CreatePlan`, which calls `binder->Bind(statement)` (lines ~283-292) and produces a logical plan; operator headers in `src/include/duckdb/planner/operator/` (`LogicalGet`, `LogicalFilter`, `LogicalProjection`, `LogicalAggregate`, `LogicalComparisonJoin`, `LogicalOrder`, `LogicalLimit`) | Resolves catalog tables, columns and types; emits a tree of logical operators |
| Optimizer | `duckdb/src/optimizer/optimizer.cpp:105` `RunOptimizer`, `:188+` `RunBuiltInOptimizers` runs passes such as `EXPRESSION_REWRITER`, `FILTER_PUSHDOWN`, `FILTER_PULLUP`, `JOIN_ORDER`, `PROJECTION_PULLUP`, `TOP_N`, statistics propagation, etc.; optimizer rules live in `src/optimizer/` (`filter_pushdown`, `expression_rewriter`, `filter_combiner`, `statistics_propagator`, ...) | Rewrites the logical plan into an equivalent, cheaper plan |
| Execution | `duckdb/src/execution/` with `expression_executor.cpp`; physical operator headers `execution/operator/filter/physical_filter.hpp`, `projection/physical_projection.hpp`, `aggregate/physical_hash_aggregate.hpp`, `join/physical_hash_join.hpp`, `order/physical_order.hpp` | Executes physical operators over `DataChunk`s; expression executor evaluates bound expressions vector-wise |
| Types & chunks | `duckdb/src/common/types` (`data_chunk`, `vector`, `value`) and `src/common/vector_operations/` | Columnar batches (`DataChunk` = vectors), typed `Value`, vectorized expression kernels |
| Catalog | `duckdb/src/catalog/` and `src/include/duckdb/catalog/` (`catalog`, `catalog_entry`, `default`) | Stores schemas/tables and resolves names for the binder |
| Storage | `duckdb/src/include/duckdb/storage/storage_info.hpp:23` `DEFAULT_ROW_GROUP_SIZE 122880ULL`; `storage/table/row_group.hpp:148` `class RowGroup`, `column_data.hpp:68` `class ColumnData`; `src/storage/table/row_group.cpp:254` `InitializeEmpty`, `:1358` `Scan`, `:1604` `Append`; `src/storage/data_table.cpp`; `src/storage/single_file_block_manager.cpp`, `checkpoint_manager.cpp`, `write_ahead_log.cpp` | Stores table data in row groups of per-column `ColumnData`, checkpoints to a block-based single file, WAL for durability |
| Transactions | `duckdb/src/transaction/duck_transaction_manager.cpp:421` `CommitTransaction`, `:670` `RollbackTransaction`; `src/include/duckdb/transaction/transaction_context.hpp:29` `TransactionContext`; `undo_buffer.cpp`, `wal_write_state.cpp` | Transaction lifecycle, undo/rollback state, commit and WAL integration |
| sqllogictest suites | DuckDB's `test/sql/**/*.test` sqllogictest files (`statement ok/error`, `query <types> [rowsort/nosort]`, `----` expected rows); our `tests/duckdb_subset.test` + `sqllogictest.blood` runner implement a runnable subset and execute unmodified upstream files directly | Reproducible differential SQL tests without copying unsupported directives (`SET`, `COPY` options, etc.) |
| SQL semantics tests | `duckdb/test/sql/order/test_order_by.test` (ORDER BY hidden columns, ordinals, multi-key, LIMIT/OFFSET); `test/sql/order/test_nulls_first.test`; `test/sql/function/operator/test_division_by_zero.test`; `test/sql/setops/test_union_order.test`; `test/sql/window/test_window_cse.test`; `test/sql/cte/` and `test/sql/setops/` directories; `src/include/duckdb/main/settings/sql.hpp:72-80` `DefaultNullOrderSetting` default `"NULLS_LAST"` | sqllogictest files define expected results and edge cases |

## What was rewritten in Blood

| DuckDB concept | Blood implementation | Notes |
|---|---|---|
| Tokenizer + PEG parser | `ast.blood` scanner + `parser.blood` hand-written Pratt/recursive-descent parser | No parser generator dependency; covers the SQL surface in README. Expressions, statements and queries are arenas (`ExprArena`, `QueryArena`) instead of owning `unique_ptr` trees. `QueryArena` nodes represent SELECTs, set operations, parenthesized branches and ordered set results; subqueries and WITH clauses live on query/expression nodes, and `OVER (...)` parses to a `Window` expression. |
| Bound expressions & logical plan (`LogicalOperator` subclasses) | `plan.blood` `BoundExprArena` + `PlanKind`/`QueryPlan` | One flat arena for plans and typed expressions; `EXPLAIN` prints the bound tree with `#ordinal` column references. |
| Binder (`Binder`, `ExpressionBinder`) | `binder.blood` | Resolves qualified/unqualified columns (ambiguity is an error), expands stars, builds joins, binds non-recursive CTEs once into plan snapshots (preventing forward/self references), imports derived-table/CTE plans through `plan.import_plan`, checks set-operation column count/type compatibility, extracts aggregate calls (including `DISTINCT`) from SELECT/HAVING/ORDER BY, rewrites post-aggregate expressions to aggregate-output ordinals, binds scalar/IN/EXISTS subqueries into the arena's subplan list (non-correlated), extracts window calls, binds their arguments/partitions/orders/frames and rewrites them to appended `Window` columns, maintains an outer-scope stack so correlated subqueries bind `OuterColumn(depth, index)` references, binds recursive CTE anchor/step plans with a placeholder working-table scan, binds views by parsing their stored SQL on demand, applies set-operation common typing (NULL/VARCHAR-compatible numeric promotion), registers foreign keys after resolving referenced PRIMARY KEY/UNIQUE sets, binds windows over aggregate outputs via post-aggregate rewriting (`bind_window_spec_ctx` / `bind_after_window_ctx`), and binds ORDER BY aliases/ordinals/hidden input columns (including set-operation tails and post-aggregate/window keys). |
| Optimizer passes (`expression_rewriter`, `filter_pushdown`, `filter_combiner`) | `optimizer.blood` + `cost.blood` | Constant folding evaluates column-free candidates through the same `eval.blood` evaluator and keeps expressions that may fail (e.g. `7 // 0`) for runtime; nested subquery plans are optimized recursively with `optimize_with_db`; filters are merged; conjuncts are pushed into inner/cross join inputs with ordinal remapping, while LEFT JOIN right-side predicates stay above the join. `SetOp` and `Window` operators are traversed and preserved. `cost.blood` then analyzes table/column statistics, estimates predicate selectivity/cardinality/cost for every plan node, chooses sequential vs index scans and hash vs merge joins, and stores `PlanEstimate` entries on the plan for EXPLAIN. |
| Physical operators (`PhysicalFilter`, `PhysicalProjection`, `PhysicalHashAggregate`, `PhysicalHashJoin`, `PhysicalOrder`, set/window operators) | `executor.blood` `exec_node` | Materialized columnar operator tree. Grouping uses a hash map from type-tagged encoded keys to group states and reusable accumulators with an optional `Set<str>` for DISTINCT aggregates; equi-join conjuncts with disjoint left/right column spans use a hash join (right-side build map, left probe, optional residual `ON` predicate, `LEFT`/`RIGHT`/`FULL` unmatched rows, NULL-key skipping, INT-DOUBLE key normalization) while non-equi/cross joins use nested loops; DISTINCT uses a hash set; `SetOp` implements UNION/INTERSECT/EXCEPT with DISTINCT and ALL multiset semantics; `Window` sorts rows by partition+order keys (+ original row tie-break), computes ROW_NUMBER/RANK/DENSE_RANK and frame-bounded aggregates (`ROWS` positional bounds, `RANGE` peer bounds and integer/fractional numeric/`INTERVAL` offset bounds, `GROUPS` frames, frame `EXCLUDE` row filtering, empty frames), and appends result columns; `RecursiveCte` iterates the step plan against a temporary working table in a cloned catalog until the working set is empty (UNION dedups against all seen rows; UNION ALL keeps duplicates; 10,000-iteration guard); predicate-driven `IndexScan` evaluates constant equality-prefix keys and calls `Table.lookup_rows` (the outer Filter still checks the full predicate); scalar/IN/EXISTS subqueries are executed on demand by `eval_with_env` with the outer-row stack; `INSERT ... SELECT` and CTAS execute a bound/optimized query then append rows atomically; `SetOp` casts branch values to the common output schema; `validate_fk_rows` and `validate_referencing_children` enforce RESTRICT foreign keys in a temporary candidate catalog snapshot so failed statements (including multi-row batches and parent UPDATE/DELETE) are atomic; views are dynamically bound from stored SQL; window frames are evaluated inside the existing Window operator; NULLs sort last by default with explicit NULLS FIRST/LAST. |
| `ExpressionExecutor` and vector operations | `eval.blood` | Scalar evaluation over a `DataChunk` row; arithmetic promotion, IEEE `/`, integer `//`/`%` zero checks, three-valued AND/OR, NULL-propagating comparisons, `IN`/`BETWEEN`/`LIKE`/`CASE`, casts and scalar functions. |
| `RowGroup` / `ColumnData` / `DataChunk` / `Vector` | `types.blood` + `storage.blood` | `Column` holds one typed contiguous array (`bools`/`ints`/`floats`/`texts`/`lists`/`objects` for STRUCT/MAP/ANY) plus a parallel null bitmap; `RowGroup` is a `Vec<Column>` capped at `ROW_GROUP_SIZE = 4` (intentionally small to exercise sealing in tests; DuckDB's default is 122,880); `Table` owns row groups. `read_all` iterates row groups into a `DataChunk`; writes coerce values to column types, reject NULL in NOT NULL columns and enforce PRIMARY KEY/UNIQUE `UniqueSet`s (single- or multi-column; sets containing NULL are skipped so UNIQUE permits multiple NULLs). |
| Catalog (`Catalog`, schema entries) | `storage.blood` `Database` | Single default schema, insertion-ordered table/view/index vectors, case-insensitive lookup, cloneable for snapshots. Views store definition SQL and optional column aliases; tables carry unique sets and foreign keys; `IndexDef` records index name, table, column indices and uniqueness. |
| `ALTER TABLE` DDL | `ast.blood` `AlterAction`, `parser.blood` `parse_alter`, `storage.blood` `Database.rename_table`/`rename_column`/`add_column`/`drop_column`/`add_constraint`/`set_column_not_null`, `executor.blood` `execute_alter_table`/`execute_alter_column_type` | Supports `RENAME TO` (case-only rename allowed, index/FK references updated), `RENAME COLUMN` (duplicate checks, FK reference-column names updated), `ADD COLUMN [IF NOT EXISTS] ... [NOT NULL] [UNIQUE] [DEFAULT expr]` (constant default evaluated through the normal expression binder/evaluator, backfilled into every existing row group with type coercion, optional NOT NULL/UNIQUE enforcement), `ADD PRIMARY KEY|UNIQUE (cols)` (validates existing NULLs/duplicates via key set, marks PK columns NOT NULL and adds unique sets), `ALTER [COLUMN] ... SET|DROP NOT NULL` (rejects existing NULLs / primary-key columns), `ALTER [COLUMN] ... [SET DATA] TYPE ... [USING expr]` (evaluates expression per row against old schema, casts to new type, rebuilds rows/indexes and validates FKs atomically), and `DROP COLUMN [IF EXISTS]` (drops from every row group, remaps constraint/index column ordinals, rejects primary/unique/FK/index-referenced columns). Participates in `Session` snapshot transactions and `DBLD9`/`DBLB1`/`DBLW2` persistence; MVCC coordinator treats it as DDL and rejects it while MVCC transactions are active. |
| Transaction manager / rollback | `executor.blood` `Session` + `mvcc.blood` | Standalone SQL `BEGIN` still snapshots the catalog + table data by clone; `COMMIT` drops the snapshot; `ROLLBACK` restores it. `mvcc.blood` implements an internal row-level MVCC store (committed version chains with `begin_ts`/`end_ts`, transaction snapshot timestamps and local overlays, historical scans, first-committer-wins conflict validation with atomic abort, rollback, GC) plus a shared `MvccServer` multi-session SQL coordinator. The coordinator materializes snapshot `Database` views for each connected `Session`/connection, applies SQL INSERT/UPDATE/DELETE into MVCC local overlays, rebuilds views from MVCC scans, detects stale-row commits, handles autocommit DML/DDL/views, and blocks DDL while transactions are active. `temp_state_of`/`with_temp_state` retain per-connection temp tables/views/indexes and session settings across rebuilt snapshot views; temp DML bypasses MVCC overlays, `ON COMMIT DELETE ROWS` truncates on COMMIT, ROLLBACK restores the BEGIN temp snapshot, and `sync_catalog` excludes temp objects from persistent templates/views and DBLM1 snapshots. |
| Single-file storage / checkpoint + WAL | `persist.blood` + `mvcc.blood` | Block-level `DBLB1` checkpoint: 4096-byte block 0 header (`magic/page_size/page_count/snapshot_len/checksum`), checksummed data pages (`page_id/payload_len/page_checksum`) concatenating a `DBLD9` database snapshot or a `DBLM1` MVCC snapshot (catalog/templates/views + commit/next-tx ids + per-table version chains). `DBLD9` payload: magic, table count, schema (names, type tags including STRUCT=13/MAP=14/ANY=15, constraint flags), unique sets, foreign keys, row count, typed cells (including LIST=5/STRUCT=6/MAP=7 nested cells), views, indexes and B+ tree nodes; written atomically with `std.sys.Fs.write_atomic` and validated on load (block/page checksums, magic, lengths, tags, UTF-8, index bounds, trailing bytes). Legacy raw `DBLD9` checkpoints remain readable. Sidecar `<db>.wal` uses `DBLW2` records (`len:u32 | checksum:u64 | DBP1 frame`) carrying snapshot metadata and only changed pages with per-page checksums; replay stops before torn/corrupt/foreign-page frames, append truncates invalid tails, checkpoint consolidation rewrites `DBLB1` and removes the WAL. Legacy `DBLW1` whole-snapshot replay remains supported. No buffer manager, compression, or multi-writer locking. |
| CSV reader (`read_csv` in DuckDB) | `csv.blood`, `TableRef.function_args`, CLI `--csv` | Hand-written RFC 4180-style scanner with quoted fields, doubled quotes, embedded separators/newlines, CRLF, header sanitization, per-column type inference (`BIGINT`/`DOUBLE`/`BOOLEAN`/`VARCHAR`) and NULL handling. Backs both SQL `read_csv('path' [, header])`/`read_csv_auto` table refs (via registered file bytes and inline scans) and direct CLI `--csv TABLE=FILE` imports. |
| Parquet writer (`COPY ... TO ... (FORMAT PARQUET)` in DuckDB) | `vendor/parquet/write.blood` + `bloom.blood` | Hand-written Thrift TCompactProtocol writer supporting configurable row-group sizes (multiple row groups with per-group column chunks/offsets/sizes) and UNCOMPRESSED or SNAPPY page compression (`pkg/snappy.compress`, default Snappy). Each row group has one OPTIONAL PLAIN V1 data page per column, RLE repetition/definition levels, flat and nested BOOLEAN/INT64/DOUBLE/BYTE_ARRAY/FIXED_LEN_BYTE_ARRAY schema (nested standard 3-level LIST and STRUCT groups inferred from runtime values) (including DECIMAL(p,s)/HUGEINT/UHUGEINT as DECIMAL-annotated FIXED_LEN_BYTE_ARRAY with HUGEINT/UHUGEINT as DECIMAL(39,0) in 24 bytes, INTERVAL as FIXED_LEN_BYTE_ARRAY(12) months/days/milliseconds, and TIMESTAMPTZ as INT64 TIMESTAMP_MICROS), per-column min/max/null-count `Statistics`, `TYPE_DEFINED_ORDER` column orders, and Split Block Bloom filters enabled by default (XXH64 + SBBF, `bloom_filter_offset`/`bloom_filter_length` metadata, `WRITE_BLOOM_FILTER FALSE` opt-out), and a FileMetaData footer; SQL COPY exposes `COMPRESSION SNAPPY|UNCOMPRESSED`, `ROW_GROUP_SIZE n` and `WRITE_BLOOM_FILTER TRUE|FALSE`. Round-trips through the vendored reader with metadata/codec/offset/statistics/Bloom membership pruning tests. |
| Parquet reader (`read_parquet` in DuckDB) | `vendor/parquet/` + `scan.blood` + `read_parquet('path-or-glob')` table ref | The official pure-Blood `parquet` package (Thrift TCompactProtocol metadata, page preparation, dictionary/RLE/delta decoders, Snappy/Zstd/Gzip dispatch) is vendored into the package because its public API only exposed metadata/stats/sums. A same-namespace `scan.blood` layer materializes flat and nested rows (BOOLEAN PLAIN/RLE, INT32/INT64/FLOAT/DOUBLE/BYTE_ARRAY and FIXED_LEN_BYTE_ARRAY, standard LIST/STRUCT repetition and definition levels reconstructed recursively, DECIMAL-annotated BYTE_ARRAY or FLBA (plain or dictionary) decoded as exact DECIMAL(p,s), INTERVAL-annotated FLBA(12) decoded as INTERVAL, converted/logical TIMESTAMP_MICROS INT64 decoded as TIMESTAMPTZ, REQUIRED/OPTIONAL, PLAIN/dictionary/DELTA_BINARY_PACKED, UNCOMPRESSED/SNAPPY/ZSTD/GZIP) and the binder exposes it as an inline scan. Validated against upstream `data/parquet-testing` files including `lineitem-top10000.gzip.parquet`. Bloom-filter membership uses validated `BloomFilterHeader` + Split Block Bloom bitsets with XXH64 of physical primitive values; malformed/out-of-range filter metadata disables pruning without failing scans. |
| Arrow IPC file/stream reader/writer (`read_arrow`/`COPY ... FORMAT ARROW*` equivalent) | `arrow.blood` | Hand-written FlatBuffers builder/reader for Arrow FlatBuffer metadata (`Message`, `Schema`, `Field`, `Int`, `FloatingPoint`, `DictionaryEncoding`, `RecordBatch`, `DictionaryBatch`, `FieldNode`/`Buffer` structs, `Footer`, `Block` structs) and Arrow IPC file framing (`ARROW1` magic + alignment, footer length + trailing magic) plus IPC stream framing (message sequence + EOS), including `BodyCompression` ZSTD buffer framing/decoding. Reads nullable BOOLEAN, signed INT8/16/32/64, unsigned UINT8/16/32/64, DOUBLE, UTF-8 VARCHAR, DATE/DATE64, TIME32/TIME64, TIMESTAMP (second..nanosecond units) and timezone-aware TIMESTAMP (mapped to TIMESTAMPTZ), DECIMAL128/DECIMAL256 exact decimals, month_day_nano INTERVAL columns, recursive LIST and STRUCT columns, and dictionary-encoded columns from one or many record batches/stream messages (child Field metadata, pre-order FieldNode/buffer streams, validity bitmaps, bit-packed booleans, little-endian values, int32 UTF-8/list offsets, dictionary IDs/index widths and DictionaryBatch replacement/delta updates) and writes BOOLEAN/BIGINT/DOUBLE/VARCHAR, unsigned UINT8/16/32/64, DATE (date32 days), TIME (time64 microseconds), TIMESTAMP (microseconds), TIMESTAMPTZ (timestamp[us, tz=UTC]), DECIMAL128/DECIMAL256 (HUGEINT/UHUGEINT as decimal256(39,0)), INTERVAL as month_day_nano plus typed nested LIST/STRUCT columns as file or stream (schema message + single record batch, or schema-only for zero rows; plain encoding by default, optional `DICTIONARY TRUE` int32 dictionary encoding of non-empty top-level VARCHAR columns with DictionaryBatch metadata). Validated by reading PyArrow 27 fixtures (`arrow_primitive_fixture.arrow`, `arrow_nested_fixture.arrow`, `arrow_dictionary_fixture.arrow`, `arrow_stream_fixture.stream`, `arrow_decimal_tz_fixture.arrow`/`.stream`, `arrow_interval_fixture.arrow`) and by opening writer file/stream outputs with PyArrow; rejects MAP/Union/view/float32/binary/large-list types, LZ4 compression and Arrow C Data interchange. |
| `DataChunk` rendering / CLI | `types.blood` `format_result`, `main.blood` | Unicode box tables with numeric right-alignment, row-count footer, command tags, `EXPLAIN`, stdin/file/`-c`/`--db` modes and exit status 1 on SQL/I/O errors. |

## Semantics checked against DuckDB tests and settings

- **ORDER BY**: `duckdb/test/sql/order/test_order_by.test` includes `SELECT b FROM test ORDER BY a DESC`,
  ordinals (`ORDER BY 2, 1`), mixed directions and `LIMIT/OFFSET`. The binder first tries the
  projected schema (aliases, selected expressions, ordinals), then binds against the input schema
  and appends hidden projection columns, sorts, and trims them. `engine_tests.blood` reproduces
  these cases. `DISTINCT` with a non-selected ORDER BY key is rejected, matching SQL's rule.
- **NULL ordering**: `DefaultNullOrderSetting` defaults to `"NULLS_LAST"`
  (`src/include/duckdb/main/settings/sql.hpp:80`). `test_nulls_first.test` shows per-key
  `NULLS FIRST`/`NULLS LAST`. `SortKey` stores the per-key setting; default is NULLS LAST, and
  explicit NULLS FIRST moves only null placement.
- **Division**: `test_division_by_zero.test` and `settings/integer_division_setting.test` show that
  with the default settings `/` follows IEEE 754 (`inf`/`nan`), while `//` and `%` on integers
  fail with "Division by zero". `eval.blood` implements this and constant folding deliberately
  does not erase expressions that fail at runtime.
- **Aggregates over empty input**: global aggregates without GROUP BY return one row, with
  `COUNT` = 0 and `SUM`/`AVG`/`MIN`/`MAX` = NULL; this is covered in executor and engine tests.
- **NULL handling**: `AND`/`OR` use SQL three-valued logic, predicates treat NULL as false,
  `COUNT(*)` counts rows while `COUNT(expr)` ignores NULL, and `GROUP BY` groups NULLs together.

- **Set operations**: `test/sql/setops/test_union_order.test` checks the order of `UNION ALL`
  branches (`1, 2, NULL, 3`). `SetOp` executes left-then-right for UNION ALL, first-seen
  deduplication for UNION, unique membership for INTERSECT/EXCEPT, and right-count consumption
  for INTERSECT ALL/EXCEPT ALL. `INTERSECT` binds tighter than `UNION`/`EXCEPT`; ORDER BY/LIMIT
  written after the final branch are hoisted onto the whole set result, while parenthesized
  branches keep their own modifiers.
- **CTEs and derived tables**: non-recursive `WITH` chains are bound sequentially: each CTE sees
  only preceding CTEs, later/self references fail as a missing table, column alias lists are
  counted and applied, and CTE/derived plans are imported and retagged with the reference alias.
- **Subqueries**: `ExprKind::ScalarSubquery`, `Exists` and `InSubquery` are bound to subplans;
  the executor materializes each once (scalar: 0 rows -> NULL, >1 row -> error; EXISTS: boolean;
  IN: constant list) and rewrites the outer expression. Nested subqueries, CTE visibility inside
  subqueries, and subqueries in SELECT/WHERE/HAVING/CASE are covered in `features_tests.blood`.
- **Window functions**: `OVER` parses optional `PARTITION BY` and `ORDER BY`; unsupported frame
  clauses are rejected explicitly. `ROW_NUMBER` is position within the partition, `RANK` is
  `position - partition_start + 1` on order-key changes, `DENSE_RANK` counts distinct order keys;
  with no `ORDER BY`, ranking functions return 1. Aggregate windows use whole-partition
  accumulation when `ORDER BY` is absent and peer-aware running accumulation (the default SQL
  RANGE frame) when it is present.
- **Composite constraints**: column-level `PRIMARY KEY`/`UNIQUE` become one-column `UniqueSet`s;
  table-level `PRIMARY KEY (a, b)`/`UNIQUE (a, b)` become multi-column sets and mark primary-key
  columns `NOT NULL`. UPDATE/DELETE rebuilds copy `unique_sets`, and persistence round-trips them.
- **DISTINCT aggregates**: parser records `DISTINCT` on aggregate calls; the binder rejects it
  on scalar calls; `AccState` tracks a `Set<str>` of type-tagged value encodings so duplicate
  non-NULL inputs are ignored for COUNT/SUM/AVG/MIN/MAX.
- **Correlated subqueries**: column resolution falls back through an outer-schema stack and binds
  `OuterColumn { depth, index }`; at evaluation time the executor calls `eval_with_env`, which
  prepends the current row to an outer-row stack when running a stored subplan. This supports
  multi-level correlations, correlated scalar aggregates, EXISTS/IN/ALL/ANY-style membership
  checks, and correlated predicates in UPDATE/DELETE. DuckDB decorrelates these into joins in its
  optimizer; this port executes them per outer row instead (a documented performance delta).
- **Recursive CTEs with SEARCH/CYCLE**: `WITH RECURSIVE` parses a per-CTE flag. For
  `anchor UNION [ALL] step`, the anchor is bound first, a placeholder Scan over a reserved
  working-table name is exposed only while binding the step, and step is checked for
  working-table use (a non-self-referencing UNION under WITH RECURSIVE binds as an ordinary CTE).
  Optional clause parsing after the CTE body accepts `SEARCH DEPTH|BREADTH FIRST BY cols SET
  ordercol` and `CYCLE cols SET col TO true|false DEFAULT false|true USING pathcol`. The binder
  resolves BY columns against the base CTE output, rejects conflicts/missing columns/non-recursive
  use, and appends `SearchSpec`/`CycleSpec` plus output fields (`ordercol` VARCHAR; `setcol`
  Boolean + `pathcol` VARCHAR). Execution without clauses uses the original bulk working-table
  loop; with SEARCH/CYCLE it expands each frontier row individually in a cloned catalog so every
  child gets parent traversal metadata: `RecWorkMeta { depth, search_path, cycle_keys,
  cycle_display }`. Search keys encode typed values into fixed-width sortable strings (`rec_component`:
  offset/bits hex for BIGINT/DOUBLE, hex bytes for VARCHAR, `z!` for NULL) concatenated per BY
  column; DEPTH FIRST order column is the path string, BREADTH FIRST prefixes a fixed-width hex
  depth. CYCLE canonical keys use `encode_value` tuples and path display uses `/`-joined
  `to_sql()` components; rows whose key appears on the parent path emit the cycle Boolean (TO
  value vs DEFAULT value) and path, and are not pushed to the frontier. UNION terminations still
  deduplicate base rows; both modes retain the 10,000-iteration guard.
- **GROUPS frames**: `GROUPS` partitions the sorted partition into peer groups (order-key
  equality, or one group when no `ORDER BY` is present) and maps `n PRECEDING/FOLLOWING` to group
  offsets; the frame spans whole peer groups from `gstarts[lo]` to `gends[hi-1]`.
- **FK referential actions**: `FOREIGN KEY ... REFERENCES ... [ON DELETE action] [ON UPDATE action]`
  supports `CASCADE`, `SET NULL`, `RESTRICT` and `NO ACTION` (default). `cascade_changes` takes
  aligned old/new parent rows and, for each referencing child FK, matches old key tuples in
  current child rows, rewrites/deletes them according to the action, then recurses with the
  child's old/new rows so multi-level chains and self-references propagate. `validate_all_fks`
  checks the final candidate catalog before publishing; `DBLD9` persists the action strings.
- **sqllogictest runner**: `sqllogictest.blood` parses the upstream `.test` subset format and
  executes SQL against an in-memory Session, comparing tab-separated rendered rows; it parses
  query sort modes (`rowsort`/`valuesort` sort actual and expected rows, `nosort` keeps order,
  trailing labels are ignored), skips `statement maybe`, and ignores `require`/`mode`/`skipif`/
  `onlyif` directives. The CLI exposes `--sqllogictest FILE.test`; `tests/duckdb_subset.test`
  contains 984 runnable cases and the test suite also runs 308 unmodified upstream
  `duckdb/test/sql/**/*.test` files directly (3380 executed cases, including index/primary-key and ART
  single-value/multi-column/multi-predicate tests, range/limit, cross-product, set-operation
  projection, upstream list/UNNEST tests, struct/map/nested fields tests, JSON scalar tests and
  transaction-local data/index/error tests, and ALTER TABLE add/drop/rename/default/NOT NULL/UNIQUE/PRIMARY KEY/type-USING/FK/index/transaction tests, plus `typeof`/string-split/concat_ws/list-slice numeric-limit, DATE/TIMESTAMP/TIME parsing/casting/query, `epoch`/`extract`/`make_time`/`date_trunc`/timestamp-extract/time round-trip/unsigned-arithmetic, INTERVAL parsing/casting/comparison/no-normalize-dedup/outside-range, interval RANGE frames on DATE/TIMESTAMP/TIMESTAMPTZ/TIME/INTERVAL keys, fractional numeric RANGE offsets, dynamic per-row frame offset expressions, window frame EXCLUDE clauses, ordered/IGNORE NULLS value, LEAD/LAG and aggregate window arguments, DISTINCT window aggregates, aggregate FIRST/LAST windows, LIST/ARRAY_AGG/STRING_AGG, MODE/MEDIAN/QUANTILE_CONT/QUANTILE_DISC, ANY_VALUE/PRODUCT/BIT_*/STDDEV/VARIANCE aggregate and window forms, lpad/rpad, temp-schema shadowing/qualification/isolation, materialized-view snapshot/refresh/persistence, schema DDL/search_path/nested schema paths/qualified multi-schema objects, attached catalogs/USE/cross-catalog DML, catalog introspection tables/current_database/constraints/types/settings/functions/sequences/triggers/information_schema, pg_catalog compatibility tables/format_type, external attached-file loading/WAL, scalar/table macros, sequences, triggers including WHEN conditions and whole-row NEW/OLD, virtual generated columns, UPDATE ... FROM with joins/triggers, WITH ... UPDATE, DML CTE bodies, ATTACH TYPE options/read-only catalogs, INSTEAD OF view triggers, TRUNCATE TABLE, prepared statements including named parameters and prepare-time binding, MERGE, MERGE trigger bodies, null-safe row/alias comparisons, stored column DEFAULT values, CHECK constraints, ON COMMIT temp-table behavior, per-connection temp catalogs in MVCC sessions, simple updatable views, IANA/DST timezone conversions/AT TIME ZONE/SET TimeZone, DECIMAL cast/rounding/precision/overflow/38-digit/empty-numeric/try-cast/aggregates/overflow-cast/division/average/named-argument/unsigned-auto-cast, cast zero-decimal-to-double, HUGEINT/UHUGEINT try-cast/auto-cast/function, INTERVAL/HUGEINT/UHUGEINT JOIN-USING ops and TIMESTAMPTZ offset/trailing-colon/boundary tests). Reader tests also exercise upstream
  `parquet-testing/page_index/spark_row_groups_v2.parquet` page-level skipping and
  `multi_bloom_a/b/c.parquet` Bloom membership (a contains 1, b/c exclude 1), and malformed
  `bloom_filter_bad_*`/`bloom_filter_short_numbytes` files fall back to no pruning.
- **JOIN ... USING**: the parser accepts `JOIN ... USING (col, ...)` on inner/left/right/full joins and the binder turns each USING column into a left/right equality predicate so existing hash-key extraction and nested-loop join execution apply unchanged. After all joins, USING pairs are projected into a coalesced column (COALESCE across outer-join sides) followed by the remaining left/right columns, matching `SELECT *`/unqualified-name behavior for up to composite keys; the coalesced field keeps the left relation's alias, so right-table-qualified references to a USING column are dropped after coalescing. `join_using_tests.blood` and upstream `test_interval_ops`, `test_hugeint_ops`, `test_uhugeint_ops` cover this.
- **Hash joins and RIGHT/FULL joins**: the parser accepts `RIGHT [OUTER] JOIN` and
  `FULL [OUTER] JOIN`. During join binding, `collect_hash_keys` extracts top-level `AND`ed
  equalities whose sides reference disjoint column ranges (`bound_span` over bound expressions,
  plus INT=DOUBLE cast normalization) and emits a `HashJoin { left, right, kind, on, left_keys,
  right_keys }` node; otherwise a nested-loop `Join` is emitted. Execution builds a
  `Map<encoded key, bucket index>` over right rows (skipping any tuple containing NULL), probes
  left rows, evaluates the full `ON` predicate on hash candidates, tracks matched right rows, and
  emits NULL-extended rows for `LEFT`/`RIGHT`/`FULL` (nested-loop `Join` implements the same
  outer semantics for non-equi predicates). Key expressions are bound against the combined
  schema and evaluated on single-row combined chunks with the opposite side filled with NULL;
  `import_plan` remaps key ids for CTEs/derived/lateral subplans. `EXPLAIN` renders
  `HASH [INNER|LEFT|RIGHT|FULL] JOIN`, and filter pushdown only pushes left-only predicates for
  inner/left/cross joins and right-only predicates for inner/right/cross joins.
- **LATERAL derived tables, VALUES and table functions**: parser marks a table ref preceded by
  `LATERAL` (either a parenthesized query — `SELECT`/`WITH`/`VALUES` — or a table-function call)
  and parses optional column alias lists; `parse_query_primary` also accepts `VALUES (row), ...`
  as a query node (standalone and inside `FROM`).
  The binder binds lateral subqueries/table functions with `push_outer(left_schema, outer)` so
  outer column references resolve to the current left row (depth 0) or enclosing queries, wraps
  the result with its alias/column aliases, then adds a `LateralJoin` plan node with the combined
  schema and bound `ON` predicate. `TableRef.function_args` supports `range`/`generate_series`
  (1–3 integer expressions, `RangeFunction` plan node evaluated per outer row), literal-path
  `read_csv`/`read_parquet`, and dynamic/correlated path expressions (`DynamicTableFunction`
  node: path bound against the outer stack, output schema inferred from the first registered
  `.csv`/`.tsv` or `.parquet` file in `Database.files`/`Database.outputs`, alias column lists
  rename columns, and execution evaluates the path per row, reads `Database.file_bytes`, parses
  CSV/Parquet and casts into the bound schema); `QueryKind.Values` binds rows against an empty
  local schema plus the outer stack into a `Values` plan node whose cells are cast to the
  per-column common type.
  Execution materializes the left side, then for each left row calls `exec_node` on the right
  subtree with `[left_row] + outer` as the outer stack, combining rows under
  CROSS/INNER/LEFT/RIGHT/FULL semantics and evaluating `ON` with the original outer stack.
  `RIGHT`/`FULL` lateral joins treat each left row's lateral result as a miniature outer join:
  matching pairs emit combined rows, right rows that fail `ON` emit NULL-extended on the left,
  and `LEFT`/`FULL` emit a NULL-extended right row for a left row with no match (so `FULL`
  can emit both an unmatched left row and unmatched right rows from its lateral result).
  Chained lateral joins see the combined schema of all prior relations; nested subqueries
  inside a lateral query maintain aligned outer depths.
- **Exact DECIMAL(p,s)**: `DataType.Decimal(precision, scale)` (`DECIMAL`/`DEC`/`NUMERIC`, default `DECIMAL(18,3)`, precision 1–38) and `Value.Decimal(neg, hi, lo, scale)` use a signed 128-bit magnitude implemented with wrapping limb helpers (`dec_mul_u64_wide`, `u128_add/sub/mul/divmod`, `u128_pow10`) to keep up to 38 decimal digits exact. `parse_decimal_parts` parses signed decimal strings/exponents into unscaled digits; `decimal_round_rescale` rescales with half-away-from-zero rounding and per-precision range checks; `format_decimal` emits fixed-scale text; `cast_to_decimal` handles text/integer/unsigned/float/boolean inputs and `cast_value`/`as_i64`/`as_f64` handle outgoing casts. `parse_type` consumes `DECIMAL(p,s)`, `DECIMAL(p)` (scale 0), and empty modifiers; the parser preserves floating-literal raw text (`FloatLit(f64, str)`) so casts and inserts into DECIMAL columns parse exact literals, and `bind_expr_as` uses target-width binding for `INSERT`/`UPDATE` values. `binary_result_type`/eval implement `+`, `-`, `*` with DuckDB-style decimal precision/scale promotion, decimal/integer operands, small-width multiply overflow detection, and `Out of Range Error: Overflow in multiplication of DECIMAL`; comparisons order exact decimals against decimals/integers/unsigned/floats, grouping/encoding/order includes decimal keys, and `DBLD9` adds type tag 24 with precision/scale bytes plus cell tag 13 storing sign/hi/lo/scale. `decimal_tests.blood` and unmodified upstream tests (`test_decimal_small_precision_behavior`, `test_empty_decimal`, `test_empty_dec`, `test_empty_numeric`, `test_decimal_2975`, `test_decimal_2411`, `decimal_exception`, `decimal_overflow_table`, `test_unsigned_auto_cast`) cover this subset. `decimal_division(a, b [, scale])` implements exact half-even division for <=38-digit results with DuckDB-style scale/width inference, and `decimal_average` accumulates in `DECIMAL(38,s)` and divides by count with ties-to-even rounding; named function arguments are accepted and `SUM` handles HUGEINT/UHUGEINT. Limits: decimal `/` operator still falls back to DOUBLE, DIVISION/AVERAGE results wider than 38 digits and automatic mixed-scale list-literal inference are not implemented, the average accumulator is bounded by DECIMAL(38) magnitude (not the full signed 128-bit min), and Arrow/Parquet DECIMAL serialization is supported for DECIMAL128/256 (HUGEINT/UHUGEINT as DECIMAL256(39,0)), with Parquet using DECIMAL-annotated FIXED_LEN_BYTE_ARRAY and reading plain and dictionary-encoded FLBA decimals.
- **HUGEINT and UHUGEINT**: `DataType.HugeInt`/`UHugeInt` add signed and unsigned 128-bit integers backed by `Value.HugeInt(neg, hi, lo)` / `Value.UHugeInt(hi, lo)` and the shared 128-bit limb helpers (`u128_add/sub/mul/divmod`, `parse_u128_digits`, `decimal_digits`). Casts cover text, integer, unsigned, boolean, DOUBLE range checks and cross signed/unsigned conversion; `TRY_CAST` catches out-of-range values. Arithmetic checks signed `[-2^127, 2^127-1]` and unsigned `[0, 2^128-1]` overflow, comparisons cross HUGEINT/UHUGEINT/integer/unsigned/DOUBLE, and scalar functions include `abs`, `sign`, `round`/`floor`/`ceil` (preserving integer-like types) and variadic `least`/`greatest`. `FIRST` and `LAST` aggregates track first/last values (including NULL), while decimal `SUM` accumulates exact `DECIMAL(38,s)` results. `DBLD9` adds type tags 25/26 and cell tags 14/15. `hugeint_tests.blood` and unmodified upstream tests (`hugeint_try_cast`, `test_hugeint_auto_cast`, `test_hugeint_functions`, `uhugeint_try_cast`, `test_uhugeint_auto_cast`, `test_uhugeint_functions`) cover this subset. Limits: no BIGNUM arbitrary-precision literals and no HUGEINT aggregate AVG; HUGEINT/UHUGEINT serialize via Arrow/Parquet DECIMAL(39,0).
- **Unsigned integer types**: `DataType` adds `UInt8`/`UInt16`/`UInt32`/`UInt64` (SQL `UTINYINT`/`USMALLINT`/`UINTEGER`/`UBIGINT`) with `Value.UInt(u64)` and dedicated `Column.uints` storage so values through `2^64-1` are exact (the parser emits `UIntLit(u64)` for positive literals exceeding `i64`, and folds negative minimum literals back to `IntLit(i64::MIN)`). Casts enforce per-width ranges (`<=255`, `<=65535`, `<=4294967295`, `<=18446744073709551615`) with text parsing, negative/overflow rejection and float upper-bound checks; comparisons order unsigned values against signed/float values, grouping/encoding/persistence use unsigned keys, and `DBLD9` adds type tags 19–22 and cell tag 11. `binary_result_type` promotes mixed unsigned widths (UTINYINT+USMALLINT -> USMALLINT etc.), preserves UInt64 for mixed UBIGINT arithmetic, and `eval` checks addition/subtraction/multiplication against the target unsigned maximum while rejecting division/modulo by zero; `TRY(expr)` catches `SqlError` and yields NULL, and `cos`/`sin`/`tan` accept numeric/unsigned operands via float conversion. Arrow IPC maps unsigned Int fields by bit width/signedness to/from UINT8/16/32/64, reads/writes little-endian 1/2/4/8-byte values and preserves `uint64` max values in PyArrow-compatible file/stream outputs. Limits: no hugeint exact type or unsigned mixed-signed result type beyond the UInt64/Integer subset. Tests cover `arrow_unsigned_time_fixture.arrow`, uint64 max, range errors, ordering, casts, checked overflow/TRY/trig wrappers, Arrow file/stream round-trips (with ZSTD) and persistence.
- **INTERVAL**: `DataType`/`Value.Interval(months, days, micros)` and `INTERVAL` columns stored in `Column.objects`; parser recognizes `INTERVAL '...' [unit]` and `INTERVAL n unit`, `parse_type` accepts `INTERVAL` and optional `DAY TO SECOND`-style modifiers, and `interval_literal` evaluates unit strings, attached/separate units, colon HMS, fractional units (millennium/century/decade/year/month/week/day/hour/minute/second/millisecond/microsecond), optional `@`, and `ago` negation with i32 month/day and i64 microsecond range validation. Formatting emits DuckDB-style years/months/days plus `HH:MM:SS[.fraction]`; comparisons and equality normalize via 30-day months and day-carry so `30 days = 1 month`, `1 year = 12 months`, and interval arithmetic borrows/carries correctly. `binary_result_type`/`eval` implement `INTERVAL +/- INTERVAL`, `DATE +/- INTERVAL` and `TIMESTAMP +/- INTERVAL` (returning TIMESTAMP with month-end day clamping), and `CAST`/`TRY_CAST(... AS INTERVAL)` convert text with error-to-NULL fallback. Grouping/ordering/distinct/encoding/persistence use interval keys; `DBLD9` adds type tag 23 and cell tag 12 storing three i64 fields. `interval_tests.blood` and unmodified upstream interval tests (`frac_interval`, `interval_try_cast`, `interval_epoch_overflow`, `test_interval_no_normalize_dedup`) cover this subset. Arrow IPC maps INTERVAL to month_day_nano; Parquet maps it to FIXED_LEN_BYTE_ARRAY(12) months/days/milliseconds (millisecond precision, negative writes rejected). Limits: no interval multiply/divide, `normalized_interval`, `justify_*`, `to_*` constructors, or sub-millisecond Parquet interval fidelity.
- **DATE, TIMESTAMP and TIME**: `DataType` and `Value` add native `Date(days)`, `Timestamp(microseconds)` and `Time(microseconds since midnight)` variants stored in `Column.ints`; the parser accepts `DATE 'YYYY-MM-DD'`/`TIMESTAMP 'YYYY-MM-DD[ T]HH:MM:SS[.fraction][Z]'`/`TIME 'HH:MM:SS[.fraction]'` literals as casts of string literals and `parse_type` accepts `DATE`/`TIMESTAMP`/`DATETIME`/`TIME`. Calendar helpers convert civil dates to/from days since 1970-01-01 (leap-year validation, day/month bounds) and microseconds to/from `YYYY-MM-DD HH:MM:SS[.fraction]`/`HH:MM:SS[.fraction]` with trailing fractional zeros trimmed. `cast_value` handles VARCHAR/DATE/TIMESTAMP/TIME conversions, DATE<->TIMESTAMP, timestamp->time-of-day via floor modulo, timestamp->date floor division, comparisons order temporal values chronologically (including cross-date/timestamp comparison and valid string-literal coercion), and grouping/order/min/max/distinct use recursive compare/identity/encode helpers. Temporal scalar functions implement `epoch`, `EXTRACT(field FROM value)` (parser special form) and `date_part` for epoch/hour/minute/second(s)/millisecond(s) (seconds*1000+ms)/microsecond(s) (seconds*1e6+micros)/year/month/day/dayofmonth/quarter/week/weekofyear/isoyear/yearweek/decade/century/millennium/dow/dayofweek/isodow/doy/dayofyear, `date_trunc` for year/quarter/month/week/isoyear/day/hour/minute/second returning TIMESTAMP, `make_time(h, m, seconds_double)` rejecting NaN/infinite/out-of-range components, and `make_timestamp` one-arg microsecond and six-arg constructors with range checks. Bare scalar wrappers `year/month/day/hour/minute/second/week/weekofyear/isoyear/yearweek/quarter/dow/dayofweek/isodow/doy/decade/century/millennium/milliseconds/microseconds` delegate to the same extraction logic; ISO week/year calculation uses the Thursday-of-week algorithm so Dec 30 2024 maps to ISO year 2025 week 1. Persistence adds `DBLD9` type tags 16/17/18 and cell tags 8/9/10 (i64 days/microseconds/time-of-day). Arrow IPC maps DATE to kind 8 (unit 0/1 for date32/date64 read; date32 write) and TIMESTAMP to kind 10 (seconds/milliseconds/microseconds/nanoseconds read; microseconds write), with int32/int64 value buffers and validity bitmaps with TIME mapped to Arrow Time32/Time64 (second..nanosecond units read; time64 microseconds written). `date_timestamp_tests.blood` covers parsing/formatting/errors/casts/comparisons/joins/temporal functions/persistence and PyArrow/Arrow file+stream round-trips; unmodified upstream date/timestamp/time tests (`test_date_2411`, `test_timestamp_ms`, `test_timestamp_2411`, `test_incorrect_timestamp`, `test_in_clause_simplification`, `test_art_scan_normal_to_nested`, `test_insert`, `epoch`, `make_time_nan`, `timestamp_time_of_day_overflow`, `date_trunc_4202`, `date_trunc_stats_out_of_range`, `test_extract_ms`, `test_extract`) pass. Limits: no infinity/BC date literals or `strftime`/`strptime` (embedding IANA/DST timezone conversion support is documented under TIMESTAMPTZ).
- **TIMESTAMPTZ**: `DataType.TimestampTz` and `Value.TimestampTz(us)` store UTC microseconds in `Column.ints`; `parse_type` accepts `TIMESTAMPTZ` and `TIMESTAMP WITH TIME ZONE`, and `TIMESTAMPTZ '...'` literals parse through `parse_timestamptz_text`. Timestamp text parsing strips and validates a numeric offset (`+HH`, `-HHMM`, `+HH:MM`, `+HH:MM:SS` with hours < 24 and minutes/seconds < 60), trailing `Z`, or zone abbreviations/IANA names; plain `TIMESTAMP` drops the offset, while `TIMESTAMPTZ` converts local time to UTC (IANA suffixes use DST-aware local->UTC conversion with i64 overflow checks). Casts connect TIMESTAMP<->TIMESTAMPTZ and VARCHAR; implicit TIMESTAMPTZ->DATE/TIME casts fail. Comparisons order UTC instants (and cross TIMESTAMP) and `typeof` reports `TIMESTAMP WITH TIME ZONE`. Embedded timezone rules (`DstRule` None/Us/Eu/Au, `ZoneSpec` std/dst offsets + calendar nth/last-Sunday transitions in `types.blood`) cover fixed zones (`UTC`, `Pacific/Honolulu`, `America/Phoenix`, `Asia/Tokyo`, `Asia/Kolkata`, `Asia/Kathmandu`, etc.) and US/EU/Australian DST zones; `timezone_local_to_utc`, `timezone_utc_to_local`, `timezone_offset_utc`, `format_timestamptz_in_zone` and `timezone_apply` implement conversions. Parser lowers `AT TIME ZONE` and `timezone(zone, value)` to scalar calls: naive `TIMESTAMP`/`DATE` -> `TIMESTAMPTZ` and `TIMESTAMPTZ` -> naive `TIMESTAMP`, with NULL and per-row zone columns. `SET TimeZone` canonicalizes/validates against the embedded zone list (NULL/unknown rejected; `RESET TimeZone` -> UTC), `current_setting('TimeZone')` reports it, expression-level casts use `Database.time_zone` (including `TIMESTAMPTZ::VARCHAR` zone formatting), and `date_diff`/`datediff` supports timestamp units (converting naive times with session zone when mixed with TIMESTAMPTZ). Constant folding skips session-dependent casts/calls. `DBLD9` adds type tag 27 and cell tag 16. `timestamptz_tests.blood`, `timezone_tests.blood` and unmodified upstream tests (`test_timestamp_tz`, `utc_offset`, `timestamp_offset_trailing_colon`, `timestamp_offset_boundaries`, `timestamp_timezone_cast`) cover this subset. TIMESTAMPTZ also serializes as Arrow timestamp[us, tz=UTC] and Parquet INT64 TIMESTAMP_MICROS. Limits: embedded DST rules are a current-rules teaching subset (no historical tzdata transitions), direct stored-TIMESTAMPTZ rendering remains UTC rather than session-zone, no `TIMETZ`, `TIMESTAMPTZ_NS`, timezone-aware interval arithmetic, Calendar systems, or `disable_timestamptz_casts`.
- **LIST values and UNNEST**: `DataType` adds generic/flat/one-level-nested typed list variants
  (`List`, `ListBoolean`, `ListInteger`, `ListDouble`, `ListVarchar`, `ListList*`),
  `Value.List(Vec<Value>)` and `Column.lists` storage; parser accepts `T[]`, `T[][]`, generic
  `LIST`, `[a, b]` and `ARRAY[a, b]` literals plus postfix indexing/slicing (`l[i]`, `l[a:b]`)
  lowered to `list_extract`/`list_slice`; `BoundExprKind.ListLit` merges common element types
  (including nested lists), `eval` builds `Value.List`, `cast_value` casts lists element-wise,
  comparisons/`value_identical`/`encode_value` are recursive, and persistence writes list type
  tags plus recursive list cells (tag 5) in `DBLD9`. Scalar functions implement `len`/
  `list_length`/`array_length`, `list_extract`/`array_extract`, `list_slice`/`array_slice`,
  `list_concat`/`array_concat`, `concat` for list arguments, `concat_ws` for scalar/list
  arguments, `string_split`/`str_split`/`regexp_split_to_array`, and
  `list_reverse`/`array_reverse`. Postfix slices parse an optional third step
  (`l[a:b:step]`) and lower to 3/4-argument `list_slice`; step evaluation clamps huge positive
  steps to a single boundary element and breaks immediately for steps below `-len`, avoiding
  `i64` overflow at `BIGINT` min/max, while negative steps traverse backwards. `typeof` maps
  bound logical types to DuckDB-style display names (`INTEGER`, `DOUBLE`, `BOOLEAN`, `VARCHAR`,
  list `[]` names, `STRUCT`, `MAP`, `ANY`). `UNNEST(expr)` is a `UnnestFunction` table-function plan node bound against the outer stack
  (validated typed list element type, one row per element, NULL/empty -> zero rows) and composes
  with `LATERAL` and implicit lateral comma joins. Select-list `UNNEST(expr)` binds a
  `BoundExprKind.UnnestCall`; `Project` expands each input row by evaluating all unnest calls,
  taking the maximum list length (0 -> row omitted), emitting one output per position and
  padding shorter/NULL/empty lists with NULL at that position (zip semantics matching DuckDB).
  Scalar UNNEST nested inside larger expressions and recursive/struct-list expansion remain
  unsupported.
- **STRUCT and MAP values**: `DataType` adds generic `Struct`, `Map` and `Any` (dynamic
  extracted-member type), `Value.Struct(Vec<(str, Value)>)`/`Value.Map(Vec<(Value, Value)>)`,
  and `Column.objects` storage (with `Any` columns preserving runtime scalar types). The lexer
  accepts braces and `:=`; the parser parses `{name: expr}`, `{}` and `MAP {key: expr}` literals,
  `STRUCT_PACK(name := expr)` and `ROW(...)` (fields `v1..vn`), `STRUCT(...)`/`ROW(...)`/
  `MAP(K,V)` type declarations, and postfix `.field` lowered to `struct_extract`;
  `BoundExprKind.StructLit`/`MapLit` flow through binder post-aggregate/window contexts and
  optimizer folding/remapping. Binder supports `s.field` / `table.s.field` fallback extraction
  from STRUCT/ANY columns, rejects duplicate struct fields, and treats `ANY` as runtime-typed in
  arithmetic/CASE/coalesce/aggregates. `eval` builds struct/map values, validates non-NULL unique
  map keys (including nested list/struct/map keys via recursive `compare_values`), implements
  `struct_extract`, `list_extract` dispatch for structs/maps, `map`/`map_pack`, `map_keys`,
  `map_values`, `map_entries`, `map_extract`, and `len`/`cardinality`. Display matches DuckDB
  (`{'a': 1}`, `{k=v}`, `{}`); comparisons, equality, grouping, DISTINCT, ORDER BY and
  persistence work over nested struct/map/list values (DBLD9 type tags 13–15 and recursive cell
  tags 6/7). Casts to STRUCT/MAP validate only the outer kind and pass values through; field
  schemas/types are runtime-only, so no member-by-member cast conversion or schema validation
  is performed, and `UNNEST`/aggregates over structs remain limited.
- **JSON scalar subset**: `json.blood` implements a JSON value model (`Null`, `Bool`, `Number` with
  preserved lexical token, `String`, `Array`, `Object`), a strict JSON parser (UTF-8/`\u`
  escapes, surrogate pairs, nesting guard, trailing-comma extension, NaN/Infinity extensions,
  duplicate keys), compact serializer, JSON path/pointer parser/evaluator (`$`, `$.key`,
  quoted keys, `$[n]`, negative/from-end indexes, `$[#-n]`, `$.*`, `$[*]`, pointer paths,
  wildcards returning JSON arrays) and value conversion for `to_json`/`json_object`/`json_array`
  (lists, structs, maps). Evaluator functions: `json` (alias cast), `json_valid`, `json_type`,
  `json_extract`/`json_extract_string`/`json_extract_path`/`json_extract_path_text`,
  `json_array_length`, `json_exists`, `json_keys`, `json_object`, `json_array`,
  `json_quote`/`to_json`, `json_normalize`, `json_structure`; multi-path list arguments return
  lists and wildcard object/array expansion matches DuckDB's JSON-returning extract semantics.
  Lexer adds `->`/`->>` arrow tokens and postfix parsing lowers them to extract/extract_string;
  `JSON` is accepted as a VARCHAR alias with persistence through the normal VARCHAR storage
  path. The file pipeline adds `read_json`/`read_json_auto`/`read_ndjson`/`read_ndjson_auto`
  table functions (single literal path or glob; JSON array, single object, or NDJSON records;
  column-name discovery in first-seen order; per-column type inference with integer/double
  widening and mixed-kind -> VARCHAR fallback; nested lists/structs/maps via generic value
  conversion; alias/projection pushdown; glob schema validation; dynamic LATERAL paths using the
  first registered candidate file's schema) with named reader options parsed from table-function
  arguments (`columns` structs mapped through `parser.parse_type_text` for explicit
  order/selection/types and casts, `format` auto/array/newline_delimited, `records`
  boolean/string forms, `ignore_errors` skipping malformed NDJSON lines/non-object records/cast
  failures, `auto_detect=false` requiring columns, and positive-integer validation for
  `maximum_object_size` without enforcing the size limit). `COPY table|query TO 'file' (FORMAT
  JSON)` writes NDJSON lines or a single top-level JSON array with `ARRAY TRUE`/bare `ARRAY`.
  Remaining limits: no native JSON column type/metadata (`typeof` reports the logical VARCHAR alias), no JSON
  transforms/pretty-printing/`json_group_*` aggregates, no `unstructured`/regex format, input
  decompression/`compression`, partitioning/PER_THREAD_OUTPUT, strict single-record
  `records=false` schema wrapping, enforced `maximum_object_size`, named options on dynamic
  LATERAL paths, `COPY ... FROM` JSON, or JSON `EXPORT/IMPORT DATABASE`, and no
  recursive-descent `$..` paths or full DuckDB JSON error/type-coercion parity.
- **Row-level MVCC store and shared SQL sessions**: `mvcc.blood` stores
  `VersionedRow { row_id, begin_ts, end_ts, values }` chains per table where `end_ts == 0` is the
  live version. `begin` assigns a snapshot timestamp (`commit_seq`), transactions keep
  table-local inserts/updates/deletes overlays (temporary high-bit row ids for inserts), and
  `scan` merges committed versions visible at the snapshot with local changes (updates/deletes
  mask committed rows, own inserts update/delete locally). `scan_at` reads historical rows
  visible at any commit timestamp; `versions` exposes chains. `commit` first validates every
  updated/deleted row still has the same live `begin_ts` as the snapshot (first-committer-wins),
  marks the transaction aborted on conflict without applying any table changes, otherwise
  assigns a new commit timestamp, closes old versions and appends new versions/inserts across
  all tables atomically; `rollback` discards local overlays; `gc_versions(oldest_snapshot)`
  removes historical versions hidden from all newer snapshots. On top, `MvccServer` owns shared
  MVCC state, schema templates (constraints/unique sets/foreign keys) and views, creates
  connection slots via `connect`, materializes snapshot `Database` views with row-id maps, and
  executes real `duckdb.executor.Session` statements per connection. SQL DML compares before/after
  rows to translate INSERT/UPDATE/DELETE into MVCC local operations (own temp row ids, updates,
  deletes), rebuilds the session view from MVCC scans, validates commits across sessions,
  supports autocommit DML and non-transactional DDL/views, blocks DDL while transactions are
  active, and clears conflicted transactions on failed COMMIT. Tests cover snapshot isolation,
  uncommitted invisibility, historical reads, rollback, out-of-order commits, update/delete
  conflicts, multi-table atomic abort, overlays/GC, plus SQL multi-session snapshots, conflict
  abort, DDL/view/autocommit behavior, constraint atomicity and between-commit visibility. Limits:
  coordinator is a single-process API exposed durably via `--mvcc-db`/`run_mvcc_script`; there is
  no long-running network/multi-threaded server, and there is no transactional DDL/index DDL or
  cross-session unique-index conflict validation (local SQL constraints are enforced per session).
  Active transaction contexts, local insert/update/delete overlays and connection-to-transaction
  bindings are persisted in the snapshot's versioned active-transaction section and replayed via
  `build_view`, so open transactions survive restart, stay isolated from other connections and
  can later commit, rollback or detect stale-snapshot conflicts. Durable state uses a
  `DBLM1` snapshot encoded into `DBLB1` blocks and `DBLW2` page-record WAL frames through generic
  `persist` block snapshot helpers; reload reconstructs templates/views, `commit_seq`,
  `next_tx_id`, per-table `next_row_id` and full `VersionedRow` chains (row id, begin/end commit
  timestamps and `DBLD9` cells) so historical `scan_at` snapshots and conflict validation survive
  restart, along with the active-transaction section and connection bindings. Tests cover
  checkpoint/WAL round-trips of version history and active transactions, torn/corrupt WAL fallback,
  the durable CLI script interface, and active-transaction commit/rollback/conflict behavior across
  restarts.
- **Block checkpoints and page-record WAL**: `save_database` encodes the `DBLD9` snapshot and
  wraps it with `encode_block_checkpoint`: header block 0 (`DBLB1`, page size 4096, page count,
  snapshot length, FNV header checksum) followed by fixed-size page blocks each carrying
  `page_id`, `payload_len`, a checksum over page id + payload, and zero padding; `load_database`
  validates header/page checksums, lengths, ids and snapshot assembly (legacy raw `DBLD9` files
  are also accepted). `append_wal` reads the checkpoint page image, replays the existing valid
  `DBLW2` prefix to obtain the latest page image, encodes the new snapshot into pages, diffs
  pages against the latest image, and appends one `DBLW2` record containing a `DBP1` frame with
  snapshot length, page count, `num_pages`, and for each changed page `page_id`, `payload_len`,
  per-page checksum and payload; the record itself is `payload_len:u32 | checksum:u64 | payload`.
  Torn or checksum-invalid tails are truncated on the next append. `apply_page_wal` validates
  the outer checksum, frame magic, shape, ids and per-page checksums before applying all pages
  of a record atomically and stops at the first invalid/torn record;
  `recover_database` loads the `DBLB1` page image (or empty database), applies valid `DBLW2`
  frames (or legacy `DBLW1` snapshots), assembles the snapshot and decodes it;
  `checkpoint_database` writes a consolidated `DBLB1` atomically and removes the WAL sidecar.
  The CLI exposes `--wal` to append a page record instead of checkpointing; normal saves
  checkpoint. Tests cover multi-page snapshots, header/data-page corruption, page-delta WAL
  frames (`changed_pages < checkpoint_pages`), torn/corrupt tails, repair-on-append and per-page
  checksum rejection.
- **Cost-based planner and statistics**: `cost.blood` recomputes lightweight table statistics from
  visible table snapshots (`analyze_table`/`analyze_database`): row count, per-column null count,
  distinct count (via type-tagged `encode_value` keys) and min/max values. `predicate_selectivity`
  handles column-vs-constant `=`, `!=`, `<`, `<=`, `>`, `>=` (discrete integer range fractions and
  numeric ranges), `IS [NOT] NULL`, `BETWEEN`, `IN`, `LIKE`, `AND` (independence product), `OR`
  (inclusion-exclusion) and constant booleans; multi-column equi-join cardinality uses
  `left_rows * right_rows / max(ndv_left, ndv_right)` with distinct-count products per key prefix,
  residual predicates, and outer-join row adjustments; non-equi/cross joins use predicate
  selectivity; aggregates/distinct use group/column distinct products; projections preserve
  column stats for direct column references and introduce unknown-column defaults; sorts add
  `n * log2(n)` cost; limits/setops/windows/recursive CTE estimates propagate. `plan_costs` runs a
  recursive postorder estimator (needed because filter pushdown can create filter nodes after
  their parent join id) and stores `PlanEstimate { rows, cost, selectivity }` per node on
  `QueryPlan.estimates`. Physical choices: an `IndexScan` is replaced by a sequential `Scan` when
  estimated index rows + lookup overhead exceed table-scan cost (e.g. full-range predicates), while
  selective equality/range lookups remain index scans; sorted-input equi joins use `MergeJoin` when
  its lower merge cost beats hash cost, otherwise `HashJoin`; non-equi joins remain nested-loop
  `Join` with quadratic estimated cost. `EXPLAIN` appends a root `-- estimate:` line while
  preserving existing operator text. Tests cover statistics/selectivity/cardinality, index-vs-scan
  and hash-vs-merge/nested-loop choices, filter-pushed join estimates, and EXPLAIN estimates.
- **Statistics-driven join order and merge joins**: `optimizer.blood` tracks static sorted
  output columns through `Sort`/identity `Project`/`Filter`/`Limit` (`sorted_cols`); when a
  `HashJoin`'s leaves are sorted ascending by all simple-column equality keys
  (`can_use_merge_join`), `push_node` emits `MergeJoin`. Executor `MergeJoin` evaluates key
  tuples on single-row combined chunks for both sides, drops NULL keys from matching, sorts
  stable rows by key with `compare_index_keys`, advances matching equal-key groups, evaluates
  residual `ON` predicates and emits unmatched rows for `LEFT`/`RIGHT`/`FULL` (outer NULL-key
  rows remain unmatched). For 3+ base-table inner/cross join chains with simple equality ON
  conjuncts, `try_bind_reordered_joins` reads `Table.total_rows` statistics as cardinality
  estimates, splits ON expressions into equality edges, greedily picks the smallest table
  first and then the smallest table connected to the joined set, builds a reordered hash/cross
  join tree with remapped equality keys/ON expressions, and appends an identity permutation
  `Project` restoring the original FROM column order so parent expressions stay valid. Queries
  with outer joins, derived tables, non-equality predicates or already-minimal order fall back
  to the original binding order. EXPLAIN labels merge joins as `MERGE ... JOIN`.
- **B+ tree indexes**: `CREATE [UNIQUE] INDEX [IF NOT EXISTS] name ON table [USING ART|BTREE]
  (col, ...)` builds `IndexDef` metadata (name, table, resolved column indices, unique flag) and
  an `IndexTree`; `DROP INDEX [IF EXISTS]` removes it and `DROP TABLE` removes its indexes. The
  tree is built bottom-up from non-NULL key tuples (`build_index_tree`): rows are sorted with
  `compare_index_keys`, duplicate keys merge into per-key row-id lists, leaves cap at
  `INDEX_LEAF_CAP = 4` sorted keys, and internal levels group children in `INDEX_FANOUT = 4`
  nodes storing each child's max key as separator (internal `keys.len() == children.len()`). A
  unique index validates existing duplicate non-NULL keys, adds a `UniqueSet` labeled `UNIQUE
  INDEX name`, and dropping it removes that set. `Database.put_table` rebuilds every index tree
  attached to the table, so INSERT/UPDATE/DELETE/CTAS/FK-cascade changes keep trees current;
  UPDATE/DELETE copy rebuilt trees from the candidate catalog; transaction snapshots clone trees.
  In `bind_select`, a single-table `Scan` with top-level `AND`ed comparison/`BETWEEN` constraints
  (either operand order, stable constant expressions) calls `find_index_scan`: constraints are
  mapped to `IndexBoundSpec { key_index, op (=, <, <=, >, >=), value_expr }`, each index is scored
  by its longest usable leading column prefix (equalities can continue to the next column; a
  range stops the prefix), and the `Scan` becomes `IndexScan { table, alias, index, bounds }`.
  Execution evaluates bounds with `eval_const` into `IndexBoundValue`s and calls
  `IndexTree.lookup_bounds`: leading-column bounds form a `LeadingRange`; `index_node_may_match`
  prunes subtrees using node min/max keys; leaf keys are checked against every bound; matching
  row ids are sorted and fetched with `Table.rows_at` (so output preserves table order when no
  ORDER BY is given). The outer `Filter` remains for residual/contradictory predicates. Persistence
  serializes every index tree node (keys as typed cells, row lists, child ids) after the views
  section, validates structural/row/order invariants on load, and `IndexScan` is remapped by
  `plan.import_plan`/optimizer and printed by `EXPLAIN`.
- **Window frames**: parser accepts `ROWS`/`RANGE`/`GROUPS` with `BETWEEN ... AND ...` or a
  single start bound; unbounded-following starts / unbounded-preceding ends are rejected.
  Executor `window_frame_bounds` computes `ROWS` index bounds, `RANGE` peer bounds for
  CURRENT ROW/UNBOUNDED bounds, numeric `RANGE` offset bounds by transforming descending
  order keys to ascending (`-value`) and scanning the partition (numeric offsets are stored as
  `offset_f64`, so decimal bounds such as `5.1 PRECEDING` compare via f64 thresholds), and
  `RANGE` interval offset bounds (`range_interval_bounds`) for
  `DATE`/`TIMESTAMP`/`TIMESTAMPTZ`/`TIME`/`INTERVAL` order keys: temporal thresholds use
  calendar `add_interval_to_timestamp_us` (with month-end clamping), `TIME`/`INTERVAL` keys
  use normalized microseconds, and DESC bounds flip the threshold algebraically. `FrameBound`
  carries an optional arena expression id for dynamic offsets; the binder types/checks these
  expressions (integer for `ROWS`/`GROUPS`, numeric or `INTERVAL` for `RANGE`), records bound
  expression ids on `WindowSpec`, and the executor's `resolve_frame_bound` evaluates them at
  each current row (rejecting NULL and negative values, normalizing interval offsets) before
  reusing the same static frame-bound machinery. Binder validation enforces one `ORDER BY`
  key, compatible numeric/interval offset types, temporal key types for interval offsets,
  rejects interval offsets on `ROWS`/`GROUPS`, and rejects fractional numeric offsets on
  `ROWS`/`GROUPS`. `WindowFrame.exclude` carries `NO OTHERS`/`CURRENT ROW`/`GROUP`/`TIES`;
  `frame_row_excluded` filters rows while aggregate and first/last/nth-value window loops scan
  the base `[lo, hi)` frame (peer equality uses ORDER BY keys, or all partition rows when no
  ORDER BY), and the binder rejects EXCLUDE on ranking/offset functions. Value window arguments
  carry optional secondary `arg_order` keys and `ignore_nulls`; `ordered_frame_rows` sorts frame
  candidates by secondary keys (stable original position tie-break), first/last/nth scans filter
  NULL argument values when `IGNORE NULLS`, and ordered LEAD/LAG operate over the frame's secondary
  ordering (while unordered LEAD/LAG retains whole-partition offset semantics) with default
  evaluation and zero-offset identity. Aggregate windows (including FIRST/LAST window functions
  and DISTINCT) scan `ordered_frame_rows` in secondary order, pass DISTINCT into the accumulator
  seen-set, skip NULL arguments under IGNORE NULLS, and accumulate a fresh accumulator over each
  row's frame; ranking functions ignore frames as in SQL. `AggSpec` carries an optional constant
  second argument for `STRING_AGG`/`GROUP_CONCAT` separators (validated by `bound_is_constant`),
  while `LIST` retains NULL elements and `STRING_AGG` skips them, returning NULL on empty input.
  Additional accumulators share the same `AccState` pipeline: `ANY_VALUE` stores the first
  non-NULL value; `MODE`/`MEDIAN`/`QUANTILE_*` retain non-NULL values and finish by sorting
  with `compare_values` (linear interpolation for `QUANTILE_CONT`, nearest-rank for
  `QUANTILE_DISC`, descending fractions mapped through the sorted index, and median selecting
  interpolation for numeric output or discrete selection for VARCHAR/temporal output);
  `PRODUCT` tracks a running floating product; `BIT_AND`/`BIT_OR`/`BIT_XOR` fold INTEGER values;
  population/sample `STDDEV`/`VARIANCE` use Welford mean/M2 updates. Quantile fractions are
  validated by `validate_quantile_param` as constant numeric expressions in `[-1, 1]` and stored
  on each accumulator at initialization.
- **Views and CTAS**: `CREATE VIEW [IF NOT EXISTS] name [(cols)] AS query` captures the definition
  SQL by source-position slicing; catalog views are rebound through the parser/binder on every
  reference, so data changes are visible immediately and nested views/CTEs/recursive CTEs/windows
  work through the shared query path. `CREATE TABLE [IF NOT EXISTS] AS query` executes the query
  once and materializes rows, types and names as a base table. Views and CTAS tables are persisted
  in `DBLD9`; view resolution and base-table persistence are tested after reload. Temporary
  objects are stored in the same per-session catalog with reserved stored names under
  `temp.main.` (`canonical_object_name`); resolution (`table_index`, `view_index`, `index_index`)
  parses `temp.main.name`/`temp.name`/`main.name` qualifiers, checks temp before persistent for
  unqualified names, and `bind_scan` disambiguates persistent scans as `main.<name>` when a temp
  shadow exists. DDL mutation helpers (`has_stored_*`, `drop_*_exact`, `put_table`) operate by
  exact stored name so shadowed persistent objects are untouched; `DBLD9` encoding skips temp
  tables/views/indexes, and `Session`-local clones isolate temp catalogs between connections.
  Schema DDL tracks non-temporary schema names in `Database.schemas` (`CREATE [OR REPLACE] SCHEMA
  [IF NOT EXISTS]`, `DROP SCHEMA [IF EXISTS] [CASCADE|RESTRICT]`, rejecting `TEMP/TEMPORARY
  SCHEMA` and dropping `main`) and persists them at the end of `DBLD9`. Objects in non-main
  schemas store qualified names (`schema.table`, `schema.view`, `schema.index`), while `main`
  keeps bare stored names and `temp` keeps `temp.main.*`; resolution parses the schema prefix
  against `Database.schemas` / reserved `temp`/`main`, and unqualified names scan
  `Database.search_path` (default `["temp", "main"]`, configured by `SET search_path = 's1, main'`
  / `RESET search_path`). Nested schema names are stored as full paths (`s1.child`,
  `s1.child.grandchild`), `CREATE SCHEMA` validates existing parent paths (with optional
  `memory.` prefix normalization), `DROP SCHEMA ... CASCADE` recursively removes descendant
  schemas plus their non-temp tables/views/indexes and rejects dependents without CASCADE;
  `SET schema = 'path'`/`RESET schema` and `current_schema()`/`current_setting('schema')`
  manage the current namespace. Catalog introspection tables are synthesized in `storage.blood`
  as typed `InlineTable` values and bound before ordinary table/table-function resolution:
  `duckdb_schemas`, `duckdb_tables`, `duckdb_views`, `duckdb_columns`, `duckdb_indexes` and
  `duckdb_databases` accept bare or zero-argument function syntax, reflect live DDL changes,
  decode stored names into catalog/schema/object locations (including `temp.main.*` and
  `@cat:` markers), derive deterministic OIDs for joins, and expose booleans for `internal`,
  `temporary`, `has_primary_key`/`is_unique`. `current_database()` is a non-foldable scalar
  returning `Database.current_catalog`. `duckdb_constraints` walks each table's `ColumnDef`
  NOT NULL/PK flags, `UniqueSet` labels, and `ForeignKey` records to emit generated constraint
  names, rendered `constraint_text`, and list-valued column names/indexes; `duckdb_types` exposes
  the built-in scalar/nested type catalog with deterministic type OIDs and sizes; and
  `duckdb_settings` reports live `TimeZone`, `Calendar`, `default_null_order`/`null_order`,
  `search_path`, and `schema` values matching `current_setting`. `SET`/`RESET null_order` updates
  the same `default_null_order_first` flag, and `DBLD9` appends the null-order flag and time zone
  (decoded optionally for backward compatibility) so session settings survive persistence reloads.
  `duckdb_functions` enumerates the implemented scalar/aggregate/window/table functions with
  deterministic OIDs and return-type categories; `duckdb_sequences` exposes populated sequence
  option/state rows and `duckdb_triggers` exposes trigger timing/event/columns/orientation/body
  SQL rows with WHEN clauses rendered in the `sql` reconstruction. `pg_catalog` compatibility tables map these catalogs into PostgreSQL-style
  `pg_namespace`, `pg_class`, `pg_attribute`, `pg_type`, `pg_constraint`, `pg_views`,
  `pg_settings`, `pg_sequence`/`pg_sequences`, `pg_tables`, `pg_index`/`pg_indexes`,
  `pg_database`, and empty `pg_enum`/`pg_tablespace`/`pg_depend` relations (bare or
  `pg_catalog.` qualified), using stable schema/object OIDs, built-in PostgreSQL type OIDs
  (`int4=23`, `int8=20`, `varchar=1043`, `numeric=1700`, etc.), and `format_type`/
  `pg_catalog.format_pg_type` scalar mappings. The sqllogictest runner treats query blocks with
  no `----` expected-output separator as execution-only smoke checks, matching upstream
  pg_catalog smoke tests, and handles `restart` by filtering temp tables/views/indexes/macros/
  sequences/triggers and clearing prepared statements while retaining persistent catalog state. Triggers are stored as `TriggerDef` entries attached to canonical table names and
  cleaned up with table/schema/attached-catalog drops. `execute_insert`/`execute_update`/
  `execute_delete` fire matching BEFORE/AFTER triggers (statement triggers once with temporary
  OLD/NEW transition tables for `REFERENCING` aliases; row triggers per row with token-aware
  `NEW.col`/`OLD.col` value-literal substitution, bare whole-row `NEW`/`OLD` struct-literal
  substitution, and `NEW.*`/`OLD.*` column-list expansion), execute single-statement
  INSERT/UPDATE/DELETE/MERGE trigger bodies through `run_trigger_sql` using a local Session and
  copy database state back, track `trigger_depth` and a `trigger_expanded_tables` stack (which
  suppresses recursive re-firing for the same table and permits self-target statement MERGE
  trigger bodies), reject recursive table dependency cycles at CREATE time, reject MERGE trigger
  bodies targeting other-triggered tables, validate `FOR EACH ROW` bodies (no BEFORE/REFERENCING/
  UPDATE body, must reference NEW or OLD), enforce DuckDB row-trigger limitation guards
  (reject INSERT row/statement trigger mixing, FROM NEW/OLD table references, generated-column
  base tables, self-target bodies, cascading row triggers, and RETURNING on FOR EACH ROW
  trigger tables), and rely on Session DML snapshots for
  statement-atomic rollback when trigger bodies fail. Explicit `CREATE TEMPORARY/TEMP TRIGGER`
  is rejected; triggers inherit temporariness from their base table, so temp-table triggers
  report `database_name='temp'` and `temporary=true` in `duckdb_triggers`, keep that metadata
  across `ALTER TABLE ... RENAME COLUMN` (with `UPDATE OF` column lists rewritten), and are
  excluded from DBLD9 persistence while persistent triggers survive. `duckdb_triggers` also
  exposes a `for_each` column (`STATEMENT`/`ROW`). Trigger creation validates REFERENCING
  clauses (duplicate OLD/NEW tables, distinct aliases, AFTER-only transition tables, UPDATE OF
  conflicts, OLD on INSERT and NEW on DELETE) and validates statement-trigger bodies by binding
  them against a cloned catalog with temporary transition-alias tables, catching missing tables
  and undeclared alias references at CREATE time; matching triggers fire in alphabetical name
  order. The parser accepts `PRAGMA name`, `PRAGMA name = value`, and `PRAGMA name(args)` and
  lowers them to `Set` statements so common checkpoint/parallelism/thread pragmas parse and
  execute as setting updates or no-ops. The lexer also strips internal numeric literal
  underscores (e.g. `92_000.0`).
  Optional `WHEN (condition)` SQL is parsed after `FOR EACH`/`REFERENCING` (in either order),
  stored in `TriggerDef.when_sql` and DBLD9; row conditions are rewritten per row with the same
  token-aware NEW/OLD substitution and statement conditions are alias-rewritten after temporary
  transition tables are installed, then evaluated through `run_trigger_condition` (a local
  Session executing `SELECT CASE WHEN (cond) THEN TRUE ELSE FALSE END` so NULL conditions are
  false, with trigger depth/context state restored on failure). External IANA/trigger WAL hooks,
  INSTEAD OF triggers are supported on views through `execute_instead_of_insert`/
  `execute_instead_of_update`/`execute_instead_of_delete`: view DML is intercepted before base
  mutation, view rows/schema are materialized from the view definition (or stored snapshot),
  row triggers rewrite NEW/OLD/whole-row values per view schema with WHEN conditions, statement
  triggers use transition aliases, `RETURNING` is supported, and trigger failures roll back
  atomically. `DROP VIEW` and schema/detach cleanup remove view triggers, and triggers on
  non-DUCKDB attached tables are rejected. Multi-statement trigger bodies and non-DML trigger events
  remain unsupported.
  Generated columns are stored in `ColumnDef.generated_sql` (encoded in DBLD9) and validated at
  `CREATE TABLE` time by binding each expression against the table schema and rejecting
  subqueries, unknown names/functions and generated-only tables; shorthand `col AS (expr)`
  infers its type from the bound expression. `evaluate_generated_row` binds generated
  expressions and performs dependency-tolerant multi-pass recomputation (e.g. `g2` declared
  before the `g1` it references) on INSERT VALUES/SELECT and UPDATE, while positional INSERT
  maps only non-generated target columns and trigger OLD/NEW images are recomputed from their
  own base values. `duckdb_columns` reports `is_generated`/`generation_expression`. `ALTER
  TABLE ... ADD COLUMN ... GENERATED`, stored/rowid generated forms and full DuckDB generated
  expression validation remain unsupported. `UPDATE ... SET ... FROM ...` is parsed with comma
  cross joins plus explicit INNER/LEFT/RIGHT/FULL/CROSS JOIN ... ON/USING clauses; the executor
  materializes the target rows into a transient `__duckblood_update_target` table with a
  synthetic `__upd_rowid` column, builds a SELECT joining that target alias to the FROM sources
  with assignments projected as additional columns, and reuses the normal binder/optimizer/
  executor path (covering derived tables, views, table functions, self-joins, correlated
  predicates and generated columns). Result rows are matched back by `__upd_rowid` (last match
  wins for duplicate matches), assigned values are cast to target column types, generated columns
  are recomputed, and the resulting old/new row vectors feed BEFORE/AFTER triggers, FK cascade
  validation, RETURNING and statement snapshots. The helper table is removed on both success and
  failure. Column `DEFAULT` expressions are stored as `ColumnDef.default_sql` (DBLD9-persisted),
  validated at CREATE time against subqueries/aggregates/window functions/column references via
  the expression parser/binder, and evaluated per row by `eval_column_default` for omitted INSERT
  columns, explicit `DEFAULT` markers, `INSERT DEFAULT VALUES`, INSERT SELECT omissions,
  `UPDATE SET col = DEFAULT`, and MERGE INSERT/UPDATE/DEFAULT VALUES/BY NAME omissions.
  `fill_default_columns` only fills unassigned columns so explicit NULLs override defaults;
  defaults support sequences/random/scalar SQL and are exposed through `duckdb_columns`/
  `information_schema.columns`; ALTER ADD COLUMN default SQL is retained for future rows.
  `MERGE INTO` parses target/source aliases, optional `USING (cols)` or `ON`
  predicates, ordered WHEN MATCHED/NOT MATCHED/NOT MATCHED BY SOURCE clauses with optional
  conditions, and UPDATE/DELETE/INSERT/DO NOTHING/ERROR actions plus RETURNING. Execution
  materializes target and source relations (source via a bound query including CTE/subquery/
  VALUES aliases) into temporary tables with synthetic row ids, runs a FULL OUTER JOIN on the
  merge condition, applies clause conditions/actions against the combined schema with merge-aware
  unqualified column resolution, tracks target-row conflicts, preserves generated/CHECK/UNIQUE/
  NOT NULL/FK validation and atomic rollback, returns action counts or `merge_action`-aware
  RETURNING rows, and rejects views/triggered tables as targets. Relation-alias whole-row
  comparisons (`t IS [NOT] DISTINCT FROM q`) are parsed into internal null-safe distinct calls
  and expanded by the binder across the alias fields (excluding synthetic MERGE row-id columns),
  with row-length validation and scalar null-safe semantics; broader MERGE validation/explain
  parity remains unsupported. Prepared statements are stored session-locally in `Session.prepared` through
  `PREPARE name [(types)] AS sql`, executed via `EXECUTE name [(args)]`, and removed by
  `DEALLOCATE`. `EXECUTE` evaluates argument expressions to SQL literals and
  `prepared_substitute` scans raw prepared SQL outside strings/identifiers/comments replacing
  `?`, `?N`, and `$N` with exact argument-count/index checks, reparses the single resulting
  statement, and executes it in the current session so DML/CTEs, triggers, transactions,
  schema changes and row visibility work naturally (DROP TABLE invalidates on next EXECUTE).
  Named `$name` parameters are scanned by `prepared_scan_named` in declaration order and
  substituted by `prepared_substitute_named`; `EXECUTE name(param := expr, ...)` supports
  out-of-order arguments, repeated placeholders, case-insensitive matching, duplicate/unknown
  checks, and declaration-order missing-parameter errors, while mixing named and positional
  parameters is rejected at PREPARE and EXECUTE. At PREPARE time, `prepared_neutralize`
  replaces parameter markers outside strings/comments with an internal call
  `__prepared_param()` that the binder resolves as an unknown `.Any`-typed NULL placeholder,
  then `validate_prepared_statement` parses the single statement, rejects EXPLAIN/CREATE and
  other non-preparable kinds, and binds queries/INSERT/UPDATE/DELETE/MERGE/COPY targets and
  expressions (including target columns, INSERT row arity, WHERE/assignment bindings, MERGE
  source queries, and recursive DML CTE bodies) without executing them; preserving an unknown
  Any type (instead of a VARCHAR NULL literal) allows untyped parameters through COALESCE, CASE,
  window SUM, UNNEST, list functions, and unary minus during validation. Numeric arguments to
  `NOT` are cast to BOOLEAN so prepared boolean parameters accept integer values, and CASE merges
  BOOLEAN/INTEGER branches into BOOLEAN with result casting so mixed prepared parameter usages
  evaluate correctly. The sqllogictest comparator accepts DuckDB's `True`/`False` boolean casing alongside
  lowercase booleans. `EXECUTE ... USING` and full
  per-parameter type inference/bind-once plan caching remain unsupported. `TRUNCATE [TABLE] table [AS/quoted alias] [RESTRICT]` is parsed into
  `StatementKind.Truncate` and routed through the Session statement snapshot; the executor rejects
  `CASCADE` and read-only catalogs, checks inbound and self-referencing foreign keys for existing
  non-NULL references, clears the table's row groups while preserving schema, indexes (rebuilt via
  `put_table`), triggers, checks, and constraints, and returns a `Count` result with the number of
  removed rows. `WITH [RECURSIVE] cte AS (...) UPDATE` parses CTEs before the UPDATE statement,
  stores them on `StatementKind.Update.ctes`, and routes CTE-bearing updates through the same
  synthetic-target query path (even without FROM), attaching CTEs to the root query so they
  resolve from UPDATE FROM, CTE tables/chains, and scalar/IN subqueries in SET/WHERE; triggers,
  RETURNING, generated columns, CHECK constraints and statement snapshots work identically to
  plain UPDATE. INSERT/UPDATE/DELETE statements as CTE bodies remain unsupported. Table CHECK
  constraints are stored as `CheckDef { expression, columns }` entries on
  `Table.checks`, parsed from column-level and table-level CHECK clauses, validated at CREATE
  time (binding against the table qualifier, rejecting subqueries/aggregates/windows/unknown
  references), and encoded in DBLD9. `validate_check_row` binds and evaluates each check per
  row on INSERT/INSERT SELECT/UPDATE/UPDATE FROM (including every matched candidate before
  last-match collapse), FK cascade updates and ALTER COLUMN TYPE; NULL results pass, while
  numeric/decimal/hugeint values are truth-tested, text coerces true/t/1 and false/f/0 with a
  descriptive BOOL conversion error, and unsupported types report DuckDB-style cast errors under
  `Constraint Error: CHECK constraint failed on table "..." with expression CHECK((...))`.
  `duckdb_constraints`, `information_schema.table_constraints`/`constraint_column_usage`/
  `check_constraints`, `duckdb_tables.check_constraint_count` and `pg_class.relchecks` expose
  check metadata with generated names like `t_a_check`. Top-level DML CTE bodies
  (`WITH name AS (INSERT/UPDATE/DELETE ... [RETURNING ...])`) are parsed by `parse_with` into
  `CteDef.dml_sql`/`body_sql`; executor preparation (`prepare_cte_list`) executes them
  sequentially before outer query binding, executes even unreferenced CTE bodies, materializes
  RETURNING rows (or zero-column affected-row counts) into `QueryKind.Materialized` inline
  plans, and exposes earlier DML results to later DML CTE bodies through temporary tables and a
  generated `WITH` prefix. Side effects persist to the session DB, are rolled back on statement
  failure via a database snapshot, honor explicit BEGIN/ROLLBACK, and integrate with outer
  UPDATE/DELETE/INSERT SELECT, triggers, generated columns, CHECK constraints and RETURNING;
  recursive DML CTEs, nested-subquery DML CTEs and DML CTEs in views are rejected. Prepared
  parameterized DML CTEs, `WITH ... MERGE`, CHECK lambda expressions, constraint-name
  preservation and rewriting check expressions on column/table renames or ALTER TABLE ADD
  CONSTRAINT CHECK remain unsupported.
  `information_schema.*`
  virtual tables (`schemata`, `tables`, `columns`, `views`, `table_constraints`,
  `key_column_usage`, `referential_constraints`, `constraint_column_usage`) are bound through
  the same introspection hook, map stored names back to catalog/schema/object metadata, and
  derive key-column/referential rows from `duckdb_constraints`: foreign keys render DuckDB-style
  generated names (`child_cols_refcols_fkey`) and resolve their referenced primary-key/unique
  constraint, update/delete rules, and composite ordinal positions; constraint-column usage
  exposes table/column-to-constraint mappings. Attempts to create objects in
  `information_schema`/`pg_catalog`/`system.*` system catalogs are rejected by
  `canonical_object_name`. Scalar macros are stored as `MacroDef { name, parameters, sql }`
  entries resolved through schema/search-path/attached macro lookup; `CREATE MACRO` validates
  expression syntax and persists non-temp macros in `DBLD9` (after the settings trailer), while
  binder call resolution checks macros before built-in scalar functions, renders caller AST
  arguments back to SQL (`ast_expr_to_sql` covers literals/columns/operators/calls/case/lists/
  struct/map expressions), token-substitutes them into the macro body and rebinds the parsed
  expression in the caller context. This supports nested macros plus scalar subquery, correlated
  subquery, CTE, `IN`, `EXISTS` and struct-extract bodies without needing to import macro
  subplans. Macro parameters parse optional declared types and `:=`/`=`/`DEFAULT` expressions;
  `MacroDef.defaults` stores default SQL, persisted in DBLD9, and `macro_resolve_args` resolves
  positional, named (table macros), and default arguments (defaults may reference earlier
  parameters) before token substitution. Table macros are classified as implicit `LATERAL`
  joins when they take arguments, allowing correlated arguments such as `FROM t i, macro(i.col)`
  by binding the expanded body with the left-row outer schema; CTE binding propagates outer
  scopes for correlated macro CTE bodies. Dotted function-call names
  (`schema.macro(...)`, `catalog.schema.macro(...)`) are parsed for schema/attached-catalog
  invocation, and `duckdb_functions` exposes macro rows with parameters/body and deterministic
  macro OIDs. `ExprArena.call_named` preserves named scalar argument labels so calls like
  `macro(b := 10, a := 3)` resolve out of order through `macro_resolve_args` (positional args are
  filtered by expression id); duplicate/unknown named arguments and missing required parameters
  fail. `validate_scalar_macro_columns` traverses subqueries in scalar macro bodies, collects
  referenced table names, and rejects a macro parameter whose name matches a column of a
  referenced table (e.g. `a` with `SELECT a FROM t` or `SELECT i.a + a FROM t i`). Table macros (`MacroDef.table=true`,
  `AS TABLE query`) are expanded in `bind_table_ref` before ordinary table/function lookup:
  `macro_resolve_args` resolves positional and named/out-of-order arguments plus default SQL
  expressions (defaults may reference earlier parameters), arguments are rendered as SQL and
  token-aware substituted into the body query (skipping strings and qualified identifiers),
  parsed, bound through `bind_query_scoped`, and wrapped with the table alias/column aliases.
  Argument-bearing table macros join as implicit `LATERAL` references using the left-row outer
  schema, and CTE binding propagates outer scopes so correlated macro CTE bodies work; nested
  table macros, schema/attached resolution and zero-argument calls also work. DBLD9 encodes
  per-macro defaults and a per-macro table flag, and `DROP MACRO` versus `DROP MACRO TABLE`
  enforces scalar/table macro kind. Sequences are
  stored as `SequenceDef` entries with start/min/max/increment/cycle/last_value/has_last state,
  schema/attached/temp resolution, and DBLD9 persistence excluding temp sequences.
  `CREATE SEQUENCE` parses options in any order and resolves defaults (positive increment
  defaults min=1/max=i64::MAX/start=min; negative increment defaults min=i64::MIN/max=-1/start=max),
  while `nextval`/`currval` are non-foldable scalar functions. To mutate sequence state during
  expression evaluation, `eval_with_env`/`eval_scalar` and the executor evaluation path take
  `mut db`, threaded through window/join/subquery/DML helpers so per-row and multi-call
  `nextval` increments persist back to the session catalog; cycles wrap at min/max and
  non-cycling overflow fails. `duckdb_sequences` exposes the sequence options/last_value and
  transaction snapshots restore sequence state on `ROLLBACK`. `setval(name, value [, is_called])`
  stores `is_called=true` into last_value/currval and `is_called=false` into a separate
  `pending_next` slot consumed by the next `nextval` without altering `currval`; bounds and
  argument validation are enforced. `ALTER SEQUENCE` supports increment/minvalue/maxvalue/start/
  restart/cycle/NO options and RENAME TO (preserving catalog/schema location), with validation and
  `IF EXISTS` no-op behavior; `pending_next` is encoded in DBLD9 sequence persistence. Internal FK/cascade lookups resolve stored names directly so
  search_path changes do not break stored relationships. `ATTACH`ed catalogs are tracked in
  `Database.attached` (`name`, `path`, per-catalog `schemas`) with `Database.current_catalog`;
  their objects use `@cat:<catalog>|<schema>.<object>` stored names, parsed by catalog-aware
  resolution for qualified and search-path lookups. `ATTACH`/`DETACH` add/remove catalog entries
  and their objects, `USE catalog[.schema]` switches current catalog and search path, and
  attached metadata/objects are persisted in `DBLD9` including `AttachedCatalog.db_type` and
  `readonly`; `ATTACH` parses OR REPLACE/IF NOT EXISTS flags and parenthesized options
  (`TYPE`, `READONLY`/`READ_WRITE`, `IO_MODE`, `STORAGE_VERSION`, `HIDDEN`, `ENCRYPTION_KEY`)
  with duplicate/unknown/NULL-type/boolean validation, rejects in-memory read-only and missing
  `AS` aliases, supports generic in-memory catalogs for non-DUCKDB type names, rejects native
  non-DUCKDB file backends, enforces read-only catalogs for DDL (`canonical_object_name`) and
  DML, and skips writing checkpoints/WAL for read-only detach; external path attachments load DBLD9/DBLB1
  snapshot bytes from `Database.files`/outputs plus optional `.wal` bytes
  (`decode_database_with_wal_bytes`), transform catalog-local objects into `@cat:` objects via
  `extract_attached_catalog`/`import_attached_catalog`/`reload_attached_catalog`, and skip
  external attached objects in the main DBLD9 snapshot (storing metadata only; `:memory:`
  attachments stay inline). `DETACH` stages an extracted catalog checkpoint into
  `Database.outputs` and marks the old `.wal` for deletion; the CLI preloads ATTACH paths and
  `<path>.wal` via `collect_file_refs`, reloads persisted external attachments on main-db open,
  saves still-attached catalogs with `checkpoint_database` or catalog-scoped `append_wal` in
  `--wal` mode, writes staged outputs, and removes marked WAL files. Attached view/trigger
  binding uses catalog/schema context helpers (`with_attached_view_context`/`with_object_context`)
  so catalog-local unqualified/schema-qualified bodies resolve inside their attached catalog. Temp tables carry
  `Table.on_commit_delete` parsed from `ON COMMIT PRESERVE ROWS|DELETE ROWS` (temp tables only);
  explicit `COMMIT` truncates every temporary `on_commit_delete` table (clearing row groups and
  total rows through `put_table` so indexes rebuild), while `ROLLBACK` restores the cloned
  catalog snapshot, preserving pre-transaction rows and discarding tables created in the
  rolled-back transaction.
  Materialized views (`ViewDef.materialized=true`) execute their definition at creation,
  store `materialized_names`/`materialized_types`/`materialized_rows` snapshots, and bind as
  `InlineTable` plans so queries read the snapshot without touching base tables;
  `REFRESH MATERIALIZED VIEW` rebinds/re-executes the stored definition and replaces the
  snapshot, `DROP MATERIALIZED VIEW` enforces the materialized flag, and `DBLD9` persists the
  snapshot flag/names/types/cells (temp materialized views remain excluded). Simple updatable
  views are analyzed on DML (`analyze_updatable_view`): a view must select direct base columns
  (including `*`) with no CTE/join/distinct/aggregate/limit/window and an unmodified table base;
  AST expressions are rewritten into a fresh arena (`rewrite_expr`) mapping view column names to
  base columns and combining the view's WHERE filter with UPDATE/DELETE predicates. INSERT and
  INSERT SELECT map target columns to base columns; RETURNING and computed/non-simple views fail
  with explicit errors.
- **Windows over aggregate queries**: window collection traverses window arguments, partitions and
  order keys for aggregate calls; `bind_aggregate_select` builds `Aggregate -> HAVING -> Window ->
  Project`, binding window specs in post-aggregate context (`RANK() OVER (ORDER BY SUM(x))`,
  `SUM(SUM(x)) OVER ()`) and using window-aware post-aggregate expression rewriting. Hidden
  window keys in grouped `ORDER BY` are supported; duplicate/window `DISTINCT` restrictions still
  apply.
- **Foreign keys**: column-level `REFERENCES` and table-level `FOREIGN KEY (...) REFERENCES ...`
  resolve against the referenced table's PRIMARY KEY or a UNIQUE set (omitted referenced columns
  default to the primary key). Enforcement is RESTRICT: NULL child keys skip validation, failed
  child inserts/updates roll back atomically by validating against a candidate catalog clone, and
  parent UPDATE/DELETE revalidates all referencing child tables (including self-references).
  Dropping a referenced table is rejected while a referencing table definition remains.
- **SQL table functions and external bytes**: `TableRef.function_args` represents calls such as
  `read_csv('file', false)` / `read_parquet('file')`, as well as integer `range(...)` and
  `generate_series(...)` calls (which compile to `RangeFunction` nodes evaluated at runtime from
  constant or outer-column arguments). Because the engine core is pure (no `Fs` capability), the
  CLI parses the script and persisted view SQL, collects literal table-function paths with
  `binder.collect_file_refs`, reads those bytes using its own `Fs` capability, and registers them
  in `Database.files` (embedders use `Database.add_file`). The binder resolves literal file
  functions into an `InlineTable` plan node; `EXPLAIN` shows `INLINE TABLE [N rows]`. For
  non-literal path expressions (e.g. `LATERAL read_csv(p.path)`), `bind_dynamic_file_function`
  binds the path expression with the outer scope, infers output names/types from the first
  registered candidate file, and emits `DynamicTableFunction`; `EXPLAIN` shows `DYNAMIC
  read_csv [...]`, and execution evaluates the path against the current outer row, parses the
  registered bytes and validates/casts columns. CSV/Parquet scans therefore behave like ordinary
  relations for filters, joins, aggregates, windows, views, CTAS and persistence;
  table-function/derived-table column alias lists rename output columns.
- **Projection and row-group pushdown**: for a single-table `FROM read_csv/read_parquet` query, the
  binder computes a `ScanHint` from SELECT/WHERE/GROUP/HAVING/ORDER column references (disabling
  projection when `*` or subqueries make it unsafe). Parquet scans decode only projected leaf
  columns (`COUNT(*)` with no column filters projects zero columns and only counts surviving
  rows); simple comparison conjuncts on one column and literal are translated to
  `parquet.Predicate`s and passed to `row_group_can_match`, so statistics-prunable row groups are
  skipped before decoding. The outer Filter still evaluates the original predicate, preserving
  correctness for rows inside surviving groups. `file_row_number.parquet` (10 row groups) prunes
  to exactly 1000 materialized rows for `seq < 1000` as shown by EXPLAIN.
- **Parquet page indexes and Bloom metadata**: metadata decoding reads `ColumnChunk` page-index
  offsets/lengths (`offset_index_offset/length`, `column_index_offset/length`) and
  `ColumnMetaData` Bloom-filter offsets/lengths (`bloom_filter_offset/length`).
  `read_offset_index_slice`/`read_column_index_slice` decode Thrift `OffsetIndex`
  (`PageLocation{offset, compressed_page_size, first_row_index}`) and `ColumnIndex`
  (`null_pages`, `min_values`, `max_values`, `boundary_order`, optional `null_counts`);
  `read_bloom_filter_slice` returns the raw Bloom block bytes.
- **Bloom-filter membership and writing**: `bloom.blood` implements XXH64 (known seed-0 vectors
  plus byte/u32/u64/string hashing), the Parquet Split Block Bloom Filter (8 masked 32-bit words
  per 32-byte block, power-of-two block count, `BloomFilter.new/from_bytes/to_bytes/to_wire/insert/contains`),
  and `BloomFilterHeader` CompactProtocol decoding/encoding (validates `numBytes > 0`, multiple of
  32, BLOCK/XXHASH/UNCOMPRESSED unions, exact offset/length bounds). `read_bloom_filter` strictly
  validates offset/length/header, while `try_read_bloom_filter` maps any malformed/unsupported
  filter to `None` so scans never fail on corrupt metadata; `bloom_filter_excludes` supports
  equality predicates on signed INT32/INT64, DOUBLE (including +/-0 and NaN conservatism), and
  BYTE_ARRAY. `row_group_bloom_can_match` prunes row groups when any equality predicate is
  excluded and is composed with statistics and page-index pruning in
  `read_table_slice_projected`. The writer emits a bloom module per column/row-group by default
  (`WriteOptions.write_bloom_filters`, SQL `WRITE_BLOOM_FILTER`), sizing filters from non-null
  entry counts (power-of-two blocks, 1 MiB cap), storing `bloom_filter_offset`/`bloom_filter_length`
  in `ColumnMetaData`, and hashing the same INT64/DOUBLE/BYTE_ARRAY physical values.
  `read_table_slice_projected` validates monotonic, zero-based page layouts and page/index array
  lengths, then evaluates `page_stats_can_match` per page against predicates and clears
  non-matching row ranges in `QueryScratch.sel_bits` (falling back to full row-group scans for
  files without page indexes or invalid layouts). `read_scan_chunk` skips decoding unselected
  pages and emits only selected rows from partially selected pages, so page skipping composes
  with projection pruning and the outer filter preserves exact results. Upstream
  `page_index/spark_row_groups_v2.parquet` (one 4000-row row group / 16 pages) prunes
  `id = 3000` to one 250-row page; `multi_bloom_a/b/c.parquet` exercise 47-byte Bloom blocks and
  membership/pruning (a contains 1, b/c exclude 1); malformed Bloom fixtures disable pruning.
- **Multi-file globs**: `Database.file_paths_matching` resolves exact paths and `*`/`?` patterns
  over registered input bytes and COPY outputs, sorted by path. CSV files must share header,
  column names and inferred types; Parquet files must share leaf names/types; Arrow files must
  share column names/types. The CLI expands
  glob patterns against the filesystem with `Fs.list` + `glob_match` before registering bytes.
- **COPY TO and output registry**: `COPY table|(query) TO 'path' [(FORMAT
  CSV|PARQUET|JSON|ARROW|IPC|ARROW_STREAM|IPC_STREAM [, HEADER TRUE|FALSE] [, DICTIONARY
  TRUE|FALSE])]` writes into `Database.outputs` (not directly to disk, preserving the pure
  core). CSV output uses RFC 4180 quoting and empty NULLs; JSON writes NDJSON or an `ARRAY`
  wrapper; Arrow IPC writes file or stream framing via `arrow.blood`, with `DICTIONARY TRUE`
  encoding non-empty top-level VARCHAR columns; Parquet output uses the flat writer. Outputs are
  immediately visible to table-function glob scans in the same session and the CLI flushes them
  atomically after successful execution. Materializing a COPY output with CTAS persists it in
  `DBLD9` like any other table.
- **Parquet writer statistics**: `WriteOptions { row_group_size, compression, write_bloom_filters }` drives
  `write_result_with_options`; the writer chunks rows into `ceil(rows / row_group_size)` row
  groups (one empty row group for zero rows), writes each column as a page with
  `uncompressed_page_size = body.len` and `compressed_page_size = stored.len`, and records
  per-row-group `total_byte_size` plus per-chunk offsets/compressed/uncompressed sizes. SNAPPY
  bodies are produced with `snappy.compress` (raw block, matching the reader's
  `snappy.uncompressed_length`/`decompress_slice` path); `WriteOptions.default()` is 122,880
  rows with Snappy. Each column chunk writes a Thrift `Statistics` struct (`null_count`, modern
  `min_value`/`max_value`; min/max omitted for all-null or NaN-containing doubles) and the footer
  writes `ColumnOrder` `TYPE_DEFINED_ORDER` entries for every leaf, so the existing
  `stats_can_match`/`row_group_can_match` machinery prunes writer-produced row groups from SQL
  predicates. SQL COPY parses `COMPRESSION`, `ROW_GROUP_SIZE` and `WRITE_BLOOM_FILTER`, rejects
  non-positive sizes/unsupported codecs, keeps CSV separate, and routes default Parquet COPY
  through `write_result_slice` and optioned COPY through `write_result_with_options`. Each
  column/row-group also writes a Bloom filter module by default unless disabled, including for
  SQL COPY outputs; the writer tests verify metadata offsets/lengths, membership of present and
  absence of in-range values, that Bloom-proven-absent equality predicates prune all row groups,
  and that `WRITE_BLOOM_FILTER FALSE` omits filter metadata while preserving readable output.
- **Parquet validation against DuckDB fixtures**: `table_functions_tests.blood` reads upstream
  files directly: `required_dictionary_single_page.parquet` (6001 rows, min=max=1),
  `no_stats.parquet` (1 row, x=1), `test/sql/copy/parquet/issue_27456_constant_stats.parquet`
  (rid 0..5, c = NULL,x,NULL,x,NULL,x; IS NULL/IS NOT NULL filters), and
  `lineitem-top10000.gzip.parquet` (COUNT=10000, `(l_partkey,l_orderkey)` first two rows
  `(155190,1),(67310,1)`, `l_orderkey < 100` count=105, TPC-H Q1-style four-group aggregation and
  a Q3-style top-revenue-orders query). CTAS from the Parquet scan persists in `DBLD9` and a view
  over `read_parquet` rebinds after `--db` reload/CLI preload.
- **Arrow IPC file and stream formats**: `arrow.blood` implements a small FlatBuffers writer
  (backwards buffer, vtable/table layout, relative uoffsets, offset/struct vectors, 8-byte
  message-aligned finish) plus matching readers. The IPC file writer emits `ARROW1` magic + 2 pad
  bytes, a Schema `Message`, dictionary/record-batch encapsulated messages with recursive buffers
  (validity bitmap only when nulls exist, int64/double values, bit-packed booleans, int32 UTF-8
  offsets + data, list offsets + child arrays, struct validity + child arrays), an EOS marker
  (`0xFFFFFFFF` + length 0), a Footer with dictionary/record-batch `Block`s `{offset,
  metaDataLength, bodyLength}`, footer length and trailing magic. The stream writer emits the
  Schema/DictionaryBatch/RecordBatch/EOS message sequence without magic/footer;
  `read_arrow`/`read_ipc` auto-detect file vs stream by leading magic and read message sequences
  through EOS. Nested schema is represented with child `Field` tables (LIST has one child;
  STRUCT has named children) and record batches with pre-order `FieldNode`/buffer streams; the
  reader recursively decodes child arrays and the writer infers struct child names/types and
  generic list element types from values (typed lists use `list_element`). Dictionary support
  parses `DictionaryEncoding` id/index-type metadata, consumes footer dictionary blocks or
  stream `DictionaryBatch` messages before batches, decodes signed int8/16/32/64 index buffers
  into the dictionary values, and applies replacement or delta dictionary updates. Body
  compression support reads `RecordBatch`/`DictionaryBatch` `BodyCompression` metadata (codec
  ZSTD, BUFFER method), strips each buffer's 8-byte little-endian uncompressed length prefix,
  decompresses ZSTD frames (with `-1` raw-buffer fallback), and validates decompressed lengths;
  the writer emits the same metadata and per-buffer `[uncompressed_len:u64][zstd_frame]` encoding
  when `COMPRESSION ZSTD` is requested for file or stream output (including dictionary batches
  and nested/date/timestamp buffers), validated against PyArrow compressed readers and
  `arrow_zstd_fixture.arrow`/`.stream`. By default the
  writer emits plain encoding; `COPY ... (FORMAT ARROW|IPC|ARROW_STREAM|IPC_STREAM, DICTIONARY
  TRUE)` encodes non-empty top-level VARCHAR columns as signed int32 dictionary indices, gathers
  unique non-null values in first-seen order (including empty strings) into DictionaryBatch
  arrays, and emits dictionary blocks/messages before the record batch (PyArrow reads the output
  as `dictionary<values=string, indices=int32>`). `COPY ... FORMAT
  ARROW|IPC|ARROW_STREAM|IPC_STREAM` stores bytes in `Database.outputs`; `read_arrow`/`read_ipc`
  resolve literal paths/globs, check same-schema globs, apply projection pushdown/column aliases,
  and compose with filters/aggregates/struct/list extraction. PyArrow 27 fixtures
  (`arrow_primitive_fixture.arrow`, `arrow_nested_fixture.arrow`,
  `arrow_dictionary_fixture.arrow`, `arrow_stream_fixture.stream`) verify real-reader
  compatibility, and PyArrow opens the writer's flat, nested, schema-only file and stream
  outputs with identical names/types/values, including `DICTIONARY TRUE` outputs validated as
  dictionary-typed by PyArrow. Remaining limits: no Arrow C Data interface/native Arrow table
  conversion, no nested-column dictionary writing or configurable dictionary index width, LZ4_FRAME
  body compression, float32, binary/temporal/decimal/large UTF-8/large list,
  MAP/union/fixed-size-list/run-end/view types, dynamic lateral paths, multi-batch writing, or
  schema evolution/`union_by_name` globs.
- **ALTER TABLE**: `ALTER TABLE ... RENAME TO` preserves data and updates index table names plus all foreign-key `ref_table` names; `RENAME COLUMN` updates `ColumnDef` names and foreign-key `ref_columns` names; `ADD COLUMN` evaluates a constant `DEFAULT` once, casts it to the new column type, appends a column to each existing `RowGroup`, fills existing rows (NULL when no default, rejecting NOT NULL on non-empty tables), optionally rejects a non-null UNIQUE default over multiple rows and adds a UNIQUE set, and lets later inserts/selects use the column; `ADD PRIMARY KEY|UNIQUE` validates existing NULL/duplicate rows, marks PK columns NOT NULL, and appends a UniqueSet; `SET/DROP NOT NULL` validates existing NULLs and rejects dropping NOT NULL from primary-key columns; `ALTER COLUMN TYPE`/`SET DATA TYPE` optionally binds and evaluates a `USING` expression per old row, casts results to the new type, rebuilds row groups/index trees and validates FKs atomically; `DROP COLUMN` rejects constraints/indexes/FKs referencing the column, removes the column from every row group/definition, and decrements ordinals in `UniqueSet`/`ForeignKey`/`IndexDef`. Syntax/duplicate/nonexistent-column errors are raised through `SqlError`; `ALTER TABLE ... DROP CONSTRAINT` and unsupported ALTER forms fail with a readable error. Blood tests (`alter_tests.blood`) cover all of the above plus FK rename propagation, rollback, failed-cast atomicity and checkpoint/WAL reload; 31 unmodified upstream `duckdb/test/sql/alter/**` files (256 cases) run through the sqllogictest runner. Remaining limits: no SET/DROP DEFAULT, collation changes, generated-column alteration, CHECK/FK constraint addition, or altering views/schemas.
- **CSV ingestion**: the `--csv TABLE=FILE` CLI option (and `duckblood.csv.import_csv`) loads a
  header-based CSV into a base table, inferring column types and mapping unquoted empty cells to
  NULL. Because it becomes a normal catalog table, views, constraints, queries, CTAS and `--db`
  persistence all compose with it.
- **INSERT ... SELECT**: parser accepts a query after the optional target column list; execution
  binds/optimizes/executes the query against the current catalog, maps result columns to target
  columns, appends to a table clone (so constraints may reject atomically), and publishes only on
  success. CTEs, set operations, aggregates, windows and expressions in the source query are
  already covered by the shared binder/executor path.
- **List/helper functions for prepared queries**: `list_aggregate` (`min`/`max`/`sum`/`avg`/`count`), `flatten`, `list_value`/`list_pack`, scalar `range(...)`, string `array_slice`, and `to_years` are implemented through the scalar binder/evaluator; list literals allow NULLs in any position without poisoning element type inference. Sqllogictest query blocks synthesize DML affected-row counts, compare booleans `true`/`false` with `1`/`0`/case variants, compare numeric cells numerically (`43` vs `43.0`), and execute `loop i start stop ... endloop` bodies repeatedly.
- **Misc parser/runtime parity**: `RETURNING * EXCLUDE (...)`/`* REPLACE (expr AS col)`, virtual `rowid` BIGINT typing with arithmetic propagation in DELETE RETURNING, schema-qualified RETURNING column resolution with qualifier validation, RETURNING subquery rejection, and sqllogictest `mode skip`/`mode unskip` exclusion; `OVERRIDING [SYSTEM|USER] VALUE` is accepted/ignored on INSERT and rejected with `DEFAULT VALUES`; comma tuple expressions `(a, b, ...)` lower to `STRUCT(v1, v2, ...)` enabling tuple `IN`; `CREATE TYPE name AS type|ENUM(...)` parses as a no-op DDL statement; `DESCRIBE`/`SUMMARIZE [query]` return column metadata in top-level and prepared forms; `COPY table FROM 'csv'` imports registered/output CSV bytes through the normal insert/trigger/constraint path; unary negation promotes INT64_MIN to HUGEINT; OFFSET-before-LIMIT and prepared LIMIT/OFFSET placeholders are accepted.
- **INSERT BY NAME/POSITION**: parser accepts `BY NAME`/`BY POSITION` after the target table
  (rejecting explicit column lists with BY NAME and VALUES with BY NAME); `execute_insert_query`
  maps each query result field name to a target table column (duplicate/missing/generated/rowid
  columns rejected), leaves omitted columns to default/generated handling, and composes with
  `INSERT OR IGNORE`/`OR REPLACE` and ON CONFLICT paths. The `SHORT` type name aliases BIGINT,
  and parenthesized INSERT SELECT queries are parsed without being mistaken for column lists.
- **INSERT ... ON CONFLICT**: parsed into `ConflictClause { target_columns, constraint_name,
  do_update, assignments, where_expr }` on `Insert`/`InsertQuery`. Execution validates the
  conflict target against `Table.unique_sets` (explicit column lists, constraint labels, implicit
  single-constraint DO UPDATE, and all-constraint DO NOTHING), materializes candidate rows with
  defaults/generated columns/type coercion, then processes rows sequentially against a growing
  row list so duplicate input keys update the same row. Conflict lookup skips NULL keys and
  compares identical values; DO NOTHING skips conflicts, DO UPDATE binds assignments and `WHERE`;
  duplicate candidates matching a row inserted earlier in the same statement replace the last
  candidate instead of re-applying the update, matching DuckDB's mixed-conflict behavior
  against a combined schema with target columns (aliased when `INSERT INTO table AS alias` is
  used) plus an `excluded` STRUCT field (resolved via the binder's struct-field fallback),
  evaluates `DEFAULT` assignments through `eval_column_default`, recomputes generated
  columns/checks, and rebuilds the table atomically (rechecking all unique and foreign-key
  constraints). `INSERT OR IGNORE` synthesizes an all-constraint DO NOTHING clause and
  `INSERT OR REPLACE` synthesizes `replace_all` DO UPDATE assignments over every non-generated
  column from `excluded`; combining `INSERT OR ...` with an explicit `ON CONFLICT` is rejected, and
  using `excluded` as the insert target alias is rejected as ambiguous. Conflict statements return affected-row counts, decompose
  `RETURNING` to inserted/updated final rows with updated-row deduplication, fire statement
  INSERT triggers (NEW transition aliases see only inserted rows), and reject FOR EACH ROW
  triggers or `REFERENCING NEW TABLE AS` DO UPDATE bodies. Limits: partial-index/expression
  conflict-target predicates are not implemented.

## Known deltas from DuckDB

- Vectorized execution is per-row at operator boundaries rather than SIMD/vector kernels; there is
  no parallelism or spilling.
- Equality joins use hash execution or merge execution when both inputs are statically sorted
  ascending by the join keys, with a nested-loop fallback for non-equi/cross joins. `cost.blood`
  provides column statistics, selectivity/cardinality/cost estimates and cost-based scan/join
  physical choices (sequential vs index scan, hash vs merge join), but join-order optimization is
  still the greedy table-row-count heuristic for chains of 3+ base-table inner/cross joins only
  (no histograms, full Selinger/interesting-order join search over outer joins/derived tables, or
  sort-placement planning across multi-way joins).
- Correlated subqueries are executed row-by-row rather than decorrelated into joins; `LATERAL`
  derived tables, `LATERAL (VALUES ...)` and `LATERAL` table functions execute per left row for
  inner/cross/left/right/full joins. Table functions are limited to `read_csv`/`read_parquet`
  (literal paths/globs or dynamic/correlated path expressions with schema inferred from a
  registered candidate file), `range`/`generate_series` (integer expressions), and `UNNEST`
  (typed flat/nested list tables/literals); select-list UNNEST works but nested UNNEST inside
  arbitrary expressions is not supported; arbitrary table-function argument expressions are not
  supported. Recursive CTEs support a single self-recursive UNION [ALL]
  term per CTE (no mutual recursion or `USING KEY` clauses) and cap UNION ALL
  recursion at 10,000 iterations. Non-selected window expressions in non-aggregate `ORDER BY`
  are rejected. Views are read-only definitions; ordinary views are non-materialized and rebound
  on demand, while materialized views serve stored snapshots refreshed explicitly (simple
  single-table column/star views are updatable for INSERT/UPDATE/DELETE; complex updatable views,
  incremental materialized-view refresh and dependency invalidation are unsupported; `CREATE OR REPLACE` and
  `TEMP`/`TEMPORARY` shadow persistent objects via
  per-session `temp.main.*` stored names; nested schema paths and attached catalogs with
  cross-catalog qualifiers are supported (attached files are not loaded separately; full
  system-catalog breadth (complete PostgreSQL catalog compatibility, full settings catalogue
  breadth and column comments/default metadata) is not implemented;
  `ALTER SEQUENCE ... OWNED BY`, `DEFAULT nextval(...)` dependency tracking, nested attached catalogs/`ATTACH TYPE` storage backends and per-statement external attached checkpointing, trigger multi-statement bodies/non-DML events, `ALTER TABLE ... ADD COLUMN ... GENERATED`
  /stored generated physical modes, native non-DUCKDB file storage backends, actual extension loading (`LOAD` is a no-op stub), full per-parameter prepared type inference/bind-once plan caching, CHECK lambda/rename/ADD CONSTRAINT support, and macro
  declared-parameter-type enforcement/recursive macro depth guards are not supported), `ON COMMIT DELETE ROWS` cleanup occurs on explicit `COMMIT` rather than
  autocommit statement boundaries; temp catalogs are intentionally session-local and are not
  persisted across MVCC restarts). Indexes are persistent B+ tree secondary structures rebuilt
  on DML with equality/range/BETWEEN/composite-prefix scans (no OR/IN/expression/partial index
  support, no incremental concurrent split/merge maintenance, and no compressed ART nodes). Foreign keys support `CASCADE`,
  `SET NULL`, `RESTRICT` and `NO ACTION`, with a 32-level cascade guard (no `SET DEFAULT`,
  deferrable constraints, or `MATCH FULL/PARTIAL` modes). `read_csv`/`read_parquet` accept literal
  paths/globs (and an optional boolean header flag for CSV) and scan registered byte blobs into
  memory: globs are non-recursive `*`/`?`, pushdown covers single-table projections and simple
  comparison conjuncts at row-group granularity only, and there is no MAP/UNION, legacy repeated-leaf or
  INT96/FLOAT16 Parquet support (nested LIST/STRUCT is supported; nested predicate pushdown is skipped and nested floats write as DOUBLE). The writer supports multiple row groups and
  UNCOMPRESSED/SNAPPY pages, min/max/null-count column statistics, flat DECIMAL/HUGEINT/UHUGEINT (as DECIMAL-annotated FIXED_LEN_BYTE_ARRAY), INTERVAL (FLBA 12 months/days/millis), and TIMESTAMPTZ (INT64 TIMESTAMP_MICROS) columns, and flat primitive Split Block
  Bloom filters (INT64/DOUBLE/BYTE_ARRAY, on by default, opt-out via `WRITE_BLOOM_FILTER FALSE`),
  but not GZIP/ZSTD/LZ4/Brotli, dictionary encoding, distinct counts, page-index writing, or
  Bloom filters for nested/temporal/interval/UUID/decimal values. The reader uses Bloom
  membership pruning only for simple equality predicates on flat primitive columns (no IN/OR,
  temporal/interval/UUID, nested-leaf, or coalesced Bloom reads) and true page-level predicate
  skipping when flat files carry `ColumnIndex`/`OffsetIndex`; JSON has a separate file pipeline
(`read_json*` and `COPY ... FORMAT JSON`) and Arrow IPC has a file + stream reader/writer for
flat primitives, recursive LIST/STRUCT and dictionary columns (`read_arrow`/`read_ipc`,
`COPY ... FORMAT ARROW|IPC|ARROW_STREAM|IPC_STREAM` with optional `DICTIONARY TRUE` top-level
VARCHAR int32 encoding, DECIMAL128/DECIMAL256, HUGEINT/UHUGEINT as decimal256(39,0), TIMESTAMPTZ as timestamp[us, tz=UTC], INTERVAL as month_day_nano, and `COMPRESSION ZSTD` bodies), but there is no Arrow C Data/table
conversion, LZ4 compression, or nested-column dictionary writer. The
  vendored Parquet reader itself is early/alpha and inherits those limits.
- Scalar types are `BOOLEAN`, `BIGINT`, `DOUBLE`, `DECIMAL(p,s)`, `HUGEINT`, `UHUGEINT`, `VARCHAR`, `UTINYINT`, `USMALLINT`, `UINTEGER`, `UBIGINT`, `DATE`, `TIMESTAMP`, `TIMESTAMPTZ`, `TIME`, `INTERVAL`; flat and one-level nested typed
  lists (`T[]`, `T[][]`, generic `LIST`) and generic `STRUCT`/`MAP` types (runtime field/key
  layout, dynamic `ANY` member extraction, pass-through casts, no schema-aware member conversion
  or validation) exist, but arbitrary-depth typed lists and blobs do not. UNNEST works as a table function/LATERAL source and as top-level select-list row
  expansion, but not nested inside arbitrary expressions or over struct/map fields/values.
  Native `DATE`/`TIMESTAMP`/`TIME` additions cover parsing/formatting, casts, comparisons, persistence, Arrow IPC date/timestamp/time round-trips and `epoch`/`extract`/`date_part`/`date_trunc`/`make_time`/`make_timestamp`; unsigned UINT8/16/32/64 types cover casts, comparisons, checked arithmetic, TRY fallback, persistence and Arrow IPC unsigned/time mappings; TIMESTAMPTZ covers UTC-stored offset/IANA-zone-suffix parsing, UTC rendering, TIMESTAMP CAST/TRY_CAST, persistence, Arrow/Parquet serialization, embedded common-zone US/EU/AU DST rules, AT TIME ZONE/timezone(), SET TimeZone validation/current_setting, expression-level session-zone casts and date_diff, but not historical tzdata, direct session-zone TIMESTAMPTZ display, TIMETZ/TIMESTAMPTZ_NS, timezone-aware interval arithmetic, Calendar systems or the disable_timestamptz_casts setting (DECIMAL covers exact casts/rounding, comparisons, `+`/`-`/`*` precision promotion/overflow, SUM/FIRST/LAST/decimal_average aggregates, decimal_division, persistence, unsigned DECIMAL auto-cast and Arrow/Parquet serialization, but not results wider than 38 digits or mixed-scale list-literal inference; HUGEINT/UHUGEINT cover casts/TRY_CAST, arithmetic, comparisons, scalar functions, persistence and Arrow/Parquet DECIMAL(39,0) serialization, but not BIGNUM; INTERVAL covers parsing/formatting, normalized comparisons, DATE/TIMESTAMP +/- INTERVAL, CAST/TRY_CAST, persistence, Arrow month_day_nano and Parquet FLBA(12) serialization, but not interval multiply/divide, `normalized_interval`, `justify_*`, `to_*` constructors, or sub-millisecond Parquet fidelity), and string comparisons against DATE/TIMESTAMP/TIME fall back to text when the string is not parseable as a temporal value. JSON document operations
  are implemented as a scalar-function subset over VARCHAR/JSON-aliased text rather than a
  native JSON storage/type implementation; a JSON file pipeline (`read_json*` with named reader
  options and `COPY ... FORMAT JSON` NDJSON/`ARRAY`) and an Arrow IPC file+stream pipeline
  (flat primitives, recursive LIST/STRUCT and read-side dictionary columns, `read_arrow`/
  `read_ipc` and `COPY ... FORMAT ARROW|IPC|ARROW_STREAM|IPC_STREAM` with optional `DICTIONARY
  TRUE` VARCHAR encoding and ZSTD body compression) exist, but there is no Arrow C Data/Arrow
  table interchange, native JSON type, or full DuckDB JSON reader/writer option parity.
- Persistence uses block-level `DBLB1` checkpoints and page-record `DBLW2` WAL frames, but the
  page payload is still a whole-database snapshot encoding; standalone SQL `Session`
  transactions remain whole-database snapshots, while the `MvccServer` coordinator executes
  multi-session SQL statements against row-level MVCC versions and conflicts and is exposed
  durably through the `--mvcc-db` CLI/session interface with `DBLM1` version chains stored in
  `DBLB1` checkpoints and `DBLW2` page WAL records. The coordinator is single-process/single-threaded
  with no long-running server; active transaction contexts and connection bindings do survive
  restarts via `DBLM1`, but transactional/index DDL while MVCC transactions are active and
  cross-session unique-index conflict validation are not supported. There is no buffer pool/eviction,
  row-level physical redo/undo log attached to persistence, concurrent checkpointing, group
  commit/fsync-directory durability protocol, parallel execution, or concurrent multi-threaded
  writer manager.
- The SQL grammar is a practical subset: `ALTER TABLE` supports RENAME TO, RENAME COLUMN, ADD/DROP COLUMN, ADD PRIMARY KEY/UNIQUE and ALTER COLUMN nullability/TYPE USING (no SET/DROP DEFAULT, collation changes, generated columns, CHECK/FK constraint addition, or view/schema alterations), and there is no `DELETE ... USING`;
  `SET`/`PRAGMA` cover a subset of settings plus no-op PRAGMA flags (unknown settings ignored);
  `COPY` supports CSV/Parquet/JSON/Arrow output (no file import). Table-function calls in `FROM` are limited to `read_csv`,
  `read_csv_auto`, `read_parquet`, `range` and `generate_series`; `VALUES (row), ...` queries are
  supported inside `FROM`/`LATERAL` and as standalone queries.
