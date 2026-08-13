"""Column schema and semantic type classification.

DuckDB reports a rich physical type for every column. The UI cares less about
the exact physical type than about the *kind* of interaction it should offer:
a range slider for numbers, a date picker for timestamps, a value picker for
low-cardinality strings, and so on. :func:`classify` maps the former onto the
latter.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum

__all__ = ["ColumnKind", "Column", "classify", "Schema"]


class ColumnKind(str, Enum):
    NUMERIC = "numeric"
    TEMPORAL = "temporal"
    TEXT = "text"
    BOOLEAN = "boolean"
    NESTED = "nested"
    BINARY = "binary"
    OTHER = "other"

    @property
    def icon(self) -> str:
        return {
            ColumnKind.NUMERIC: "#",
            ColumnKind.TEMPORAL: "◷",
            ColumnKind.TEXT: "T",
            ColumnKind.BOOLEAN: "◧",
            ColumnKind.NESTED: "{}",
            ColumnKind.BINARY: "⬚",
            ColumnKind.OTHER: "?",
        }[self]


_NUMERIC = re.compile(
    r"^(TINYINT|SMALLINT|INTEGER|BIGINT|HUGEINT|UHUGEINT|UTINYINT|USMALLINT|UINTEGER|"
    r"UBIGINT|FLOAT|DOUBLE|REAL|DECIMAL|NUMERIC|INT\d*|SIGNED|UNSIGNED)"
)
_TEMPORAL = re.compile(r"^(DATE|TIME|TIMESTAMP|DATETIME|INTERVAL)")
_TEXT = re.compile(r"^(VARCHAR|CHAR|STRING|TEXT|UUID|ENUM|JSON|BPCHAR)")
_NESTED = re.compile(r"^(STRUCT|MAP|UNION|ROW)|\[\]$|^LIST")
_BINARY = re.compile(r"^(BLOB|BYTEA|VARBINARY|BINARY|BIT)")


def classify(duckdb_type: str) -> ColumnKind:
    """Map a DuckDB type string onto a :class:`ColumnKind`."""
    t = (duckdb_type or "").strip().upper()
    if t.startswith("BOOLEAN") or t == "BOOL":
        return ColumnKind.BOOLEAN
    # Check nested first: "INTEGER[]" is a list, not a number.
    if _NESTED.search(t):
        return ColumnKind.NESTED
    if _TEMPORAL.match(t):
        return ColumnKind.TEMPORAL
    if _NUMERIC.match(t):
        return ColumnKind.NUMERIC
    if _BINARY.match(t):
        return ColumnKind.BINARY
    if _TEXT.match(t):
        return ColumnKind.TEXT
    return ColumnKind.OTHER


@dataclass(frozen=True)
class Column:
    """One column of a source or query result."""

    name: str
    type: str
    kind: ColumnKind = field(default=ColumnKind.OTHER)

    @staticmethod
    def make(name: str, type_: str) -> Column:
        return Column(name=name, type=str(type_), kind=classify(str(type_)))

    @property
    def is_sortable(self) -> bool:
        return self.kind not in (ColumnKind.NESTED, ColumnKind.BINARY)

    @property
    def is_numeric(self) -> bool:
        return self.kind is ColumnKind.NUMERIC

    def short_type(self) -> str:
        """A compact type label for headers (STRUCT(...) -> STRUCT)."""
        t = self.type
        for cut in ("(", "["):
            idx = t.find(cut)
            if idx > 0:
                t = t[:idx] + ("[]" if cut == "[" else "(…)")
                break
        return t


class Schema:
    """An ordered collection of columns with name-based lookup."""

    def __init__(self, columns: list[Column] | None = None) -> None:
        self._columns: list[Column] = list(columns or [])
        self._by_name = {c.name: c for c in self._columns}

    def __iter__(self):
        return iter(self._columns)

    def __len__(self) -> int:
        return len(self._columns)

    def __getitem__(self, index: int) -> Column:
        return self._columns[index]

    def __contains__(self, name: object) -> bool:
        return name in self._by_name

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Schema({[c.name for c in self._columns]!r})"

    @property
    def names(self) -> list[str]:
        return [c.name for c in self._columns]

    @property
    def columns(self) -> list[Column]:
        return list(self._columns)

    def get(self, name: str) -> Column | None:
        return self._by_name.get(name)

    def index_of(self, name: str) -> int:
        for i, c in enumerate(self._columns):
            if c.name == name:
                return i
        return -1

    def of_kind(self, *kinds: ColumnKind) -> list[Column]:
        return [c for c in self._columns if c.kind in kinds]

    @staticmethod
    def from_pairs(pairs) -> Schema:
        """Build from an iterable of ``(name, duckdb_type)`` pairs."""
        return Schema([Column.make(n, t) for n, t in pairs])
