"""Comparing two datasets.

Three layers, cheapest first:

* :func:`schema_diff` - pure Python, columns added/removed/retyped.
* :func:`summarize` - one ``SUMMARIZE`` per side; per-column min/max/nulls/
  distinct, joined into a side-by-side table.
* :func:`row_diff_sql` - a full outer join on user-chosen keys that labels each
  row ``added`` / ``removed`` / ``changed`` / ``same`` and lists exactly which
  columns differ. Runs entirely in DuckDB, so it works on files far larger
  than memory.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .engine import Engine
from .schema import Column, Schema
from .sql import quote_ident, quote_string

__all__ = [
    "SchemaDiff",
    "schema_diff",
    "summarize",
    "StatRow",
    "stat_comparison",
    "row_diff_sql",
    "diff_summary_sql",
    "duplicate_key_count",
    "DiffStatus",
    "STATUS_COLUMN",
    "CHANGED_COLUMN",
]

STATUS_COLUMN = "△ status"
CHANGED_COLUMN = "△ changed"


class DiffStatus:
    ADDED = "added"
    REMOVED = "removed"
    CHANGED = "changed"
    SAME = "same"
    ALL = (ADDED, REMOVED, CHANGED, SAME)


def _columns(n: int) -> str:
    return f"{n} column" + ("s" if n != 1 else "")


@dataclass
class SchemaDiff:
    only_left: list[Column] = field(default_factory=list)
    only_right: list[Column] = field(default_factory=list)
    retyped: list[tuple[str, str, str]] = field(default_factory=list)
    common: list[str] = field(default_factory=list)

    @property
    def identical(self) -> bool:
        return not (self.only_left or self.only_right or self.retyped)

    def summary(self, left_name: str = "the left", right_name: str = "the right") -> str:
        if self.identical:
            return f"Schemas match — {len(self.common)} columns, same types"
        bits = []
        if self.only_left:
            bits.append(f"{_columns(len(self.only_left))} only in {left_name}")
        if self.only_right:
            bits.append(f"{_columns(len(self.only_right))} only in {right_name}")
        if self.retyped:
            plural = "s" if len(self.retyped) != 1 else ""
            bits.append(f"{len(self.retyped)} type change{plural}")
        return f"{len(self.common)} shared columns; " + ", ".join(bits)


def schema_diff(left: Schema, right: Schema) -> SchemaDiff:
    """Structural difference between two schemas."""
    left_names = {c.name: c for c in left}
    right_names = {c.name: c for c in right}
    diff = SchemaDiff()
    for name, col in left_names.items():
        if name not in right_names:
            diff.only_left.append(col)
        else:
            diff.common.append(name)
            other = right_names[name]
            if col.type != other.type:
                diff.retyped.append((name, col.type, other.type))
    for name, col in right_names.items():
        if name not in left_names:
            diff.only_right.append(col)
    return diff


def summarize(engine: Engine, base: str) -> dict[str, dict[str, Any]]:
    """Per-column statistics for a relation, keyed by column name.

    Uses DuckDB's ``SUMMARIZE``, which computes min/max/approx-distinct/mean/
    quantiles/null-percentage for every column in a single pass.
    """
    result = engine.fetch(f"SUMMARIZE SELECT * FROM {base}")
    stats: dict[str, dict[str, Any]] = {}
    for row in result.table.to_pylist():
        name = row.get("column_name")
        if name is not None:
            stats[str(name)] = row
    return stats


@dataclass
class StatRow:
    """One column's statistics on both sides of a comparison."""

    column: str
    present_left: bool
    present_right: bool
    type_left: str | None = None
    type_right: str | None = None
    left: dict[str, Any] = field(default_factory=dict)
    right: dict[str, Any] = field(default_factory=dict)

    def value(self, side: str, key: str) -> Any:
        return (self.left if side == "left" else self.right).get(key)

    def differs(self, key: str) -> bool:
        if not (self.present_left and self.present_right):
            return True
        a, b = self.left.get(key), self.right.get(key)
        if a is None and b is None:
            return False
        return str(a) != str(b)


def stat_comparison(
    engine: Engine, base_left: str, base_right: str, schema_left: Schema, schema_right: Schema
) -> list[StatRow]:
    """Side-by-side per-column statistics for two relations."""
    left_stats = summarize(engine, base_left)
    right_stats = summarize(engine, base_right)

    ordered: list[str] = []
    for col in schema_left:
        ordered.append(col.name)
    for col in schema_right:
        if col.name not in left_stats:
            ordered.append(col.name)

    rows: list[StatRow] = []
    seen: set[str] = set()
    types_left = {c.name: c.type for c in schema_left}
    types_right = {c.name: c.type for c in schema_right}
    for name in ordered:
        if name in seen:
            continue
        seen.add(name)
        rows.append(
            StatRow(
                column=name,
                present_left=name in types_left,
                present_right=name in types_right,
                type_left=types_left.get(name),
                type_right=types_right.get(name),
                left=left_stats.get(name, {}),
                right=right_stats.get(name, {}),
            )
        )
    return rows


