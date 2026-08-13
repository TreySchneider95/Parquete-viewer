#!/usr/bin/env python3
"""Generate sample parquet files for trying pqview out.

Produces three shapes, matching the three ways the viewer gets used:

* ``sales_2024_*.parquet`` - eight monthly snapshots of the same table, for
  stacked/trend mode. Later months add a column and change some values, so
  schema drift and value drift are both visible.
* ``customers_v1.parquet`` / ``customers_v2.parquet`` - two versions of one
  table, for compare mode (rows added, removed, and edited).
* ``wide_metrics.parquet`` - 300 columns, for exercising wide-table handling.

Usage::

    python scripts/gen_sample_data.py [outdir] [--rows N]
"""

from __future__ import annotations

import argparse
import datetime as dt
import math
import random
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

REGIONS = ["North", "South", "East", "West", "Central"]
CHANNELS = ["web", "retail", "partner", "wholesale"]
PRODUCTS = [f"SKU-{i:04d}" for i in range(1, 121)]


def monthly_snapshot(month: int, rows: int, rng: random.Random) -> pa.Table:
    start = dt.datetime(2024, month, 1)
    seasonality = 1.0 + 0.35 * math.sin((month - 1) / 12 * 2 * math.pi)

    order_id, ts, region, channel, product = [], [], [], [], []
    qty, price, discount, is_return, notes, tags = [], [], [], [], [], []

    for i in range(rows):
        order_id.append(month * 1_000_000 + i)
        ts.append(start + dt.timedelta(seconds=rng.randint(0, 27 * 86_400)))
        region.append(rng.choice(REGIONS))
        channel.append(rng.choices(CHANNELS, weights=[5, 3, 1, 1])[0])
        product.append(rng.choice(PRODUCTS))
        qty.append(rng.randint(1, 12))
        price.append(round(rng.lognormvariate(3.0, 0.6) * seasonality, 2))
        discount.append(round(rng.choice([0.0, 0.0, 0.0, 0.05, 0.1, 0.25]), 2))
        is_return.append(rng.random() < 0.04)
        notes.append(None if rng.random() < 0.7 else rng.choice(
            ["gift wrap", "expedited", "customer called", "damaged in transit", "price match"]
        ))
        tags.append(rng.sample(["priority", "bulk", "fragile", "cold-chain"], k=rng.randint(0, 2)))

    columns = {
        "order_id": pa.array(order_id, pa.int64()),
        "ordered_at": pa.array(ts, pa.timestamp("us")),
        "region": pa.array(region, pa.string()),
        "channel": pa.array(channel, pa.string()),
        "product": pa.array(product, pa.string()),
        "quantity": pa.array(qty, pa.int32()),
        "unit_price": pa.array(price, pa.float64()),
        "discount": pa.array(discount, pa.float64()),
        "is_return": pa.array(is_return, pa.bool_()),
        "notes": pa.array(notes, pa.string()),
        "tags": pa.array(tags, pa.list_(pa.string())),
    }
    # Schema drift: a column that only exists from June onwards.
    if month >= 6:
        columns["fulfilment_hours"] = pa.array(
            [round(rng.gammavariate(2.0, 6.0), 1) for _ in range(rows)], pa.float64()
        )
    return pa.table(columns)


def customers(version: int, rng: random.Random) -> pa.Table:
    n = 5_000
    ids = list(range(1, n + 1))
    if version == 2:
        ids = ids[200:] + list(range(n + 1, n + 351))  # 200 removed, 350 added

    names, tiers, signup, balance, active, emails = [], [], [], [], [], []
    for cid in ids:
        row_rng = random.Random(cid)  # stable across versions
        names.append(f"Customer {cid:05d}")
        tier = row_rng.choice(["free", "pro", "enterprise"])
        # Version 2: ~8% of customers changed tier and most balances moved.
        if version == 2 and rng.random() < 0.08:
            tier = rng.choice(["free", "pro", "enterprise"])
        tiers.append(tier)
        signup.append(dt.date(2020, 1, 1) + dt.timedelta(days=row_rng.randint(0, 1500)))
        base = round(row_rng.lognormvariate(5.0, 1.1), 2)
        balance.append(base if version == 1 else round(base * rng.uniform(0.8, 1.4), 2))
        active.append(row_rng.random() < 0.8 if version == 1 else rng.random() < 0.78)
        emails.append(None if row_rng.random() < 0.05 else f"c{cid}@example.com")

    columns = {
        "customer_id": pa.array(ids, pa.int64()),
        "name": pa.array(names, pa.string()),
        "tier": pa.array(tiers, pa.string()),
        "signed_up_on": pa.array(signup, pa.date32()),
        "balance": pa.array(balance, pa.float64()),
        "is_active": pa.array(active, pa.bool_()),
        "email": pa.array(emails, pa.string()),
    }
    if version == 2:
        columns["last_seen_at"] = pa.array(
            [dt.datetime(2024, 6, 1) + dt.timedelta(minutes=rng.randint(0, 200_000)) for _ in ids],
            pa.timestamp("us"),
        )
    return pa.table(columns)


def wide_metrics(rng: random.Random, rows: int = 20_000, cols: int = 300) -> pa.Table:
    data = {"entity_id": pa.array(list(range(rows)), pa.int64())}
    for c in range(cols):
        data[f"metric_{c:03d}"] = pa.array(
            [round(rng.gauss(c, 1 + c % 7), 4) for _ in range(rows)], pa.float64()
        )
    return pa.table(data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("outdir", nargs="?", default="sample_data")
    parser.add_argument("--rows", type=int, default=60_000, help="rows per monthly snapshot")
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()

    rng = random.Random(args.seed)
    out = Path(args.outdir)
    (out / "sales").mkdir(parents=True, exist_ok=True)

    for month in range(1, 9):
        table = monthly_snapshot(month, args.rows, rng)
        path = out / "sales" / f"sales_2024_{month:02d}.parquet"
        pq.write_table(table, path, compression="zstd")
        print(f"{path}  {table.num_rows:,} rows x {table.num_columns} cols")

    for version in (1, 2):
        table = customers(version, random.Random(args.seed + version))
        path = out / f"customers_v{version}.parquet"
        pq.write_table(table, path, compression="zstd")
        print(f"{path}  {table.num_rows:,} rows x {table.num_columns} cols")

    table = wide_metrics(rng)
    path = out / "wide_metrics.parquet"
    pq.write_table(table, path, compression="zstd")
    print(f"{path}  {table.num_rows:,} rows x {table.num_columns} cols")


if __name__ == "__main__":
    main()
