#!/usr/bin/env python3
"""Run upstream DuckDB `.benchmark` files on DuckDB CLI and duckblood CLI.

This consumes the official benchmark definitions in ``../duckdb/benchmark``
(the same files used by DuckDB's benchmark_runner): each file's ``init``/``load``
SQL is executed once against fresh persistent databases, then its ``run`` query
is timed and verified on both engines.

Not all official benchmarks are practical on a laptop (some load hundreds of
millions of rows or need multi-GB external datasets). Use --groups / --limit /
--max-load-cells to select a workload slice; skipped benchmarks are reported.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
DEFAULT_UPSTREAM = REPO_ROOT.parent / "duckdb"
SECTION_WORDS = {
    "load", "run", "init", "cleanup", "result",
    "name", "group", "subgroup", "argument", "require",
    "cache", "storage", "template", "include",
}


def find_duckdb_cli() -> Path:
    for c in [os.environ.get("DUCKDB_CLI", ""), str(HERE.parent / "olap_arena" / ".venv" / "bin" / "duckdb"), shutil.which("duckdb") or ""]:
        if c and Path(c).exists():
            return Path(c)
    raise SystemExit("DuckDB CLI not found; set DUCKDB_CLI or run examples/olap_arena/setup.sh")


def parse_benchmark(path: Path, repo_root: Path) -> dict:
    text = path.read_text(errors="ignore")
    args: dict[str, str] = {}
    sections: dict[str, list[str]] = {}
    meta: dict[str, str] = {}
    sec = ""
    unsupported = ""

    def load_sql_file(rest: str, target: str) -> None:
        nonlocal unsupported
        p = Path(rest)
        if not p.is_absolute():
            p = repo_root / p
        if p.exists() and p.is_file():
            sections.setdefault(target, []).extend(p.read_text(errors="ignore").splitlines())
        else:
            unsupported = unsupported or f"missing-file:{rest}"

    for raw in text.splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        # Section headers are bare keywords on their own line; result has a type suffix.
        if s.lower() == "result" or s.lower().startswith("result "):
            sec = "result"
            sections.setdefault("result", [])
            continue
        if s.lower() in ("load", "run", "init", "cleanup"):
            word = s.lower()
            sec = word
            sections.setdefault(word, [])
            continue
        if sec in ("load", "run", "init", "cleanup"):
            sections[sec].append(raw)
            continue
        if sec == "result":
            continue
        # Top-level metadata / path directives.
        parts = s.split(None, 1)
        word = parts[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ""
        if word in ("load", "run") and rest:
            load_sql_file(rest, word)
        elif word == "argument" and rest:
            ap = rest.split()
            if len(ap) >= 2:
                args[ap[0]] = ap[1]
        elif word in ("template", "include"):
            unsupported = unsupported or word
        elif word == "require":
            unsupported = unsupported or "require"
        elif word in ("name", "group", "subgroup", "cache", "storage"):
            meta[word] = rest
        else:
            # Unknown top-level line: keep it out of SQL sections.
            continue
    # substitute benchmark arguments; ${BENCHMARK_DIR} is replaced per-run with an output temp dir.
    for k, v in args.items():
        token = "${" + k + "}"
        for sname in ("init", "load", "run", "cleanup"):
            if sname in sections:
                sections[sname] = [line.replace(token, v) for line in sections[sname]]
    for sname in ("init", "load", "run", "cleanup"):
        sections[sname] = [line for line in sections.get(sname, []) if line.strip()]
    return {
        "path": path,
        "name": meta.get("name", path.stem),
        "group": meta.get("group", ""),
        "subgroup": meta.get("subgroup", ""),
        "args": args,
        "sections": sections,
        "unsupported": unsupported,
    }


def max_range_load(sections: dict) -> int:
    sql = " ".join(" ".join(sections.get(k, [])) for k in ("init", "load"))
    vals = []
    for m in re.finditer(r"\brange\s*\(\s*([0-9_]+)\s*(?:,\s*([0-9_]+))?", sql, re.I):
        for g in m.groups():
            if g:
                vals.append(int(g.replace("_", "")))
    # repeat(0, N) inside a cross join can multiply rows
    for m in re.finditer(r"\brepeat\s*\(\s*[^,]+,\s*([0-9_]+)\s*\)", sql, re.I):
        vals.append(int(m.group(1).replace("_", "")))
    return max(vals) if vals else 0


def parse_box(text: str) -> list[list[str]]:
    rows = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("│") or not line.endswith("│"):
            continue
        rows.append([c.strip() for c in line.strip("│").split("│")])
    return rows[1:] if rows else []


def parse_csv(text: str) -> list[list[str]]:
    rows = list(csv.reader(io.StringIO(text)))
    return [row for row in rows[1:] if row]


def norm(s: str) -> str:
    v = s.strip()
    if v.upper() == "NULL":
        return "NULL"
    if v.lower() in ("true", "t"):
        return "true"
    if v.lower() in ("false", "f"):
        return "false"
    try:
        d = Decimal(v)
        if d == 0:
            return "0"
        return format(d.normalize(), "f")
    except InvalidOperation:
        return v


def cell_match(a: str, b: str) -> bool:
    if norm(a) == norm(b):
        return True
    try:
        da, db = Decimal(a), Decimal(b)
        scale = max(abs(da), abs(db), Decimal(1))
        return abs(da - db) / scale <= Decimal("1e-6")
    except InvalidOperation:
        return a.strip() == b.strip()


def rows_match(da: list[list[str]], db: list[list[str]], ordered: bool) -> bool:
    if len(da) != len(db):
        return False
    if ordered:
        pairs = list(zip(da, db))
    else:
        pairs = list(zip(sorted(da, key=lambda r: tuple(norm(c) for c in r)), sorted(db, key=lambda r: tuple(norm(c) for c in r))))
    for ra, rb in pairs:
        if len(ra) != len(rb):
            return False
        for ca, cb in zip(ra, rb):
            if not cell_match(ca, cb):
                return False
    return True


def run_cmd(cmd: list[str], timeout: float) -> tuple[str, float, str]:
    t0 = time.perf_counter()
    try:
        p = subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "TIMEOUT", time.perf_counter() - t0, f"timeout {timeout:g}s"
    dt = time.perf_counter() - t0
    if p.returncode != 0:
        return "ERROR", dt, (p.stderr or p.stdout).strip()[:400]
    return "OK", dt, p.stdout


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--duckblood", type=Path, default=REPO_ROOT / "duckblood")
    ap.add_argument("--duckdb-cli", type=Path, default=None)
    ap.add_argument("--upstream", type=Path, default=DEFAULT_UPSTREAM)
    ap.add_argument("--root", type=Path, default=None)
    ap.add_argument("--groups", default="", help="comma-separated micro subgroup names")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--max-load-cells", type=int, default=200000, help="skip benchmarks whose largest range/repeat exceeds this (0=no limit)")
    ap.add_argument("--timeout", type=float, default=8.0, help="per-query/load timeout seconds")
    ap.add_argument("--out", type=Path, default=HERE / "out")
    args = ap.parse_args()

    binary = args.duckblood.resolve()
    if not binary.exists():
        raise SystemExit(f"duckblood binary not found: {binary}")
    duckdb_cli = args.duckdb_cli.resolve() if args.duckdb_cli else find_duckdb_cli()
    root = args.root.resolve() if args.root else (args.upstream.resolve() / "benchmark" / "micro")
    if not root.exists():
        raise SystemExit(f"benchmark root not found: {root}")
    files = sorted(root.rglob("*.benchmark"))
    groups = {g.strip() for g in args.groups.split(",") if g.strip()}
    out_dir = args.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    work_root = out_dir / "work"
    work_root.mkdir(parents=True, exist_ok=True)

    results = []
    skipped = []
    for f in files:
        if len([r for r in results if r["status"] != "SKIPPED"]) >= args.limit > 0:
            break
        bench = parse_benchmark(f, args.upstream.resolve())
        rel = str(f.relative_to(root))
        sub = bench["subgroup"] or rel.split("/")[0]
        if groups and sub not in groups and rel.split("/")[0] not in groups:
            continue
        if bench["unsupported"]:
            skipped.append({"file": rel, "reason": bench["unsupported"]})
            continue
        if args.max_load_cells and max_range_load(bench["sections"]) > args.max_load_cells:
            skipped.append({"file": rel, "reason": "load-too-large"})
            continue
        if not bench["sections"].get("run"):
            skipped.append({"file": rel, "reason": "no-run"})
            continue
        run_sql = "\n".join(bench["sections"].get("run", [])).strip()
        load_sql = "\n".join(
            bench["sections"].get("init", []) + bench["sections"].get("load", [])
        ).strip()
        tag = hashlib.sha1(str(f).encode()).hexdigest()[:12]
        wdir = work_root / tag
        if wdir.exists():
            shutil.rmtree(wdir)
        wdir.mkdir(parents=True)
        bench_tmp = wdir / "benchmark_tmp"
        bench_tmp.mkdir()
        load_sql = load_sql.replace("${BENCHMARK_DIR}", str(bench_tmp))
        run_sql = run_sql.replace("${BENCHMARK_DIR}", str(bench_tmp))
        duck_db = wdir / "b.duckdb"
        blood_db = wdir / "b.dbld"
        if load_sql:
            ds, dt, dout = run_cmd([str(duckdb_cli), str(duck_db), "-no-agent", "-c", load_sql], args.timeout)
            bs, bt, bout = run_cmd([str(binary), "--db", str(blood_db), "-c", load_sql], args.timeout)
            if ds != "OK" or bs != "OK":
                status = "LOAD_TIMEOUT" if "TIMEOUT" in (ds, bs) else ("DUCKDB_LOAD_ERROR" if ds != "OK" else "BLOOD_LOAD_ERROR")
                results.append({"file": rel, "name": bench["name"], "group": sub, "status": status, "detail": (bout if bs != "OK" else dout)[:240]})
                shutil.rmtree(wdir, ignore_errors=True)
                print(f"{rel}  {status}")
                continue
        dcmd = [str(duckdb_cli), str(duck_db), "-no-agent", "-csv", "-c", run_sql]
        bcmd = [str(binary), "--db", str(blood_db), "-c", run_sql]
        ds, dt, dout = run_cmd(dcmd, args.timeout)
        bs, bt, bout = run_cmd(bcmd, args.timeout)
        if ds == "OK" and bs == "OK":
            dr = parse_csv(dout)
            br = parse_box(bout)
            if run_sql.lstrip().lower().startswith("explain"):
                status = "EXPLAIN_OK"
                detail = "plan output (not row-compared)"
            else:
                status = "MATCH" if rows_match(dr, br, bool(re.search(r"\border\s+by\b", run_sql, re.I))) else "MISMATCH"
                detail = f"{len(dr)} rows"
        elif ds == "OK" and bs == "TIMEOUT":
            status = "TIMEOUT"
            detail = bout
        elif ds == "OK" and bs == "ERROR":
            status = "BLOOD_ERROR"
            detail = bout
        elif ds != "OK":
            status = "DUCKDB_" + ds
            detail = dout
        else:
            status = "DUCKDB_" + ds
            detail = dout
        rec = {"file": rel, "name": bench["name"], "group": sub, "status": status, "detail": detail,
               "duckdb_ms": dt * 1000, "duckblood_ms": bt * 1000}
        results.append(rec)
        print(f"{rel}  {status:<12} duckdb={dt*1000:8.1f}ms duckblood={bt*1000:9.1f}ms {detail}")
        shutil.rmtree(wdir, ignore_errors=True)

    summary = {
        "root": str(root),
        "total_run": len(results),
        "skipped": len(skipped),
        "matched": sum(1 for r in results if r["status"] == "MATCH"),
        "explain_ok": sum(1 for r in results if r["status"] == "EXPLAIN_OK"),
        "mismatched": sum(1 for r in results if r["status"] == "MISMATCH"),
        "blood_error": sum(1 for r in results if r["status"] == "BLOOD_ERROR"),
        "timeouts": sum(1 for r in results if "TIMEOUT" in r["status"]),
        "duckdb_errors": sum(1 for r in results if r["status"].startswith("DUCKDB_")),
    }
    payload = {"summary": summary, "skipped": skipped, "results": results}
    (out_dir / "results.json").write_text(json.dumps(payload, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    print(f"results: {out_dir / 'results.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
