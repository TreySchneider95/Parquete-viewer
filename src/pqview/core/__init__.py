"""Qt-free core: data access, query building, profiling and diffing.

Nothing in this package imports Qt, so it can be exercised from tests, a REPL,
or a future headless front end.
"""

from .combine import SOURCE_COLUMN, stack_sql, trend_sql
from .diff import row_diff_sql, schema_diff, stat_comparison
from .engine import Engine, EngineError, InterruptedQuery, QueryResult
from .filters import Combinator, Condition, FilterGroup, Op, ops_for_kind
from .profile import ColumnProfile, profile_column
from .query import DerivedColumn, QuerySpec, SortKey, from_source, from_sql
from .schema import Column, ColumnKind, Schema
from .sources import Format, Source, SourceError
from .workspace import Workspace

__all__ = [
    "SOURCE_COLUMN",
    "Column",
    "ColumnKind",
    "ColumnProfile",
    "Combinator",
    "Condition",
    "DerivedColumn",
    "Engine",
    "EngineError",
    "FilterGroup",
    "Format",
    "InterruptedQuery",
    "Op",
    "QueryResult",
    "QuerySpec",
    "Schema",
    "SortKey",
    "Source",
    "SourceError",
    "Workspace",
    "from_source",
    "from_sql",
    "ops_for_kind",
    "profile_column",
    "row_diff_sql",
    "schema_diff",
    "stack_sql",
    "stat_comparison",
    "trend_sql",
]
