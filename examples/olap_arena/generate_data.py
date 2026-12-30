#!/usr/bin/env python3
"""Generate a deterministic OLAP demo dataset as CSV files.

The same CSV bytes are loaded by both DuckDB and duckblood, so result rows
and timing comparisons are on identical input data.
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

REGIONS = ["north", "south", "east", "west", "central"]
SEGMENTS = ["enterprise", "midmarket", "smb", "consumer"]
CATEGORIES = ["hardware", "software", "services", "accessories", "cloud"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=200_000, help="number of sales rows (default: 200000)")
    parser.add_argument("--out", type=Path, default=Path(__file__).with_name("data"), help="output directory")
    args = parser.parse_args()
    if args.rows < 1:
        raise SystemExit("--rows must be positive")

    out = args.out
    out.mkdir(parents=True, exist_ok=True)

    num_customers = 5_000
    num_products = 500

    with (out / "regions.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["region_id", "region_name"])
        for i, name in enumerate(REGIONS, start=1):
            w.writerow([i, name])

    with (out / "customers.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["customer_id", "region_id", "segment", "signup_year"])
        for cid in range(1, num_customers + 1):
            region_id = ((cid * 7) % len(REGIONS)) + 1
            segment = SEGMENTS[(cid * 11) % len(SEGMENTS)]
            signup_year = 2018 + (cid % 7)
            w.writerow([cid, region_id, segment, signup_year])

    with (out / "products.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["product_id", "category", "base_price"])
        for pid in range(1, num_products + 1):
            category = CATEGORIES[(pid * 3) % len(CATEGORIES)]
            base_price = 10 + ((pid * 29) % 190)
            w.writerow([pid, category, base_price])

    with (out / "sales.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["sale_id", "customer_id", "product_id", "region_id", "year", "month", "quantity", "amount"])
        for i in range(1, args.rows + 1):
            customer_id = ((i * 37) % num_customers) + 1
            product_id = ((i * 17) % num_products) + 1
            region_id = ((customer_id * 7) % len(REGIONS)) + 1
            year = 2022 + (i % 3)
            month = (i % 12) + 1
            quantity = (i % 10) + 1
            unit_price = 10 + ((i * 13) % 90)
            discount = (i % 5) * 2
            amount = quantity * unit_price - discount
            w.writerow([i, customer_id, product_id, region_id, year, month, quantity, amount])

    print(f"generated {args.rows} sales rows in {out}")


if __name__ == "__main__":
    main()
