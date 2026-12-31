#!/usr/bin/env python3
"""Run the same OLAP queries through both CLIs and build the terminal demo HTML.

Captures real DuckDB CLI and duckblood CLI output, verifies result equality,
and writes out/terminal_results.json + out/terminal_demo.html.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import math
import os
import shutil
import subprocess
import time
from pathlib import Path

import run_demo

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
TEMPLATE = HERE / "terminal_template.html"


def find_duckdb_cli() -> Path:
    candidates = [
        os.environ.get("DUCKDB_CLI", ""),
        str(HERE / ".venv" / "bin" / "duckdb"),
        shutil.which("duckdb") or "",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return Path(candidate)
    raise SystemExit(
        "DuckDB CLI not found. Run record_terminal_video.sh (it downloads the CLI "
        "into the demo .venv) or set DUCKDB_CLI=/path/to/duckdb."
    )


def ensure_duckdb_db(duckdb_cli: Path, data_dir: Path, out_dir: Path, rows_hint: int) -> tuple[Path, float]:
    db_path = out_dir / "arena.duckdb"
    sales_csv = data_dir / "sales.csv"
    stamp = out_dir / "arena.duckdb.stamp"
    stamp_text = f"{rows_hint}:{sales_csv.stat().st_mtime_ns}"
    if db_path.exists() and stamp.exists() and stamp.read_text().strip() == stamp_text:
        return db_path, 0.0
    t0 = time.perf_counter()
    load = []
    for table in ("sales", "customers", "products", "regions"):
        path = (data_dir / f"{table}.csv").as_posix().replace("'", "''")
        load.append(f"CREATE OR REPLACE TABLE {table} AS SELECT * FROM read_csv_auto('{path}', header=true);")
    proc = subprocess.run(
        [str(duckdb_cli), str(db_path), "-no-agent", "-c", " ".join(load)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"failed to build DuckDB CLI database:\n{proc.stderr}")
    elapsed = time.perf_counter() - t0
    stamp.write_text(stamp_text + "\n")
    return db_path, elapsed


def run_duckdb_box(duckdb_cli: Path, db_path: Path, sql: str) -> tuple[str, list[list[str]], float]:
    t0 = time.perf_counter()
    proc = subprocess.run(
        [str(duckdb_cli), str(db_path), "-no-agent", "-box", "-c", sql],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    elapsed = time.perf_counter() - t0
    if proc.returncode != 0:
        raise RuntimeError(f"DuckDB CLI failed:\n{proc.stderr}\nSQL:\n{sql}")
    # Verification rows come from CSV mode so box-header type rows don't interfere.
    verify = subprocess.run(
        [str(duckdb_cli), str(db_path), "-no-agent", "-csv", "-c", sql],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    if verify.returncode != 0:
        raise RuntimeError(f"DuckDB CLI csv failed:\n{verify.stderr}")
    rows = list(csv.reader(io.StringIO(verify.stdout)))
    data_rows = [[c for c in row] for row in rows[1:] if row]
    return proc.stdout.rstrip("\n"), data_rows, elapsed


def run_duckblood_box(binary: Path, db_path: Path, sql: str) -> tuple[str, list[list[str]], float]:
    t0 = time.perf_counter()
    proc = subprocess.run(
        [str(binary), "--db", str(db_path), "-c", sql],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    elapsed = time.perf_counter() - t0
    if proc.returncode != 0:
        raise RuntimeError(f"duckblood failed:\n{proc.stderr}\nSQL:\n{sql}")
    _, rows = run_demo.parse_duckblood_table(proc.stdout)
    return proc.stdout.rstrip("\n"), rows, elapsed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duckblood", type=Path, default=REPO_ROOT / "duckblood")
    parser.add_argument("--data", type=Path, default=HERE / "data")
    parser.add_argument("--out", type=Path, default=HERE / "out")
    args = parser.parse_args()

    binary = args.duckblood.resolve()
    data_dir = args.data.resolve()
    out_dir = args.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    if not binary.exists():
        raise SystemExit(f"duckblood binary not found: {binary}")
    if not (data_dir / "sales.csv").exists():
        raise SystemExit(f"data not found in {data_dir}\nRun setup.sh first.")

    duckdb_cli = find_duckdb_cli()
    rows_hint = sum(1 for _ in (data_dir / "sales.csv").open()) - 1
    blood_db, blood_build = run_demo.ensure_duckblood_db(binary, data_dir, out_dir, rows_hint)
    duck_db, duck_build = ensure_duckdb_db(duckdb_cli, data_dir, out_dir, rows_hint)

    queries = []
    matched = 0
    total_duckdb = 0.0
    total_blood = 0.0
    for q in run_demo.QUERIES:
        duck_out, duck_rows, duck_seconds = run_duckdb_box(duckdb_cli, duck_db, q["sql"])
        blood_out, blood_rows, blood_seconds = run_duckblood_box(binary, blood_db, q["sql"])
        is_match = duck_rows == blood_rows
        if is_match:
            matched += 1
        speedup = blood_seconds / duck_seconds if duck_seconds > 0 else 0.0
        total_duckdb += duck_seconds
        total_blood += blood_seconds
        queries.append(
            {
                "id": q["id"],
                "title": q["title"],
                "blurb": q["blurb"],
                "sql": q["sql"],
                "match": is_match,
                "speedup": speedup,
                "duckdb": {
                    "seconds": duck_seconds,
                    "output": duck_out,
                    "rows": duck_rows,
                    "row_count": len(duck_rows),
                },
                "duckblood": {
                    "seconds": blood_seconds,
                    "output": blood_out,
                    "rows": blood_rows,
                    "row_count": len(blood_rows),
                },
            }
        )

    version = subprocess.run(
        [str(duckdb_cli), "--version"],
        capture_output=True,
        text=True,
    )
    version_text = ""
    for line in version.stdout.splitlines():
        if line.strip().startswith("v"):
            version_text = line.strip()
            break
    speedups = [q["speedup"] for q in queries if q["speedup"] > 0]
    geomean = math.exp(sum(math.log(s) for s in speedups) / len(speedups)) if speedups else 0.0
    results = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "dataset": {"rows": rows_hint, "format": "deterministic CSV (same bytes for both CLIs)"},
        "engines": {
            "duckdb": {"version": version_text or "v2.0.1", "backend": "DuckDB CLI"},
            "duckblood": {"version": "0.1.0", "backend": "duckblood CLI"},
        },
        "methodology": {
            "duckdb_timing": "DuckDB CLI process against prebuilt .duckdb file",
            "duckblood_timing": "duckblood CLI process against prebuilt DBLD10 file",
            "duckdb_db_build_seconds": duck_build,
            "duckblood_db_build_seconds": blood_build,
            "verification": "DuckDB CSV rows vs duckblood box rows, exact ordered compare",
        },
        "summary": {
            "matched": matched,
            "total": len(queries),
            "all_match": matched == len(queries),
            "total_duckdb_seconds": total_duckdb,
            "total_duckblood_seconds": total_blood,
            "geomean_speedup": geomean,
        },
        "queries": queries,
    }

    json_path = out_dir / "terminal_results.json"
    json_path.write_text(json.dumps(results, indent=2) + "\n")
    html = TEMPLATE.read_text()
    embedded = json.dumps(results).replace("</", "<\\/")
    html_path = out_dir / "terminal_demo.html"
    html_path.write_text(html.replace("__RESULTS_JSON__", embedded))

    print("Terminal Arena — DuckDB CLI vs duckblood CLI")
    print(f"dataset: {rows_hint:,} sales rows; CLI db builds: duckdb={duck_build:.3f}s duckblood={blood_build:.3f}s")
    print(f"{'query':<24} {'DuckDB CLI':>12} {'duckblood':>12} {'speedup':>10}  result")
    print("-" * 78)
    for q in queries:
        status = "MATCH ✓" if q["match"] else "MISMATCH ✗"
        print(
            f"{q['id']:<24} {q['duckdb']['seconds']:>11.3f}s "
            f"{q['duckblood']['seconds']:>11.3f}s {q['speedup']:>9.1f}x  {status}"
        )
    print("-" * 78)
    print(f"{'total':<24} {total_duckdb:>11.3f}s {total_blood:>11.3f}s {geomean:>9.1f}x  {matched}/{len(queries)} match")
    print(f"terminal page: {html_path}")
    print(f"results:       {json_path}")
    return 0 if results["summary"]["all_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
