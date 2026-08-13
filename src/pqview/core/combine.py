"""Combining several sources into one relation.

This is what makes "load 8 snapshots and look at them over time" work: the
snapshots are stacked with ``UNION ALL BY NAME``, which tolerates schema drift
between them (a column added in snapshot 5 simply reads NULL in 1-4), and a
label column records which source each row came from.
"""

from __future__ import annotations

from collections.abc import Sequence

from .sources import Source
from .sql import quote_ident, quote_string

__all__ = ["SOURCE_COLUMN", "ORDER_COLUMN", "stack_sql", "AGGREGATIONS", "trend_sql"]

SOURCE_COLUMN = "__source"
ORDER_COLUMN = "__source_index"


def stack_sql(
    sources: Sequence[Source],
    *,
    label_column: str = SOURCE_COLUMN,
    order_column: str | None = ORDER_COLUMN,
    labels: Sequence[str] | None = None,
) -> str:
    """Stack sources vertically, tagging every row with its origin.

    ``UNION ALL BY NAME`` aligns columns by name rather than position, so
    sources whose columns were added, removed, or reordered still stack.
    """
    if not sources:
        raise ValueError("Nothing to stack")
    names = list(labels) if labels is not None else [s.name for s in sources]
    if len(names) != len(sources):
        raise ValueError("labels must match sources")

    parts = []
    for index, (source, label) in enumerate(zip(sources, names, strict=True)):
        prefix = [f"{quote_string(label)} AS {quote_ident(label_column)}"]
        if order_column:
            prefix.append(f"{index} AS {quote_ident(order_column)}")
        parts.append(f"SELECT {', '.join(prefix)}, * FROM {quote_ident(source.name)}")
    return "\nUNION ALL BY NAME\n".join(parts)


#: Aggregations offered by the trend panel, as (key, label, SQL template).
AGGREGATIONS: list[tuple[str, str, str]] = [
    ("count", "row count", "count(*)"),
    ("count_non_null", "non-null count", "count({col})"),
    ("null_pct", "null %", "100.0 * (count(*) - count({col})) / nullif(count(*), 0)"),
    ("distinct", "distinct values", "approx_count_distinct({col})"),
    ("sum", "sum", "sum(CAST({col} AS DOUBLE))"),
    ("avg", "average", "avg(CAST({col} AS DOUBLE))"),
    ("min", "minimum", "min(CAST({col} AS DOUBLE))"),
    ("max", "maximum", "max(CAST({col} AS DOUBLE))"),
    ("median", "median", "quantile_cont(CAST({col} AS DOUBLE), 0.5)"),
]

AGGREGATION_LABELS = {key: label for key, label, _ in AGGREGATIONS}
_AGG_TEMPLATES = {key: template for key, _, template in AGGREGATIONS}

#: Aggregations that need a column to operate on.
COLUMN_REQUIRED = {key for key in _AGG_TEMPLATES if key != "count"}
#: Aggregations that only make sense for numeric columns.
NUMERIC_ONLY = {"sum", "avg", "min", "max", "median"}


def aggregation_expr(key: str, column: str | None) -> str:
    """Render an aggregation into SQL."""
    template = _AGG_TEMPLATES.get(key)
    if template is None:
        raise ValueError(f"Unknown aggregation {key!r}")
    if "{col}" in template:
        if not column:
            raise ValueError(f"Aggregation {key!r} needs a column")
        return template.format(col=quote_ident(column))
    return template


def trend_sql(
    base: str,
    *,
    agg: str,
    column: str | None,
    group_column: str = SOURCE_COLUMN,
    order_column: str | None = ORDER_COLUMN,
    where: str | None = None,
    split_by: str | None = None,
) -> str:
    """One aggregate value per source (optionally split by a second column).

    This is the query behind the trend chart in stacked mode.
    """
    expr = aggregation_expr(agg, column)
    group_ident = quote_ident(group_column)
    selects = [f"{group_ident} AS label"]
    groups = [group_ident]
    order_bits = []
    if order_column:
        selects.append(f"min({quote_ident(order_column)}) AS ordinal")
        order_bits.append("ordinal")
    else:
        order_bits.append("label")
    if split_by:
        selects.append(f"{quote_ident(split_by)} AS series")
        groups.append(quote_ident(split_by))
    selects.append(f"{expr} AS value")

    sql = f"SELECT {', '.join(selects)}\nFROM {base}"
    if where:
        sql += f"\nWHERE {where}"
    sql += f"\nGROUP BY {', '.join(groups)}"
    sql += f"\nORDER BY {', '.join(order_bits)}"
    if split_by:
        sql += ", series"
    return sql
