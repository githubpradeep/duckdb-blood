#!/usr/bin/env python3
"""Run the OLAP Arena side-by-side demo: DuckDB vs duckblood.

Both engines execute the same SQL over the same deterministic CSV dataset.
The script verifies result-set equality and writes a self-contained HTML
dashboard plus a JSON results file.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "dashboard_template.html"

QUERIES = [
    {
        "id": "filter_group_aggregate",
        "title": "Filter + GROUP BY + Aggregates",
        "blurb": "Scan, filter to 2024, aggregate revenue by region.",
        "sql": (
            "SELECT r.region_name, COUNT(*) AS orders, SUM(s.amount) AS revenue, "
            "MIN(s.amount) AS min_amount, MAX(s.amount) AS max_amount "
            "FROM sales s JOIN regions r ON s.region_id = r.region_id "
            "WHERE s.year = 2024 "
            "GROUP BY r.region_name ORDER BY revenue DESC, r.region_name"
        ),
    },
    {
        "id": "multi_join_aggregate",
        "title": "4-way JOIN + Filter + Aggregate",
        "blurb": "Join sales to customers, products and regions, then aggregate hardware/cloud revenue.",
        "sql": (
            "SELECT r.region_name, p.category, COUNT(*) AS orders, SUM(s.amount) AS revenue "
            "FROM sales s "
            "JOIN customers c ON s.customer_id = c.customer_id "
            "JOIN products p ON s.product_id = p.product_id "
            "JOIN regions r ON s.region_id = r.region_id "
            "WHERE s.year = 2024 AND p.category IN ('hardware', 'cloud') "
            "GROUP BY r.region_name, p.category "
            "ORDER BY revenue DESC, r.region_name, p.category"
        ),
    },
    {
        "id": "cte_window_rank",
        "title": "CTE + JOIN + Window RANK",
        "blurb": "Aggregate customer spend in 2024, then rank the top 3 customers per segment.",
        "sql": (
            "WITH customer_totals AS ("
            "  SELECT c.segment, s.customer_id, SUM(s.amount) AS total_spend, COUNT(*) AS order_count "
            "  FROM sales s JOIN customers c ON s.customer_id = c.customer_id "
            "  WHERE s.year = 2024 "
            "  GROUP BY c.segment, s.customer_id"
            "), ranked AS ("
            "  SELECT segment, customer_id, total_spend, order_count, "
            "         RANK() OVER (PARTITION BY segment ORDER BY total_spend DESC, customer_id) AS rk "
            "  FROM customer_totals"
            ") "
            "SELECT segment, customer_id, total_spend, order_count, rk "
            "FROM ranked WHERE rk <= 3 ORDER BY segment, rk, customer_id"
        ),
    },
    {
        "id": "subquery_case_agg",
        "title": "CTE + Subquery + CASE",
        "blurb": "Yearly regional revenue compared against the global average via a scalar subquery.",
        "sql": (
            "WITH yearly AS ("
            "  SELECT region_id, year, SUM(amount) AS revenue "
            "  FROM sales WHERE year >= 2023 GROUP BY region_id, year"
            ") "
            "SELECT r.region_name, y.year, y.revenue, "
            "       CASE WHEN y.revenue > (SELECT AVG(revenue) FROM yearly) THEN 1 ELSE 0 END AS above_avg "
            "FROM yearly y JOIN regions r ON y.region_id = r.region_id "
            "ORDER BY r.region_name, y.year"
        ),
    },
]


def normalize_cell(value: object) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        if value.is_integer():
            return str(int(value))
        return format(value, ".12g")
    return str(value)


def parse_duckblood_table(text: str) -> tuple[list[str], list[list[str]]]:
    header: list[str] | None = None
    rows: list[list[str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("│") or not line.endswith("│"):
            continue
        cells = [cell.strip() for cell in line.strip("│").split("│")]
        if header is None:
            header = cells
        else:
            rows.append(cells)
    return header or [], rows


def run_duckblood_query(
    binary: Path, db_path: Path, sql: str, runs: int
) -> tuple[float, list[list[str]], list[str], str]:
    if runs < 1:
        runs = 1
    best = math.inf
    last_stdout = ""
    last_rows: list[list[str]] = []
    last_header: list[str] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        proc = subprocess.run(
            [str(binary), "--db", str(db_path), "-c", sql],
            cwd=str(HERE.parent.parent),
            capture_output=True,
            text=True,
        )
        elapsed = time.perf_counter() - t0
        if proc.returncode != 0:
            raise RuntimeError(f"duckblood failed:\n{proc.stderr}\nSQL:\n{sql}")
        header, rows = parse_duckblood_table(proc.stdout)
        if elapsed < best:
            best = elapsed
            last_header = header
            last_rows = rows
            last_stdout = proc.stdout
    return best, last_rows, last_header, last_stdout


def ensure_duckblood_db(binary: Path, data_dir: Path, out_dir: Path, rows_hint: int) -> tuple[Path, float]:
    db_path = out_dir / "arena.dbld"
    sales_csv = data_dir / "sales.csv"
    stamp = out_dir / "arena.stamp"
    stamp_text = f"{rows_hint}:{sales_csv.stat().st_mtime_ns}"
    if db_path.exists() and stamp.exists() and stamp.read_text().strip() == stamp_text:
        return db_path, 0.0
    t0 = time.perf_counter()
    cmd = [
        str(binary),
        "--db",
        str(db_path),
        "--csv",
        f"sales={data_dir / 'sales.csv'}",
        "--csv",
        f"customers={data_dir / 'customers.csv'}",
        "--csv",
        f"products={data_dir / 'products.csv'}",
        "--csv",
        f"regions={data_dir / 'regions.csv'}",
        "-c",
        "SELECT COUNT(*) FROM sales;",
    ]
    proc = subprocess.run(cmd, cwd=str(HERE.parent.parent), capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"failed to build duckblood dataset:\n{proc.stderr}")
    elapsed = time.perf_counter() - t0
    stamp.write_text(stamp_text + "\n")
    return db_path, elapsed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duckblood", type=Path, default=HERE.parent.parent / "duckblood")
    parser.add_argument("--data", type=Path, default=HERE / "data")
    parser.add_argument("--out", type=Path, default=HERE / "out")
    parser.add_argument("--rows", type=int, default=None, help="override row-count label / expected datasets")
    parser.add_argument("--duckdb-runs", type=int, default=3, help="DuckDB timed runs; best is reported")
    parser.add_argument("--duckblood-runs", type=int, default=1, help="duckblood timed runs; best is reported")
    parser.add_argument("--open", action="store_true", help="open the generated HTML dashboard")
    parser.add_argument("--json", action="store_true", help="print results JSON to stdout")
    args = parser.parse_args()

    binary = args.duckblood.resolve()
    data_dir = args.data.resolve()
    out_dir = args.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    if not binary.exists():
        raise SystemExit(f"duckblood binary not found: {binary}\nRun setup.sh first.")
    if not (data_dir / "sales.csv").exists():
        raise SystemExit(f"data not found in {data_dir}\nRun setup.sh first.")
    rows_hint = args.rows if args.rows is not None else sum(1 for _ in (data_dir / "sales.csv").open()) - 1

    db_path, db_build_seconds = ensure_duckblood_db(binary, data_dir, out_dir, rows_hint)

    con = duckdb.connect()
    for table in ("sales", "customers", "products", "regions"):
        path = (data_dir / f"{table}.csv").as_posix().replace("'", "''")
        con.execute(f"CREATE TABLE {table} AS SELECT * FROM read_csv_auto('{path}', header=true)")

    # Warm up DuckDB's query execution without recording timings.
    for q in QUERIES:
        con.execute(q["sql"]).fetchall()

    query_results = []
    total_duckdb = 0.0
    total_duckblood = 0.0
    matched = 0

    for q in QUERIES:
        best_duckdb = math.inf
        duckdb_rows_norm: list[list[str]] = []
        duckdb_columns: list[str] = []
        for _ in range(max(1, args.duckdb_runs)):
            t0 = time.perf_counter()
            cur = con.execute(q["sql"])
            raw_rows = cur.fetchall()
            elapsed = time.perf_counter() - t0
            if elapsed < best_duckdb:
                best_duckdb = elapsed
                duckdb_columns = [d[0] for d in (cur.description or [])]
                duckdb_rows_norm = [[normalize_cell(v) for v in row] for row in raw_rows]

        db_time, db_rows, db_columns, _ = run_duckblood_query(
            binary, db_path, q["sql"], args.duckblood_runs
        )
        is_match = duckdb_rows_norm == db_rows
        if is_match:
            matched += 1
        speedup = db_time / best_duckdb if best_duckdb > 0 else 0.0
        total_duckdb += best_duckdb
        total_duckblood += db_time
        query_results.append(
            {
                "id": q["id"],
                "title": q["title"],
                "blurb": q["blurb"],
                "sql": q["sql"],
                "match": is_match,
                "speedup": speedup,
                "duckdb": {
                    "engine": "DuckDB",
                    "seconds": best_duckdb,
                    "columns": duckdb_columns,
                    "rows": duckdb_rows_norm,
                    "row_count": len(duckdb_rows_norm),
                },
                "duckblood": {
                    "engine": "duckblood",
                    "seconds": db_time,
                    "columns": db_columns,
                    "rows": db_rows,
                    "row_count": len(db_rows),
                },
            }
        )

    speedups = [r["speedup"] for r in query_results if r["speedup"] > 0]
    geomean = math.exp(sum(math.log(s) for s in speedups) / len(speedups)) if speedups else 0.0
    results = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "dataset": {
            "rows": rows_hint,
            "tables": {
                "sales": rows_hint,
                "customers": 5000,
                "products": 500,
                "regions": 5,
            },
            "format": "deterministic CSV (same bytes for both engines)",
        },
        "engines": {
            "duckdb": {"version": duckdb.__version__},
            "duckblood": {"version": "0.1.0", "binary": str(binary)},
        },
        "methodology": {
            "duckdb_runs": args.duckdb_runs,
            "duckblood_runs": args.duckblood_runs,
            "duckdb_timing": "in-process query execution, best of N after warm-up",
            "duckblood_timing": "CLI invocation against prebuilt DBLD10 database, includes CLI startup",
            "duckblood_db_build_seconds": db_build_seconds,
        },
        "summary": {
            "matched": matched,
            "total": len(query_results),
            "all_match": matched == len(query_results),
            "total_duckdb_seconds": total_duckdb,
            "total_duckblood_seconds": total_duckblood,
            "geomean_speedup": geomean,
        },
        "queries": query_results,
    }

    json_path = out_dir / "results.json"
    json_path.write_text(json.dumps(results, indent=2) + "\n")
    html_path = out_dir / "index.html"
    template = TEMPLATE.read_text()
    embedded = json.dumps(results).replace("</", "<\\/")
    html_path.write_text(template.replace("__RESULTS_JSON__", embedded))

    print("\nOLAP Arena — DuckDB vs duckblood")
    print(f"dataset: {rows_hint:,} sales rows + 5,000 customers + 500 products + 5 regions")
    print(f"duckblood dataset build: {db_build_seconds:.3f}s" if db_build_seconds else "duckblood dataset: cached")
    print()
    print(f"{'query':<24} {'DuckDB':>12} {'duckblood':>12} {'speedup':>10}  result")
    print("-" * 78)
    for r in query_results:
        status = "MATCH ✓" if r["match"] else "MISMATCH ✗"
        print(
            f"{r['id']:<24} {r['duckdb']['seconds']:>11.3f}s "
            f"{r['duckblood']['seconds']:>11.3f}s {r['speedup']:>9.1f}x  {status}"
        )
    print("-" * 78)
    print(f"{'total':<24} {total_duckdb:>11.3f}s {total_duckblood:>11.3f}s {geomean:>9.1f}x  {matched}/{len(query_results)} match")
    print()
    print(f"dashboard: {html_path}")
    print(f"results:   {json_path}")
    if args.json:
        print(json.dumps(results, indent=2))

    if args.open:
        opener = "open" if sys.platform == "darwin" else ("xdg-open" if os.name != "nt" else "start")
        try:
            subprocess.Popen([opener, str(html_path)])
        except OSError:
            pass
    return 0 if results["summary"]["all_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
