#!/usr/bin/env python3
"""Triage all (or a subset of) upstream DuckDB sqllogictest files.

Each file is run through duckblood's own sqllogictest runner in a separate
process so a trap/hang cannot stop the sweep. Results are classified as:

  PASS       exit 0 and 0 failed cases
  FAIL       runner completed with failed cases (wrong result/error; see first FAIL lines)
  TIMEOUT    exceeded --timeout
  CRASH      non-zero process exit without a runner report

The JSON report keeps failing files and the first failure messages for triage.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
DEFAULT_UPSTREAM = REPO_ROOT.parent / "duckdb"
REPORT_RE = re.compile(r"sqllogictest:\s+(\d+)\s+passed,\s+(\d+)\s+failed,\s+(\d+)\s+skipped")


def run_one(binary: Path, path: Path, timeout: float) -> dict:
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            [str(binary), "--sqllogictest", str(path)],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {
            "file": str(path),
            "status": "TIMEOUT",
            "seconds": time.perf_counter() - t0,
            "passed": 0,
            "failed": 0,
            "skipped": 0,
            "failures": [],
            "stderr": "",
        }
    elapsed = time.perf_counter() - t0
    out = proc.stdout
    err = proc.stderr.strip()
    m = REPORT_RE.search(out)
    if m:
        passed, failed, skipped = int(m.group(1)), int(m.group(2)), int(m.group(3))
        fail_lines = [line[len("FAIL: "):] for line in out.splitlines() if line.startswith("FAIL: ")]
        if proc.returncode == 0 and failed == 0:
            status = "PASS"
        else:
            status = "FAIL"
        return {
            "file": str(path),
            "status": status,
            "seconds": elapsed,
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
            "failures": fail_lines[:5],
            "stderr": err[:500],
        }
    status = "CRASH" if proc.returncode != 0 else "FAIL"
    return {
        "file": str(path),
        "status": status,
        "seconds": elapsed,
        "passed": 0,
        "failed": 0,
        "skipped": 0,
        "failures": [],
        "stderr": (err or out.strip())[:500],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duckblood", type=Path, default=REPO_ROOT / "duckblood")
    parser.add_argument("--upstream", type=Path, default=DEFAULT_UPSTREAM)
    parser.add_argument("--root", type=Path, default=None,
                        help="directory to scan (default: UPSTREAM/test/sql)")
    parser.add_argument("--limit", type=int, default=0, help="test at most N files (0=all)")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--out", type=Path, default=HERE / "out")
    args = parser.parse_args()

    binary = args.duckblood.resolve()
    if not binary.exists():
        raise SystemExit(f"duckblood binary not found: {binary}")
    scan_root = args.root.resolve() if args.root else (args.upstream.resolve() / "test" / "sql")
    if not scan_root.exists():
        raise SystemExit(f"upstream test directory not found: {scan_root}")
    files = sorted(scan_root.rglob("*.test"))
    if args.limit > 0:
        files = files[: args.limit]
    if not files:
        raise SystemExit(f"no .test files found under {scan_root}")
    out_dir = args.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"triaging {len(files)} files under {scan_root} with {args.jobs} jobs, timeout {args.timeout:g}s")
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        futures = {pool.submit(run_one, binary, f, args.timeout): f for f in files}
        done = 0
        for fut in concurrent.futures.as_completed(futures):
            rec = fut.result()
            results.append(rec)
            done += 1
            if rec["status"] in ("FAIL", "CRASH"):
                print(f"[{done}/{len(files)}] {rec['status']} {rec['file']}")
            elif done % 100 == 0:
                print(f"[{done}/{len(files)}] ...")
    results.sort(key=lambda r: r["file"])
    summary = {
        "root": str(scan_root),
        "files": len(results),
        "pass": sum(1 for r in results if r["status"] == "PASS"),
        "fail": sum(1 for r in results if r["status"] == "FAIL"),
        "crash": sum(1 for r in results if r["status"] == "CRASH"),
        "timeout": sum(1 for r in results if r["status"] == "TIMEOUT"),
        "passed_cases": sum(r["passed"] for r in results),
        "failed_cases": sum(r["failed"] for r in results),
        "skipped_cases": sum(r["skipped"] for r in results),
    }
    payload = {"summary": summary, "results": results}
    (out_dir / "triage.json").write_text(json.dumps(payload, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    print(f"report: {out_dir / 'triage.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