# --------------------------------------------------------------- row-level diff


def _join_condition(keys: list[str]) -> str:
    return " AND ".join(
        f"a.{quote_ident(k)} IS NOT DISTINCT FROM b.{quote_ident(k)}" for k in keys
    )


def _changed_predicate(columns: list[str]) -> str:
    if not columns:
        return "false"
    return " OR ".join(
        f"a.{quote_ident(c)} IS DISTINCT FROM b.{quote_ident(c)}" for c in columns
    )


def _status_expr(compare_columns: list[str]) -> str:
    return (
        "CASE"
        " WHEN a.__present IS NULL THEN 'added'"
        " WHEN b.__present IS NULL THEN 'removed'"
        f" WHEN {_changed_predicate(compare_columns)} THEN 'changed'"
        " ELSE 'same' END"
    )


def _changed_list_expr(compare_columns: list[str]) -> str:
    if not compare_columns:
        return "[]"
    entries = ", ".join(
        f"CASE WHEN a.{quote_ident(c)} IS DISTINCT FROM b.{quote_ident(c)} "
        f"THEN {quote_string(c)} END"
        for c in compare_columns
    )
    return f"list_filter([{entries}], x -> x IS NOT NULL)"


def row_diff_sql(
    base_left: str,
    base_right: str,
    keys: list[str],
    compare_columns: list[str],
    *,
    statuses: list[str] | None = None,
    left_label: str = "A",
    right_label: str = "B",
) -> str:
    """SQL for a key-aligned row-level diff of two relations.

    ``added`` means present on the right only; ``removed`` means present on the
    left only. Row order is stable on the keys so paging through the result is
    deterministic.
    """
    if not keys:
        raise ValueError("Row diff needs at least one key column")

    key_sql = ", ".join(
        f"coalesce(a.{quote_ident(k)}, b.{quote_ident(k)}) AS {quote_ident(k)}" for k in keys
    )
    pairs: list[str] = []
    for c in compare_columns:
        pairs.append(f"a.{quote_ident(c)} AS {quote_ident(f'{c} · {left_label}')}")
        pairs.append(f"b.{quote_ident(c)} AS {quote_ident(f'{c} · {right_label}')}")

    select_parts = [
        key_sql,
        f"{_status_expr(compare_columns)} AS {quote_ident(STATUS_COLUMN)}",
        f"{_changed_list_expr(compare_columns)} AS {quote_ident(CHANGED_COLUMN)}",
        *pairs,
    ]

    sql = (
        f"WITH a AS (SELECT *, true AS __present FROM {base_left}),\n"
        f"     b AS (SELECT *, true AS __present FROM {base_right})\n"
        f"SELECT {', '.join(select_parts)}\n"
        f"FROM a FULL OUTER JOIN b ON {_join_condition(keys)}"
    )
    if statuses is not None and set(statuses) != set(DiffStatus.ALL):
        wanted = ", ".join(quote_string(s) for s in statuses)
        sql = f"SELECT * FROM (\n{sql}\n) AS d WHERE d.{quote_ident(STATUS_COLUMN)} IN ({wanted})"
    return sql


def diff_summary_sql(base_left: str, base_right: str, keys: list[str], compare_columns: list[str]) -> str:
    """Counts per diff status - cheap enough to run on every key change."""
    inner = (
        f"WITH a AS (SELECT *, true AS __present FROM {base_left}),\n"
        f"     b AS (SELECT *, true AS __present FROM {base_right})\n"
        f"SELECT {_status_expr(compare_columns)} AS status\n"
        f"FROM a FULL OUTER JOIN b ON {_join_condition(keys)}"
    )
    return f"SELECT status, count(*) AS n FROM ({inner}) AS s GROUP BY 1"


def duplicate_key_count(engine: Engine, base: str, keys: list[str]) -> int:
    """How many key values occur more than once (a caveat worth surfacing)."""
    if not keys:
        return 0
    cols = ", ".join(quote_ident(k) for k in keys)
    sql = (
        f"SELECT count(*) FROM (SELECT {cols} FROM {base} GROUP BY {cols} HAVING count(*) > 1) AS d"
    )
    return int(engine.scalar(sql) or 0)


def suggest_keys(schema_left: Schema, schema_right: Schema) -> list[str]:
    """A reasonable default key: the first common id-ish column, if any."""
    common = [c.name for c in schema_left if c.name in schema_right]
    lowered = {name.lower(): name for name in common}
    for candidate in ("id", "key", "pk", "uuid", "guid"):
        if candidate in lowered:
            return [lowered[candidate]]
    for name in common:
        low = name.lower()
        if low.endswith("_id") or low.endswith("id") or low.endswith("_key"):
            return [name]
    return common[:1]
