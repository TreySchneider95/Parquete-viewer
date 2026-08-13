"""Column profiling: the numbers behind the inspector panel.

Profiles are computed against the *currently filtered* relation, so the
distribution you see always describes the rows you are actually looking at.
Every profile is a handful of aggregate queries, which DuckDB answers from
parquet statistics and column scans rather than by materialising rows.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any

from .engine import Engine, EngineError
from .schema import Column, ColumnKind
from .sql import quote_ident

__all__ = ["Bucket", "ColumnProfile", "profile_column", "MAX_BUCKETS", "TOP_K"]

MAX_BUCKETS = 24
TOP_K = 15
#: Numeric columns with at most this many distinct values are shown as a value
#: list rather than a histogram - an int-coded category is not a distribution.
CATEGORICAL_CUTOFF = 12

_EPOCH = dt.datetime(1970, 1, 1)


@dataclass
class Bucket:
    lo: Any
    hi: Any
    count: int
    label: str = ""


@dataclass
class ColumnProfile:
    column: str
    kind: ColumnKind
    total: int = 0
    nulls: int = 0
    distinct: int | None = None
    distinct_is_approx: bool = False

    minimum: Any = None
    maximum: Any = None
    mean: float | None = None
    stddev: float | None = None
    total_sum: float | None = None
    q25: Any = None
    q50: Any = None
    q75: Any = None

    min_len: int | None = None
    max_len: int | None = None
    avg_len: float | None = None

    buckets: list[Bucket] = field(default_factory=list)
    top_values: list[tuple[Any, int]] = field(default_factory=list)

    elapsed_ms: float = 0.0
    error: str | None = None

    @property
    def non_null(self) -> int:
        return max(self.total - self.nulls, 0)

    @property
    def null_fraction(self) -> float:
        return (self.nulls / self.total) if self.total else 0.0

    @property
    def has_distribution(self) -> bool:
        return bool(self.buckets or self.top_values)


def _agg_base(base: str, where_extra: str | None = None) -> str:
    return base if not where_extra else f"{base} WHERE {where_extra}"


def profile_column(
    engine: Engine,
    base: str,
    column: Column,
    *,
    max_buckets: int = MAX_BUCKETS,
    top_k: int = TOP_K,
) -> ColumnProfile:
    """Compute a profile for ``column`` over the relation ``base``.

    ``base`` is a FROM expression (a view name or a parenthesised SELECT).
    """
    import time

    started = time.perf_counter()
    profile = ColumnProfile(column=column.name, kind=column.kind)
    col = quote_ident(column.name)

    try:
        _basic_stats(engine, base, column, col, profile)
        if column.kind is ColumnKind.NUMERIC:
            _numeric_stats(engine, base, col, profile)
            if _is_categorical(profile):
                _top_values(engine, base, col, profile, top_k)
            else:
                _numeric_histogram(engine, base, col, profile, max_buckets)
        elif column.kind is ColumnKind.TEMPORAL:
            _temporal_stats(engine, base, col, profile, max_buckets)
        elif column.kind in (ColumnKind.TEXT, ColumnKind.OTHER):
            _text_stats(engine, base, col, profile)
            _top_values(engine, base, col, profile, top_k)
        elif column.kind is ColumnKind.BOOLEAN:
            _top_values(engine, base, col, profile, 3)
        elif column.kind is ColumnKind.NESTED:
            _length_stats(engine, base, col, profile)
    except EngineError as exc:
        profile.error = str(exc)

    profile.elapsed_ms = (time.perf_counter() - started) * 1000.0
    return profile


def _is_categorical(profile: ColumnProfile) -> bool:
    return profile.distinct is not None and 0 < profile.distinct <= CATEGORICAL_CUTOFF


def _basic_stats(engine: Engine, base: str, column: Column, col: str, p: ColumnProfile) -> None:
    countable = column.kind not in (ColumnKind.NESTED, ColumnKind.BINARY)
    distinct_expr = f"approx_count_distinct({col})" if countable else "NULL"
    row = engine.fetch(
        f"SELECT count(*), count({col}), {distinct_expr} FROM {base}"
    ).table.to_pylist()
    if not row:
        return
    total, non_null, distinct = row[0].values()
    p.total = int(total or 0)
    p.nulls = p.total - int(non_null or 0)
    if distinct is not None:
        p.distinct = int(distinct)
        # approx_count_distinct is exact for tiny cardinalities, and its error
        # only matters once the number is too large to read precisely anyway.
        p.distinct_is_approx = p.distinct > 1000


def _numeric_stats(engine: Engine, base: str, col: str, p: ColumnProfile) -> None:
    rows = engine.fetch(
        f"""
        SELECT min({col}), max({col}),
               avg(CAST({col} AS DOUBLE)), stddev_samp(CAST({col} AS DOUBLE)),
               sum(CAST({col} AS DOUBLE)),
               quantile_cont(CAST({col} AS DOUBLE), 0.25),
               quantile_cont(CAST({col} AS DOUBLE), 0.50),
               quantile_cont(CAST({col} AS DOUBLE), 0.75)
        FROM {base}
        """
    ).table.to_pylist()
    if not rows:
        return
    values = list(rows[0].values())
    p.minimum, p.maximum, p.mean, p.stddev, p.total_sum = values[:5]
    p.q25, p.q50, p.q75 = values[5:8]


def _numeric_histogram(engine: Engine, base: str, col: str, p: ColumnProfile, nbuckets: int) -> None:
    if p.minimum is None or p.maximum is None or p.non_null == 0:
        return
    lo, hi = float(p.minimum), float(p.maximum)
    if not (lo == lo and hi == hi):  # NaN bounds
        return
    if lo == hi:
        p.buckets = [Bucket(lo, hi, p.non_null, _num_label(lo, hi))]
        return

    n = max(1, min(nbuckets, p.distinct or nbuckets))
    width = (hi - lo) / n
    if width <= 0:
        return

    rows = engine.fetch(
        f"""
        WITH s AS (SELECT CAST({col} AS DOUBLE) AS v FROM {base} WHERE {col} IS NOT NULL)
        SELECT CAST(least(floor((v - {lo!r}) / {width!r}), {n - 1}) AS BIGINT) AS b,
               count(*) AS n
        FROM s WHERE v = v
        GROUP BY 1 ORDER BY 1
        """
    ).table.to_pylist()
    counts = {int(r["b"]): int(r["n"]) for r in rows}
    p.buckets = [
        Bucket(
            lo=lo + i * width,
            hi=lo + (i + 1) * width,
            count=counts.get(i, 0),
            label=_num_label(lo + i * width, lo + (i + 1) * width),
        )
        for i in range(n)
    ]


def _temporal_stats(engine: Engine, base: str, col: str, p: ColumnProfile, nbuckets: int) -> None:
    rows = engine.fetch(f"SELECT min({col}), max({col}) FROM {base}").table.to_pylist()
    if rows:
        p.minimum, p.maximum = list(rows[0].values())[:2]
    if p.minimum is None or p.maximum is None:
        return

    try:
        bounds = engine.fetch(
            f"""
            SELECT min(epoch_us(CAST({col} AS TIMESTAMP))),
                   max(epoch_us(CAST({col} AS TIMESTAMP)))
            FROM {base}
            """
        ).table.to_pylist()
    except EngineError:
        return  # TIME / INTERVAL columns have no timestamp projection
    if not bounds:
        return
    lo_us, hi_us = list(bounds[0].values())[:2]
    if lo_us is None or hi_us is None:
        return
    if lo_us == hi_us:
        stamp = _EPOCH + dt.timedelta(microseconds=int(lo_us))
        p.buckets = [Bucket(stamp, stamp, p.non_null, _time_label(stamp, stamp))]
        return

    n = max(1, min(nbuckets, p.distinct or nbuckets))
    width = (hi_us - lo_us) / n
    rows = engine.fetch(
        f"""
        WITH s AS (
            SELECT epoch_us(CAST({col} AS TIMESTAMP)) AS v
            FROM {base} WHERE {col} IS NOT NULL
        )
        SELECT CAST(least(floor((v - {lo_us}) / {width!r}), {n - 1}) AS BIGINT) AS b,
               count(*) AS n
        FROM s GROUP BY 1 ORDER BY 1
        """
    ).table.to_pylist()
    counts = {int(r["b"]): int(r["n"]) for r in rows}
    p.buckets = []
    for i in range(n):
        start = _EPOCH + dt.timedelta(microseconds=lo_us + i * width)
        end = _EPOCH + dt.timedelta(microseconds=lo_us + (i + 1) * width)
        p.buckets.append(Bucket(start, end, counts.get(i, 0), _time_label(start, end)))


def _text_stats(engine: Engine, base: str, col: str, p: ColumnProfile) -> None:
    try:
        rows = engine.fetch(
            f"""
            SELECT min(length(CAST({col} AS VARCHAR))),
                   max(length(CAST({col} AS VARCHAR))),
                   avg(length(CAST({col} AS VARCHAR)))
            FROM {base}
            """
        ).table.to_pylist()
    except EngineError:
        return
    if rows:
        p.min_len, p.max_len, p.avg_len = list(rows[0].values())[:3]


def _length_stats(engine: Engine, base: str, col: str, p: ColumnProfile) -> None:
    try:
        rows = engine.fetch(
            f"SELECT min(len({col})), max(len({col})), avg(len({col})) FROM {base}"
        ).table.to_pylist()
    except EngineError:
        return
    if rows:
        p.min_len, p.max_len, p.avg_len = list(rows[0].values())[:3]


def _top_values(engine: Engine, base: str, col: str, p: ColumnProfile, k: int) -> None:
    rows = engine.fetch(
        f"""
        SELECT {col} AS value, count(*) AS n
        FROM {base}
        GROUP BY 1
        ORDER BY n DESC, 1
        LIMIT {int(k)}
        """
    ).table.to_pylist()
    p.top_values = [(r["value"], int(r["n"])) for r in rows]


def _num_label(lo: float, hi: float) -> str:
    from .formatting import format_value

    if lo == hi:
        return format_value(lo)
    return f"{format_value(lo)} – {format_value(hi)}"


def _time_label(lo: dt.datetime, hi: dt.datetime) -> str:
    span = (hi - lo).total_seconds()
    if span < 1:
        fmt = "%Y-%m-%d %H:%M:%S"
    elif span < 3600:
        fmt = "%Y-%m-%d %H:%M"
    elif span < 86400 * 2:
        fmt = "%Y-%m-%d %H:%M"
    else:
        fmt = "%Y-%m-%d"
    if lo == hi:
        return lo.strftime(fmt)
    return f"{lo.strftime(fmt)} – {hi.strftime(fmt)}"
