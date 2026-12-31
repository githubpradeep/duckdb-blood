#!/usr/bin/env python3
"""Run the official TPC-H query set against DuckDB CLI and duckblood CLI.

Data is generated with DuckDB's ``tpch`` extension (official dbgen) and exported
once as CSV. Both engines load the same CSV bytes into persistent databases and
execute the unmodified query files from the upstream DuckDB checkout.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import os
import shutil
import subprocess
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
DEFAULT_UPSTREAM = REPO_ROOT.parent / "duckdb"
TABLES = ["lineitem", "orders", "customer", "part", "partsupp", "supplier", "nation", "region"]


def find_duckdb_cli() -> Path:
    candidates = [
        os.environ.get("DUCKDB_CLI", ""),
        str(HERE.parent / "olap_arena" / ".venv" / "bin" / "duckdb"),
        shutil.which("duckdb") or "",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return Path(candidate)
    raise SystemExit(
        "DuckDB CLI not found. Set DUCKDB_CLI=/path/to/duckdb or run "
        "examples/olap_arena/setup.sh first."
    )


def find_queries(upstream: Path, override: Path | None) -> Path:
    candidates = []
    if override:
        candidates.append(override)
    candidates.extend(
        [
            upstream / "extension" / "tpch" / "dbgen" / "queries",
            REPO_ROOT / "extension" / "tpch" / "dbgen" / "queries",
        ]
    )
    for candidate in candidates:
        if all((candidate / f"q{i:02d}.sql").exists() for i in range(1, 23)):
            return candidate
    raise SystemExit(
        "Official TPC-H query files not found. Expected "
        f"{upstream}/extension/tpch/dbgen/queries/q01.sql .. q22.sql. "
        "Pass --upstream /path/to/duckdb or --queries /path/to/queries."
    )


def ensure_tpch_data(duckdb_cli: Path, data_dir: Path, scale: str) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    stamp = data_dir / "tpch.stamp"
    missing = [t for t in TABLES if not (data_dir / f"{t}.csv").exists()]
    if not missing and stamp.exists() and stamp.read_text().strip() == scale:
        return
    # Remove stale exports when the scale factor changes.
    for t in TABLES:
        for suffix in (".csv",):
            p = data_dir / f"{t}{suffix}"
            if p.exists():
                p.unlink()
    sql_parts = [
        "INSTALL tpch;",
        "LOAD tpch;",
        f"CALL dbgen(sf={scale});",
    ]
    for t in TABLES:
        out = (data_dir / f"{t}.csv").as_posix().replace("'", "''")
        sql_parts.append(
            f"COPY (SELECT * FROM {t}) TO '{out}' (HEADER, DELIMITER ',');"
        )
    proc = subprocess.run(
        [str(duckdb_cli), "-no-agent", "-c", " ".join(sql_parts)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"TPC-H data generation failed:\n{proc.stderr}")
    stamp.write_text(scale + "\n")


def ensure_duckdb_db(duckdb_cli: Path, data_dir: Path, db_path: Path, scale: str) -> None:
    stamp = data_dir / "duckdb.stamp"
    if db_path.exists() and stamp.exists() and stamp.read_text().strip() == scale:
        return
    if db_path.exists():
        db_path.unlink()
    loads = []
    for t in TABLES:
        path = (data_dir / f"{t}.csv").as_posix().replace("'", "''")
        loads.append(
            f"CREATE OR REPLACE TABLE {t} AS SELECT * FROM read_csv_auto('{path}', header=true);"
        )
    proc = subprocess.run(
        [str(duckdb_cli), str(db_path), "-no-agent", "-c", " ".join(loads)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"DuckDB TPC-H load failed:\n{proc.stderr}")
    stamp.write_text(scale + "\n")


DATE_CASTS = [
    "ALTER TABLE lineitem ALTER COLUMN l_shipdate TYPE DATE;",
    "ALTER TABLE lineitem ALTER COLUMN l_commitdate TYPE DATE;",
    "ALTER TABLE lineitem ALTER COLUMN l_receiptdate TYPE DATE;",
    "ALTER TABLE orders ALTER COLUMN o_orderdate TYPE DATE;",
]


def ensure_duckblood_db(binary: Path, data_dir: Path, db_path: Path, scale: str) -> None:
    stamp = data_dir / "duckblood.stamp"
    stamp_value = "dates-v1:" + scale
    if db_path.exists() and stamp.exists() and stamp.read_text().strip() == stamp_value:
        return
    if db_path.exists():
        db_path.unlink()
    cmd = [str(binary), "--db", str(db_path)]
    for t in TABLES:
        cmd.extend(["--csv", f"{t}={data_dir / (t + '.csv')}"])
    # Match the DATE schema that DuckDB's read_csv_auto/dbgen gives these TPC-H columns.
    cmd.extend(["-c", " ".join(DATE_CASTS) + " SELECT COUNT(*) FROM lineitem;"])
    proc = subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"duckblood TPC-H load failed:\n{proc.stderr}")
    stamp.write_text(stamp_value + "\n")


def parse_duckblood_table(text: str) -> list[list[str]]:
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
    return rows


def parse_duckdb_csv(text: str) -> list[list[str]]:
    rows = list(csv.reader(io.StringIO(text)))
    return [row for row in rows[1:] if row]


def numeric(value: str) -> Decimal | None:
    v = value.strip()
    if v == "" or v.upper() == "NULL":
        return None
    try:
        return Decimal(v)
    except InvalidOperation:
        return None


def cells_match(a: str, b: str) -> bool:
    if a.strip() == b.strip():
        return True
    da = numeric(a)
    db = numeric(b)
    if da is not None and db is not None:
        if da == db:
            return True
        scale = max(abs(da), abs(db), Decimal(1))
        return abs(da - db) / scale <= Decimal("1e-6")
    return False


def rows_match(duck_rows: list[list[str]], blood_rows: list[list[str]]) -> bool:
    if len(duck_rows) != len(blood_rows):
        return False
    for ra, rb in zip(duck_rows, blood_rows):
        if len(ra) != len(rb):
            return False
        for ca, cb in zip(ra, rb):
            if not cells_match(ca, cb):
                return False
    return True


def run_query(cmd: list[str], timeout: float) -> tuple[str, float, str]:
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        elapsed = time.perf_counter() - t0
        if proc.returncode != 0:
            return "ERROR", elapsed, proc.stderr.strip()[:300]
        return "OK", elapsed, proc.stdout
    except subprocess.TimeoutExpired:
        return "TIMEOUT", time.perf_counter() - t0, f"exceeded {timeout:g}s"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duckblood", type=Path, default=REPO_ROOT / "duckblood")
    parser.add_argument("--duckdb-cli", type=Path, default=None)
    parser.add_argument("--upstream", type=Path, default=DEFAULT_UPSTREAM)
    parser.add_argument("--queries", type=Path, default=None)
    parser.add_argument("--data", type=Path, default=HERE / "data")
    parser.add_argument("--out", type=Path, default=HERE / "out")
    parser.add_argument("--scale", default="0.01")
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--only", default="", help="comma-separated query numbers, e.g. 1,6,14")
    args = parser.parse_args()

    binary = args.duckblood.resolve()
    if not binary.exists():
        raise SystemExit(f"duckblood binary not found: {binary}")
    duckdb_cli = args.duckdb_cli.resolve() if args.duckdb_cli else find_duckdb_cli()
    query_dir = find_queries(args.upstream.resolve(), args.queries.resolve() if args.queries else None)
    data_dir = args.data.resolve()
    out_dir = args.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    ensure_tpch_data(duckdb_cli, data_dir, args.scale)
    duck_db = out_dir / "tpch.duckdb"
    blood_db = out_dir / "tpch.dbld"
    ensure_duckdb_db(duckdb_cli, data_dir, duck_db, args.scale)
    ensure_duckblood_db(binary, data_dir, blood_db, args.scale)

    selected = list(range(1, 23))
    if args.only.strip():
        selected = sorted({int(x) for x in args.only.split(",") if x.strip()})

    results = []
    for qn in selected:
        qid = f"q{qn:02d}"
        sql = (query_dir / f"{qid}.sql").read_text()
        d_status, d_time, d_out = run_query(
            [str(duckdb_cli), str(duck_db), "-no-agent", "-csv", "-c", sql],
            args.timeout,
        )
        b_status, b_time, b_out = run_query(
            [str(binary), "--db", str(blood_db), "-c", sql],
            args.timeout,
        )
        if d_status == "OK":
            duck_rows = parse_duckdb_csv(d_out)
        else:
            duck_rows = []
        if b_status == "OK":
            blood_rows = parse_duckblood_table(b_out)
        else:
            blood_rows = []
        if d_status == "OK" and b_status == "OK":
            status = "MATCH" if rows_match(duck_rows, blood_rows) else "MISMATCH"
            detail = f"{len(duck_rows)} rows"
        elif b_status == "TIMEOUT":
            status = "TIMEOUT"
            detail = b_out
        elif b_status == "ERROR":
            status = "ERROR"
            detail = b_out
        else:
            status = "DUCKDB_" + d_status
            detail = d_out
        results.append(
            {
                "query": qid,
                "status": status,
                "detail": detail,
                "duckdb_seconds": d_time,
                "duckblood_seconds": b_time,
                "duckdb_rows": len(duck_rows),
                "duckblood_rows": len(blood_rows),
            }
        )
        print(
            f"{qid}  {status:<9} duckdb={d_time*1000:8.1f}ms  "
            f"duckblood={b_time*1000:9.1f}ms  {detail}",
            flush=True,
        )

    summary = {
        "benchmark": "TPC-H",
        "source": "Upstream DuckDB extension/tpch/dbgen/queries (unmodified)",
        "generator": "DuckDB tpch extension dbgen",
        "scale_factor": args.scale,
        "timeout_seconds": args.timeout,
        "total": len(results),
        "matched": sum(1 for r in results if r["status"] == "MATCH"),
        "mismatched": sum(1 for r in results if r["status"] == "MISMATCH"),
        "timed_out": sum(1 for r in results if r["status"] == "TIMEOUT"),
        "errored": sum(1 for r in results if r["status"] == "ERROR"),
    }
    payload = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "summary": summary,
        "queries": results,
    }
    (out_dir / "results.json").write_text(json.dumps(payload, indent=2) + "\n")
    print(
        f"summary: {summary['matched']}/{summary['total']} matched, "
        f"{summary['mismatched']} mismatch, {summary['timed_out']} timeout, "
        f"{summary['errored']} error"
    )
    print(f"results: {out_dir / 'results.json'}")
    return 0 if summary["matched"] == summary["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
