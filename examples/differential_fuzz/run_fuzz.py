#!/usr/bin/env python3
"""Seeded differential fuzzer: DuckDB CLI vs duckblood CLI on identical data.

Builds a small NULL-heavy schema/dataset once, generates random SQL from the
supported subset, runs it through both CLIs and compares result rows (numeric
tolerance for floats, ordered compare only for ORDER BY queries). Failures are
written with their SQL to out/failures.json for minimization/reproduction.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import random
import shutil
import subprocess
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
DATA_VERSION = "diff-fuzz-data-v1"


def find_duckdb_cli() -> Path:
    candidates = [
        os.environ.get("DUCKDB_CLI", ""),
        str(HERE.parent / "olap_arena" / ".venv" / "bin" / "duckdb"),
        shutil.which("duckdb") or "",
    ]
    for c in candidates:
        if c and Path(c).exists():
            return Path(c)
    raise SystemExit("DuckDB CLI not found; set DUCKDB_CLI or run setup.sh")


def sql_lit(value: object) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    return "'" + str(value).replace("'", "''") + "'"


def build_data_sql() -> str:
    rng = random.Random(20261231)
    groups = ["alpha", "beta", "gamma", "delta", "a,b", "O'Brien"]
    labels = ["red", "blue", "green", "yellow"]
    stmts = [
        "DROP TABLE IF EXISTS t1;",
        "DROP TABLE IF EXISTS t2;",
        "DROP TABLE IF EXISTS t3;",
        "CREATE TABLE t1 (id BIGINT, grp VARCHAR, k BIGINT, x BIGINT, y DOUBLE, d DATE, s VARCHAR, flag BOOLEAN);",
        "CREATE TABLE t2 (id BIGINT, k BIGINT, label VARCHAR, w DOUBLE, z BIGINT, d2 DATE);",
        "CREATE TABLE t3 (id BIGINT, k BIGINT, v BIGINT);",
    ]
    rows1 = []
    for i in range(1, 121):
        nullish = rng.random()
        grp = None if nullish < 0.08 else rng.choice(groups)
        k = None if nullish > 0.88 else rng.randint(-5, 25)
        x = None if rng.random() < 0.12 else rng.randint(-50, 200)
        y = None if rng.random() < 0.15 else round(rng.uniform(-20, 100), 3)
        d = None if rng.random() < 0.10 else f"202{i % 5}-{(i % 12) + 1:02d}-{(i % 27) + 1:02d}"
        s = None if rng.random() < 0.12 else rng.choice(["abc", "Hello", "world", "x", "foo bar", "Z9"])
        flag = None if rng.random() < 0.15 else rng.choice([True, False])
        rows1.append((i, grp, k, x, y, d, s, flag))
    rows2 = []
    for i in range(1, 61):
        k = None if rng.random() < 0.1 else rng.randint(-5, 25)
        label = None if rng.random() < 0.1 else rng.choice(labels)
        w = None if rng.random() < 0.12 else round(rng.uniform(-10, 50), 3)
        z = None if rng.random() < 0.12 else rng.randint(-30, 90)
        d2 = None if rng.random() < 0.1 else f"202{i % 4}-{(i % 12) + 1:02d}-15"
        rows2.append((i, k, label, w, z, d2))
    rows3 = []
    for i in range(1, 41):
        rows3.append((i, rng.randint(-5, 25), None if rng.random() < 0.15 else rng.randint(-20, 60)))

    def add_inserts(table: str, rows: list[tuple[object, ...]], date_cols: set[int]) -> None:
        for row in rows:
            vals = []
            for idx, v in enumerate(row):
                if idx in date_cols and isinstance(v, str):
                    vals.append(f"DATE '{v}'")
                else:
                    vals.append(sql_lit(v))
            stmts.append(f"INSERT INTO {table} VALUES ({', '.join(vals)});")

    add_inserts("t1", rows1, {5})
    add_inserts("t2", rows2, {5})
    add_inserts("t3", rows3, set())
    return " ".join(stmts)


def ensure_dbs(duckdb_cli: Path, binary: Path, out_dir: Path, rebuild: bool) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    duck_db = out_dir / "fuzz.duckdb"
    blood_db = out_dir / "fuzz.dbld"
    stamp = out_dir / "data.stamp"
    if (
        not rebuild
        and stamp.exists()
        and stamp.read_text().strip() == DATA_VERSION
        and duck_db.exists()
        and blood_db.exists()
    ):
        return duck_db, blood_db
    for p in (duck_db, blood_db):
        if p.exists():
            p.unlink()
    sql = build_data_sql()
    proc = subprocess.run(
        [str(duckdb_cli), str(duck_db), "-no-agent", "-c", sql],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"DuckDB data build failed:\n{proc.stderr}")
    proc = subprocess.run(
        [str(binary), "--db", str(blood_db), "-c", sql],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"duckblood data build failed:\n{proc.stderr}")
    stamp.write_text(DATA_VERSION + "\n")
    return duck_db, blood_db


INT_COLS_T1 = ["id", "k", "x"]
INT_COLS_T2 = ["id", "k", "z"]
INT_COLS_T3 = ["id", "k", "v"]


class QueryGen:
    def __init__(self, rng: random.Random) -> None:
        self.rng = rng

    def pick(self, xs: list[str]) -> str:
        return self.rng.choice(xs)

    def int_expr(self, alias: str = "t1") -> str:
        if alias == "t2":
            cols = ["t2.id", "t2.k", "t2.z", str(self.rng.randint(-20, 50))]
        elif alias == "t3":
            cols = ["t3.id", "t3.k", "t3.v", str(self.rng.randint(-20, 50))]
        else:
            cols = ["t1.id", "t1.k", "t1.x", str(self.rng.randint(-20, 50))]
        e = self.pick(cols)
        if self.rng.random() < 0.25:
            e = f"({e} + {self.int_expr(alias)})" if self.rng.random() < 0.5 else f"({e} - {self.int_expr(alias)})"
        elif self.rng.random() < 0.12:
            e = f"({e} * {self.rng.randint(0, 4)})"
        elif self.rng.random() < 0.12:
            e = f"COALESCE({e}, {self.rng.randint(-5, 5)})"
        elif self.rng.random() < 0.08:
            e = f"ABS({e})"
        return e

    def double_expr(self, alias: str = "t1") -> str:
        cols = [f"{alias}.y" if alias == "t1" else "t2.w", str(round(self.rng.uniform(-5, 20), 2))]
        if alias == "t2":
            cols = ["t2.w", "t2.z", str(round(self.rng.uniform(-5, 20), 2))]
        e = self.pick(cols)
        if self.rng.random() < 0.25:
            e = f"({e} + {self.double_expr(alias)})"
        return e

    def str_expr(self, alias: str = "t1") -> str:
        cols = [f"{alias}.grp", f"{alias}.s", sql_lit(self.pick(["abc", "A", "xyz", "foo"]))]
        if alias == "t2":
            cols = ["t2.label", sql_lit(self.pick(["red", "blue", "x"]))]
        e = self.pick(cols)
        if self.rng.random() < 0.2:
            e = f"COALESCE({e}, {sql_lit('fallback')})"
        elif self.rng.random() < 0.2:
            e = f"LOWER({e})"
        elif self.rng.random() < 0.15:
            e = f"UPPER({e})"
        return e

    def pred(self, alias: str = "t1") -> str:
        kind = self.rng.randrange(7)
        if kind == 0:
            e = self.int_expr(alias)
            op = self.pick(["=", "<>", "<", "<=", ">", ">="])
            return f"({e} {op} {self.int_expr(alias)})"
        if kind == 1:
            col = self.pick([f"{alias}.grp", f"{alias}.s"]) if alias == "t1" else "t2.label"
            if self.rng.random() < 0.2:
                return f"({col} IS NULL)"
            if self.rng.random() < 0.2:
                return f"({col} IS NOT NULL)"
            return f"({col} {self.pick(['=', '<>', '<', '>'])} {self.str_expr(alias)})"
        if kind == 2:
            col = self.pick([f"{alias}.x", f"{alias}.k", f"{alias}.id"]) if alias == "t1" else "t2.z"
            a, b = sorted([self.rng.randint(-30, 100), self.rng.randint(-30, 100)])
            return f"({col} BETWEEN {a} AND {b})"
        if kind == 3:
            col = self.pick(["t1.grp", "t1.s"]) if alias == "t1" else "t2.label"
            vals = [sql_lit(self.pick(["alpha", "beta", "abc", "red", "blue", "x"])) for _ in range(self.rng.randint(1, 3))]
            neg = "NOT " if self.rng.random() < 0.25 else ""
            return f"({col} {neg}IN ({', '.join(vals)}))"
        if kind == 4:
            col = "t1.s" if alias == "t1" else "t2.label"
            return f"({col} {self.pick(['LIKE', 'NOT LIKE'])} {sql_lit(self.pick(['%a%', 'a%', '%b', 'r_d']))})"
        if kind == 5:
            return f"({self.double_expr(alias)} {self.pick(['<', '>', '<=', '>='])} {round(self.rng.uniform(-10, 40), 2)})"
        return self.pred(alias) + (" AND " if self.rng.random() < 0.5 else " OR ") + self.pred(alias)

    def select_query(self) -> tuple[str, bool]:
        rng = self.rng
        kind = rng.randrange(6)
        if kind == 0:
            cols = [f"t1.id", f"t1.grp", self.int_expr(), self.double_expr(), self.str_expr()]
            rng.shuffle(cols)
            sql = f"SELECT {', '.join(cols)} FROM t1 WHERE {self.pred()}"
            return sql, False
        if kind == 1:
            # deterministic ordered projection
            sql = (
                f"SELECT t1.id, t1.x, t1.grp, t1.s, t1.flag, t1.d FROM t1 "
                f"WHERE {self.pred()} ORDER BY t1.id, t1.x"
            )
            return sql, True
        if kind == 2:
            agg = rng.choice([
                "COUNT(*)", "COUNT(t1.x)", "SUM(t1.x)", "MIN(t1.x)", "MAX(t1.x)",
                "AVG(t1.x)", "SUM(t1.y)", "AVG(t1.y)", "MIN(t1.grp)", "MAX(t1.s)",
            ])
            sql = (
                f"SELECT t1.grp, {agg} AS v FROM t1 WHERE {self.pred()} "
                f"GROUP BY t1.grp ORDER BY t1.grp"
            )
            return sql, True
        if kind == 3:
            join = rng.choice(["JOIN", "LEFT JOIN"])
            cols = [
                "t1.id", "t2.id", "t1.grp", "t2.label",
                self.int_expr(), self.double_expr(),
            ]
            sql = (
                f"SELECT t1.id, t2.id, t1.grp, t2.label, t1.x + COALESCE(t2.z, 0) AS iz, "
                f"t1.y + COALESCE(t2.w, 0.0) AS fy "
                f"FROM t1 {join} t2 ON t1.k = t2.k WHERE {self.pred()} AND {self.pred('t2')}"
            )
            return sql, False
        if kind == 4:
            sub = rng.randrange(4)
            if sub == 0:
                sql = (
                    f"SELECT t1.id, t1.x, t1.grp FROM t1 "
                    f"WHERE t1.x > (SELECT AVG(t1.x) FROM t1) ORDER BY t1.id"
                )
            elif sub == 1:
                sql = (
                    f"SELECT t1.id, t1.k FROM t1 "
                    f"WHERE t1.k IN (SELECT t2.k FROM t2 WHERE t2.w > {self.rng.randint(-5, 30)}) "
                    f"ORDER BY t1.id"
                )
            elif sub == 2:
                neg = "NOT " if rng.random() < 0.4 else ""
                sql = (
                    f"SELECT t1.id, t1.k FROM t1 WHERE {neg}EXISTS "
                    f"(SELECT * FROM t2 WHERE t2.k = t1.k AND t2.z > {self.rng.randint(-20, 50)}) "
                    f"ORDER BY t1.id"
                )
            else:
                sql = (
                    f"WITH g AS (SELECT grp, SUM(x) AS sx FROM t1 WHERE {self.pred()} GROUP BY grp) "
                    f"SELECT g.grp, g.sx, g.sx + 1 AS sp FROM g WHERE g.sx IS NOT NULL ORDER BY g.grp"
                )
            return sql, True
        # kind == 5: distinct / case / null expression edge
        sql = rng.choice([
            f"SELECT DISTINCT t1.grp, t1.flag FROM t1 WHERE {self.pred()}",
            f"SELECT t1.id, CASE WHEN {self.pred()} THEN t1.x ELSE COALESCE(t1.k, 0) END AS c FROM t1 WHERE {self.pred()}",
            f"SELECT t1.id, COALESCE(t1.grp, 'NULL'), COALESCE(t1.x, -1) FROM t1 WHERE {self.pred()}",
            (
                "SELECT t1.grp, COUNT(*) AS c, SUM(CASE WHEN t1.flag THEN 1 ELSE 0 END) AS f "
                f"FROM t1 WHERE {self.pred()} GROUP BY t1.grp HAVING COUNT(*) > {self.rng.randint(0, 3)} ORDER BY t1.grp"
            ),
        ])
        return sql, False


def parse_duckblood_table(text: str) -> list[list[str]]:
    rows = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("│") or not line.endswith("│"):
            continue
        rows.append([c.strip() for c in line.strip("│").split("│")])
    return rows[1:] if rows else []


def parse_duckdb_csv(text: str) -> list[list[str]]:
    rows = list(csv.reader(io.StringIO(text)))
    return [row for row in rows[1:] if row]


def decimal_or_none(s: str) -> Decimal | None:
    v = s.strip()
    if not v or v.upper() == "NULL":
        return None
    try:
        return Decimal(v)
    except InvalidOperation:
        return None


def norm_cell(s: str) -> str:
    v = s.strip()
    if v.upper() == "NULL":
        return "NULL"
    if v.lower() in ("true", "t"):
        return "true"
    if v.lower() in ("false", "f"):
        return "false"
    d = decimal_or_none(v)
    if d is not None:
        if d == 0:
            return "0"
        # canonicalize numeric formatting, preserving enough precision
        return format(d.normalize(), "f")
    return v


def cell_match(a: str, b: str) -> bool:
    if norm_cell(a) == norm_cell(b):
        return True
    da = decimal_or_none(a)
    db = decimal_or_none(b)
    if da is not None and db is not None:
        scale = max(abs(da), abs(db), Decimal(1))
        return abs(da - db) / scale <= Decimal("1e-6")
    return a.strip() == b.strip()


def rows_match(duck_rows: list[list[str]], blood_rows: list[list[str]], ordered: bool) -> bool:
    if len(duck_rows) != len(blood_rows):
        return False
    if ordered:
        pairs = list(zip(duck_rows, blood_rows))
    else:
        def key(row: list[str]) -> tuple[str, ...]:
            return tuple(norm_cell(c) for c in row)
        pairs = list(zip(sorted(duck_rows, key=key), sorted(blood_rows, key=key)))
    for ra, rb in pairs:
        if len(ra) != len(rb):
            return False
        for ca, cb in zip(ra, rb):
            if not cell_match(ca, cb):
                return False
    return True


def run(binary: Path, db: Path, sql: str, timeout: float, duckdb_mode: bool) -> tuple[str, float, str]:
    cmd = (
        [str(binary), str(db), "-no-agent", "-csv", "-c", sql]
        if duckdb_mode
        else [str(binary), "--db", str(db), "-c", sql]
    )
    t0 = time.perf_counter()
    try:
        p = subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "TIMEOUT", time.perf_counter() - t0, f"timeout after {timeout:g}s"
    dt = time.perf_counter() - t0
    if p.returncode != 0:
        return "ERROR", dt, p.stderr.strip()[:500]
    return "OK", dt, p.stdout


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--duckblood", type=Path, default=REPO_ROOT / "duckblood")
    ap.add_argument("--duckdb-cli", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=HERE / "out")
    ap.add_argument("--queries", type=int, default=100)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=5.0)
    ap.add_argument("--rebuild", action="store_true")
    args = ap.parse_args()

    binary = args.duckblood.resolve()
    if not binary.exists():
        raise SystemExit(f"duckblood binary not found: {binary}")
    duckdb_cli = args.duckdb_cli.resolve() if args.duckdb_cli else find_duckdb_cli()
    out_dir = args.out.resolve()
    duck_db, blood_db = ensure_dbs(duckdb_cli, binary, out_dir, args.rebuild)

    rng = random.Random(args.seed)
    gen = QueryGen(rng)
    results = []
    failures = []
    for i in range(args.queries):
        sql, ordered = gen.select_query()
        ds, dt, dout = run(duckdb_cli, duck_db, sql, args.timeout, True)
        bs, bt, bout = run(binary, blood_db, sql, args.timeout, False)
        if ds == "OK" and bs == "OK":
            d_rows = parse_duckdb_csv(dout)
            b_rows = parse_duckblood_table(bout)
            ok = rows_match(d_rows, b_rows, ordered)
            status = "MATCH" if ok else "MISMATCH"
            detail = "" if ok else f"duckdb_rows={len(d_rows)} duckblood_rows={len(b_rows)}"
        elif ds == "ERROR" and bs == "ERROR":
            status = "BOTH_ERROR"
            detail = ""
        elif bs == "TIMEOUT":
            status = "TIMEOUT"
            detail = bout
        elif bs == "ERROR":
            status = "BLOOD_ERROR"
            detail = bout
        elif ds == "ERROR":
            status = "DUCKDB_ERROR"
            detail = dout
        else:
            status = "TIMEOUT"
            detail = dout
        rec = {
            "index": i,
            "sql": sql,
            "ordered": ordered,
            "status": status,
            "detail": detail,
            "duckdb_seconds": dt,
            "duckblood_seconds": bt,
        }
        if ds == "OK":
            rec["duckdb_rows"] = parse_duckdb_csv(dout)
        if bs == "OK":
            rec["duckblood_rows"] = parse_duckblood_table(bout)
        results.append(rec)
        if status not in ("MATCH", "BOTH_ERROR"):
            failures.append(rec)
            print(f"#{i} {status}: {sql}")
            if detail:
                print(f"    {detail}")
        elif i % 25 == 0:
            print(f"#{i} ... {status} ({bt*1000:.1f}ms)")

    summary = {
        "seed": args.seed,
        "queries": args.queries,
        "matched": sum(1 for r in results if r["status"] == "MATCH"),
        "mismatched": sum(1 for r in results if r["status"] == "MISMATCH"),
        "both_error": sum(1 for r in results if r["status"] == "BOTH_ERROR"),
        "blood_error": sum(1 for r in results if r["status"] == "BLOOD_ERROR"),
        "duckdb_error": sum(1 for r in results if r["status"] == "DUCKDB_ERROR"),
        "timeouts": sum(1 for r in results if r["status"] == "TIMEOUT"),
    }
    payload = {"summary": summary, "results": results, "failures": failures}
    (out_dir / "last_run.json").write_text(json.dumps(payload, indent=2) + "\n")
    (out_dir / "failures.json").write_text(json.dumps(failures, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    print(f"failures: {out_dir / 'failures.json'}")
    return 0 if len(failures) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
