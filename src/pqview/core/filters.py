"""The filter model and its SQL compiler.

Filters are stored as a tree of :class:`Condition` leaves under
:class:`FilterGroup` nodes, never as raw SQL strings. That keeps them
inspectable (the UI renders chips from them), serialisable (they go into saved
workspaces), and safe (values are rendered through :mod:`.sql` literal
helpers). :meth:`FilterGroup.to_sql` is the only thing that produces SQL.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .schema import ColumnKind, Schema
from .sql import literal, literal_list, quote_ident

__all__ = ["Op", "Condition", "FilterGroup", "FilterError", "Combinator", "ops_for_kind"]


class Combinator(str, Enum):
    AND = "AND"
    OR = "OR"


class Op(str, Enum):
    EQ = "eq"
    NE = "ne"
    LT = "lt"
    LE = "le"
    GT = "gt"
    GE = "ge"
    BETWEEN = "between"
    IN = "in"
    NOT_IN = "not_in"
    CONTAINS = "contains"
    NOT_CONTAINS = "not_contains"
    STARTS_WITH = "starts_with"
    ENDS_WITH = "ends_with"
    REGEX = "regex"
    IS_NULL = "is_null"
    NOT_NULL = "not_null"
    IS_EMPTY = "is_empty"
    IS_TRUE = "is_true"
    IS_FALSE = "is_false"


@dataclass(frozen=True)
class _OpMeta:
    label: str
    arity: int  # 0, 1, or 2; -1 means "a list of values"
    kinds: tuple[ColumnKind, ...]
    symbol: str


_ALL_KINDS = tuple(ColumnKind)
_COMPARABLE = (ColumnKind.NUMERIC, ColumnKind.TEMPORAL, ColumnKind.TEXT)
_TEXTUAL = (ColumnKind.TEXT, ColumnKind.NUMERIC, ColumnKind.TEMPORAL, ColumnKind.OTHER)

OP_META: dict[Op, _OpMeta] = {
    Op.EQ: _OpMeta("equals", 1, (*_COMPARABLE, ColumnKind.OTHER), "="),
    Op.NE: _OpMeta("not equals", 1, (*_COMPARABLE, ColumnKind.OTHER), "≠"),
    Op.LT: _OpMeta("less than", 1, _COMPARABLE, "<"),
    Op.LE: _OpMeta("at most", 1, _COMPARABLE, "≤"),
    Op.GT: _OpMeta("greater than", 1, _COMPARABLE, ">"),
    Op.GE: _OpMeta("at least", 1, _COMPARABLE, "≥"),
    Op.BETWEEN: _OpMeta("between", 2, _COMPARABLE, "between"),
    Op.IN: _OpMeta("is one of", -1, (*_COMPARABLE, ColumnKind.OTHER), "in"),
    Op.NOT_IN: _OpMeta("is not one of", -1, (*_COMPARABLE, ColumnKind.OTHER), "not in"),
    Op.CONTAINS: _OpMeta("contains", 1, _TEXTUAL, "contains"),
    Op.NOT_CONTAINS: _OpMeta("does not contain", 1, _TEXTUAL, "!contains"),
    Op.STARTS_WITH: _OpMeta("starts with", 1, _TEXTUAL, "starts"),
    Op.ENDS_WITH: _OpMeta("ends with", 1, _TEXTUAL, "ends"),
    Op.REGEX: _OpMeta("matches regex", 1, _TEXTUAL, "~"),
    Op.IS_NULL: _OpMeta("is null", 0, _ALL_KINDS, "is null"),
    Op.NOT_NULL: _OpMeta("is not null", 0, _ALL_KINDS, "not null"),
    Op.IS_EMPTY: _OpMeta("is empty", 0, (ColumnKind.TEXT, ColumnKind.NESTED), "is empty"),
    Op.IS_TRUE: _OpMeta("is true", 0, (ColumnKind.BOOLEAN,), "is true"),
    Op.IS_FALSE: _OpMeta("is false", 0, (ColumnKind.BOOLEAN,), "is false"),
}


def ops_for_kind(kind: ColumnKind) -> list[Op]:
    """The operators worth offering for a column of this kind, in menu order."""
    return [op for op, meta in OP_META.items() if kind in meta.kinds]


def op_arity(op: Op) -> int:
    return OP_META[op].arity


class FilterError(ValueError):
    """Raised when a condition cannot be compiled."""


@dataclass
class Condition:
    """A single ``column op value`` predicate."""

    column: str
    op: Op = Op.EQ
    values: list[Any] = field(default_factory=list)
    case_sensitive: bool = False
    negate: bool = False
    enabled: bool = True

    def _column_expr(self, schema: Schema | None, as_text: bool) -> str:
        expr = quote_ident(self.column)
        if not as_text:
            return expr
        col = schema.get(self.column) if schema else None
        if col is None or col.kind is not ColumnKind.TEXT:
            expr = f"CAST({expr} AS VARCHAR)"
        return expr

    def to_sql(self, schema: Schema | None = None) -> str:
        """Compile to a SQL boolean expression."""
        if schema is not None and schema.get(self.column) is None:
            raise FilterError(f"Unknown column {self.column!r}")

        meta = OP_META[self.op]
        if meta.arity == 1 and len(self.values) < 1:
            raise FilterError(f"{self.column} {meta.label}: missing value")
        if meta.arity == 2 and len(self.values) < 2:
            raise FilterError(f"{self.column} {meta.label}: needs two values")
        if meta.arity == -1 and not self.values:
            raise FilterError(f"{self.column} {meta.label}: needs at least one value")

        text_op = self.op in (
            Op.CONTAINS,
            Op.NOT_CONTAINS,
            Op.STARTS_WITH,
            Op.ENDS_WITH,
            Op.REGEX,
        )
        col = self._column_expr(schema, as_text=text_op)

        def fold(expr: str) -> str:
            """Apply case folding to a text expression when requested."""
            return expr if self.case_sensitive else f"lower({expr})"

        v = self.values
        if self.op is Op.EQ:
            sql = f"{col} = {literal(v[0])}"
        elif self.op is Op.NE:
            # IS DISTINCT FROM so that NULL rows count as "not equal", which is
            # what people mean when they exclude a value.
            sql = f"{col} IS DISTINCT FROM {literal(v[0])}"
        elif self.op is Op.LT:
            sql = f"{col} < {literal(v[0])}"
        elif self.op is Op.LE:
            sql = f"{col} <= {literal(v[0])}"
        elif self.op is Op.GT:
            sql = f"{col} > {literal(v[0])}"
        elif self.op is Op.GE:
            sql = f"{col} >= {literal(v[0])}"
        elif self.op is Op.BETWEEN:
            sql = f"{col} BETWEEN {literal(v[0])} AND {literal(v[1])}"
        elif self.op is Op.IN:
            sql = f"{col} IN {literal_list(v)}"
        elif self.op is Op.NOT_IN:
            sql = f"({col} NOT IN {literal_list(v)} OR {col} IS NULL)"
        elif self.op is Op.CONTAINS:
            sql = f"contains({fold(col)}, {fold(literal(str(v[0])))})"
        elif self.op is Op.NOT_CONTAINS:
            sql = f"NOT coalesce(contains({fold(col)}, {fold(literal(str(v[0])))}), false)"
        elif self.op is Op.STARTS_WITH:
            sql = f"starts_with({fold(col)}, {fold(literal(str(v[0])))})"
        elif self.op is Op.ENDS_WITH:
            sql = f"ends_with({fold(col)}, {fold(literal(str(v[0])))})"
        elif self.op is Op.REGEX:
            flags = "" if self.case_sensitive else ", 'i'"
            sql = f"regexp_matches({col}, {literal(str(v[0]))}{flags})"
        elif self.op is Op.IS_NULL:
            sql = f"{col} IS NULL"
        elif self.op is Op.NOT_NULL:
            sql = f"{col} IS NOT NULL"
        elif self.op is Op.IS_EMPTY:
            sql = f"len({col}) = 0"
        elif self.op is Op.IS_TRUE:
            sql = f"{col} IS TRUE"
        elif self.op is Op.IS_FALSE:
            sql = f"{col} IS FALSE"
        else:  # pragma: no cover - exhaustive above
            raise FilterError(f"Unsupported operator {self.op}")

        return f"NOT ({sql})" if self.negate else sql

    def describe(self) -> str:
        """A compact human label, used for filter chips."""
        meta = OP_META[self.op]
        prefix = "not " if self.negate else ""
        if meta.arity == 0:
            return f"{self.column} {prefix}{meta.symbol}"
        if meta.arity == 2 and len(self.values) >= 2:
            return f"{self.column} {prefix}{meta.symbol} {_fmt(self.values[0])} … {_fmt(self.values[1])}"
        if meta.arity == -1:
            shown = ", ".join(_fmt(x) for x in self.values[:3])
            more = f" +{len(self.values) - 3}" if len(self.values) > 3 else ""
            return f"{self.column} {prefix}{meta.symbol} [{shown}{more}]"
        value = _fmt(self.values[0]) if self.values else "?"
        return f"{self.column} {prefix}{meta.symbol} {value}"

    def to_dict(self) -> dict:
        return {
            "kind": "condition",
            "column": self.column,
            "op": self.op.value,
            "values": [_jsonable(x) for x in self.values],
            "case_sensitive": self.case_sensitive,
            "negate": self.negate,
            "enabled": self.enabled,
        }


def _fmt(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, str):
        return value if len(value) <= 24 else value[:23] + "…"
    return str(value)


def _jsonable(value: Any) -> Any:
    import datetime as dt

    if isinstance(value, (dt.date, dt.datetime, dt.time)):
        return {"__t__": type(value).__name__, "v": value.isoformat()}
    return value


def _from_jsonable(value: Any) -> Any:
    import datetime as dt

    if isinstance(value, dict) and "__t__" in value:
        t, raw = value["__t__"], value["v"]
        if t == "date":
            return dt.date.fromisoformat(raw)
        if t == "datetime":
            return dt.datetime.fromisoformat(raw)
        if t == "time":
            return dt.time.fromisoformat(raw)
    return value


@dataclass
class FilterGroup:
    """A boolean group of conditions and nested groups."""

    combinator: Combinator = Combinator.AND
    children: list[Condition | FilterGroup] = field(default_factory=list)
    enabled: bool = True

    def __len__(self) -> int:
        return len(self.children)

    def __bool__(self) -> bool:
        return bool(self.active_children())

    def active_children(self) -> list[Condition | FilterGroup]:
        return [c for c in self.children if c.enabled and (not isinstance(c, FilterGroup) or c)]

    def add(self, child: Condition | FilterGroup) -> Condition | FilterGroup:
        self.children.append(child)
        return child

    def remove(self, child: Condition | FilterGroup) -> None:
        if child in self.children:
            self.children.remove(child)

    def conditions(self) -> Iterable[Condition]:
        """Depth-first iteration over every leaf condition."""
        for child in self.children:
            if isinstance(child, FilterGroup):
                yield from child.conditions()
            else:
                yield child

    def to_sql(self, schema: Schema | None = None) -> str | None:
        """Compile to SQL, or return ``None`` when nothing is active."""
        if not self.enabled:
            return None
        parts: list[str] = []
        for child in self.active_children():
            try:
                sql = child.to_sql(schema)
            except FilterError:
                # A broken or half-typed condition should never blank the grid;
                # it is simply not applied until it is valid.
                continue
            if sql:
                parts.append(sql)
        if not parts:
            return None
        if len(parts) == 1:
            return parts[0]
        joiner = f" {self.combinator.value} "
        return "(" + joiner.join(parts) + ")"

    def describe(self) -> str:
        active = self.active_children()
        if not active:
            return "no filters"
        return f" {self.combinator.value.lower()} ".join(c.describe() for c in active)

    def to_dict(self) -> dict:
        return {
            "kind": "group",
            "combinator": self.combinator.value,
            "enabled": self.enabled,
            "children": [c.to_dict() for c in self.children],
        }

    @staticmethod
    def from_dict(data: dict) -> FilterGroup:
        group = FilterGroup(
            combinator=Combinator(data.get("combinator", "AND")),
            enabled=data.get("enabled", True),
        )
        for child in data.get("children", []):
            if child.get("kind") == "group":
                group.children.append(FilterGroup.from_dict(child))
            else:
                group.children.append(
                    Condition(
                        column=child["column"],
                        op=Op(child["op"]),
                        values=[_from_jsonable(v) for v in child.get("values", [])],
                        case_sensitive=child.get("case_sensitive", False),
                        negate=child.get("negate", False),
                        enabled=child.get("enabled", True),
                    )
                )
        return group
