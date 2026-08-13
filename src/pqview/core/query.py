"""Query specifications.

A :class:`QuerySpec` is the declarative description of what a tab is showing:
which base relation, which columns, which filters, which sort. The UI mutates
the spec; the spec compiles itself to SQL; the engine runs it. Nothing in the
UI writes SQL by hand.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .filters import FilterGroup
from .schema import ColumnKind, Schema
from .sql import quote_ident, quote_string

__all__ = ["SortKey", "DerivedColumn", "QuerySpec", "from_source", "from_sql"]

#: Columns whose values cannot be sensibly matched by the global search box.
_UNSEARCHABLE = (ColumnKind.BINARY,)


def from_source(name: str) -> str:
    """A FROM expression for a registered source view."""
    return quote_ident(name)


def from_sql(sql: str, alias: str = "t") -> str:
    """A FROM expression wrapping an arbitrary SELECT."""
    return f"({sql}) AS {quote_ident(alias)}"


@dataclass
class SortKey:
    column: str
    descending: bool = False
    nulls_last: bool = True

    def to_sql(self) -> str:
        direction = "DESC" if self.descending else "ASC"
        nulls = "NULLS LAST" if self.nulls_last else "NULLS FIRST"
        return f"{quote_ident(self.column)} {direction} {nulls}"

    def to_dict(self) -> dict:
        return {"column": self.column, "descending": self.descending, "nulls_last": self.nulls_last}

    @staticmethod
    def from_dict(d: dict) -> SortKey:
        return SortKey(d["column"], d.get("descending", False), d.get("nulls_last", True))


@dataclass
class DerivedColumn:
    """A user-defined computed column, e.g. ``qty * price`` as ``revenue``."""

    name: str
    expr: str

    def to_sql(self) -> str:
        return f"({self.expr}) AS {quote_ident(self.name)}"

    def to_dict(self) -> dict:
        return {"name": self.name, "expr": self.expr}

    @staticmethod
    def from_dict(d: dict) -> DerivedColumn:
        return DerivedColumn(d["name"], d["expr"])


@dataclass
class QuerySpec:
    """Everything needed to produce the rows a view displays."""

    base: str
    """A SQL FROM expression - build it with :func:`from_source`/:func:`from_sql`."""

    columns: list[str] | None = None
    """Visible columns in display order; ``None`` means every column."""

    derived: list[DerivedColumn] = field(default_factory=list)
    filters: FilterGroup = field(default_factory=FilterGroup)
    order_by: list[SortKey] = field(default_factory=list)
    search: str = ""
    search_columns: list[str] | None = None
    raw_where: str = ""
    """A free-form predicate typed by the user; ANDed with everything else."""

    distinct: bool = False

    # ------------------------------------------------------------------ SQL

    def select_list(self, schema: Schema | None = None) -> str:
        parts: list[str] = []
        if self.columns is None:
            parts.append("*")
        elif self.columns:
            parts.extend(quote_ident(c) for c in self.columns)
        else:
            # Every column hidden: still produce a valid, empty-width result.
            parts.append("NULL AS __empty")
        parts.extend(d.to_sql() for d in self.derived)
        return ", ".join(parts)

    def _search_sql(self, schema: Schema | None) -> str | None:
        needle = self.search.strip()
        if not needle:
            return None
        if self.search_columns is not None:
            names = list(self.search_columns)
        elif schema is not None:
            names = [c.name for c in schema if c.kind not in _UNSEARCHABLE]
        else:
            return None
        if not names:
            return None
        lit = quote_string(needle.lower())
        terms = [
            f"contains(lower(CAST({quote_ident(n)} AS VARCHAR)), {lit})" for n in names
        ]
        return "(" + " OR ".join(terms) + ")"

    def where_sql(self, schema: Schema | None = None) -> str | None:
        parts: list[str] = []
        filt = self.filters.to_sql(schema)
        if filt:
            parts.append(filt)
        search = self._search_sql(schema)
        if search:
            parts.append(search)
        if self.raw_where.strip():
            parts.append(f"({self.raw_where.strip()})")
        if not parts:
            return None
        return " AND ".join(parts)

    def order_sql(self) -> str | None:
        if not self.order_by:
            return None
        return ", ".join(k.to_sql() for k in self.order_by)

    def to_sql(self, schema: Schema | None = None, limit: int | None = None, offset: int = 0) -> str:
        """Render the full statement."""
        distinct = "DISTINCT " if self.distinct else ""
        sql = f"SELECT {distinct}{self.select_list(schema)}\nFROM {self.base}"
        where = self.where_sql(schema)
        if where:
            sql += f"\nWHERE {where}"
        order = self.order_sql()
        if order:
            sql += f"\nORDER BY {order}"
        if limit is not None:
            sql += f"\nLIMIT {int(limit)}"
            if offset:
                sql += f" OFFSET {int(offset)}"
        return sql

    def count_sql(self, schema: Schema | None = None) -> str:
        """Count matching rows without materialising them."""
        where = self.where_sql(schema)
        if self.distinct or self.derived:
            inner = self.to_sql(schema)
            return f"SELECT count(*) FROM ({inner}) AS __c"
        sql = f"SELECT count(*) FROM {self.base}"
        if where:
            sql += f" WHERE {where}"
        return sql

    def filtered_base(self, schema: Schema | None = None, alias: str = "f") -> str:
        """A FROM expression covering the same rows, for profiling and charts."""
        where = self.where_sql(schema)
        if not where and not self.derived and not self.distinct:
            return self.base
        return from_sql(self.to_sql(schema), alias)

    # -------------------------------------------------------------- helpers

    def toggle_sort(self, column: str, additive: bool = False) -> None:
        """Cycle a column through ascending -> descending -> unsorted."""
        existing = next((k for k in self.order_by if k.column == column), None)
        if existing is None:
            key = SortKey(column, descending=False)
            if additive:
                self.order_by.append(key)
            else:
                self.order_by = [key]
            return
        if not existing.descending:
            existing.descending = True
            if not additive:
                self.order_by = [existing]
            return
        self.order_by = [k for k in self.order_by if k.column != column]

    def sort_state(self, column: str) -> tuple[bool, int] | None:
        """``(descending, priority)`` for a column, or ``None`` if unsorted."""
        for i, key in enumerate(self.order_by):
            if key.column == column:
                return key.descending, i
        return None

    def clone(self) -> QuerySpec:
        import copy

        return copy.deepcopy(self)

    def is_filtered(self) -> bool:
        return bool(self.where_sql(None) or self.search.strip())

    def to_dict(self) -> dict:
        return {
            "base": self.base,
            "columns": self.columns,
            "derived": [d.to_dict() for d in self.derived],
            "filters": self.filters.to_dict(),
            "order_by": [k.to_dict() for k in self.order_by],
            "search": self.search,
            "search_columns": self.search_columns,
            "raw_where": self.raw_where,
            "distinct": self.distinct,
        }

    @staticmethod
    def from_dict(d: dict) -> QuerySpec:
        return QuerySpec(
            base=d["base"],
            columns=d.get("columns"),
            derived=[DerivedColumn.from_dict(x) for x in d.get("derived", [])],
            filters=FilterGroup.from_dict(d.get("filters", {})),
            order_by=[SortKey.from_dict(x) for x in d.get("order_by", [])],
            search=d.get("search", ""),
            search_columns=d.get("search_columns"),
            raw_where=d.get("raw_where", ""),
            distinct=d.get("distinct", False),
        )
