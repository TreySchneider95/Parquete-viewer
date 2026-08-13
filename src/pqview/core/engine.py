"""The DuckDB execution engine.

One :class:`Engine` owns a DuckDB database. Sources are registered as views,
so nothing is ever copied into memory up front - a 40 GB parquet directory and
a 4 KB CSV are loaded the same way and cost the same at load time. Worker
threads call :meth:`Engine.child` to get their own cursor over the same
database, which is DuckDB's supported concurrency model.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

import duckdb
import pyarrow as pa

from .schema import Schema
from .sources import Format, Source, SourceError
from .sql import quote_ident

__all__ = ["Engine", "QueryResult", "EngineError", "InterruptedQuery"]

_REMOTE = re.compile(r"^(s3|gs|gcs|az|azure|http|https|r2)://", re.IGNORECASE)


class EngineError(RuntimeError):
    """A query or registration failed."""


class InterruptedQuery(EngineError):
    """A query was cancelled because its result is no longer wanted."""


@dataclass
class QueryResult:
    table: pa.Table
    schema: Schema
    elapsed_ms: float
    sql: str

    @property
    def num_rows(self) -> int:
        return self.table.num_rows

    @property
    def num_columns(self) -> int:
        return self.table.num_columns


class Engine:
    """A thin, well-behaved wrapper around a DuckDB connection."""

    def __init__(
        self,
        database: str = ":memory:",
        *,
        threads: int | None = None,
        memory_limit: str | None = None,
        _conn: duckdb.DuckDBPyConnection | None = None,
        _sources: dict[str, Source] | None = None,
    ) -> None:
        self.conn = _conn if _conn is not None else duckdb.connect(database)
        self._sources: dict[str, Source] = _sources if _sources is not None else {}
        self._httpfs_ready = False
        if _conn is None:
            self._configure(threads, memory_limit)

    def _configure(self, threads: int | None, memory_limit: str | None) -> None:
        settings = [
            # Left at DuckDB's default of true on purpose. The grid pages with
            # LIMIT/OFFSET, so an unsorted view must return rows in the same
            # order every time or scrolling would duplicate and skip rows.
            "SET preserve_insertion_order = true",
            "SET enable_progress_bar = false",
        ]
        if threads:
            settings.append(f"SET threads = {int(threads)}")
        if memory_limit:
            settings.append(f"SET memory_limit = '{memory_limit}'")
        for stmt in settings:
            try:
                self.conn.execute(stmt)
            except duckdb.Error:
                pass  # Older builds may not know every setting; none are essential.

    # ------------------------------------------------------------- lifecycle

    def child(self) -> Engine:
        """A sibling engine on its own cursor, safe to use from another thread."""
        return Engine(_conn=self.conn.cursor(), _sources=self._sources)

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass

    def interrupt(self) -> None:
        """Abort whatever this connection is currently running."""
        try:
            self.conn.interrupt()
        except Exception:
            pass

    # --------------------------------------------------------------- sources

    @property
    def sources(self) -> dict[str, Source]:
        return self._sources

    def taken_names(self) -> set[str]:
        return set(self._sources)

    def _ensure_httpfs(self, paths: list[str]) -> None:
        if self._httpfs_ready or not any(_REMOTE.match(p) for p in paths):
            return
        try:
            self.conn.execute("INSTALL httpfs")
            self.conn.execute("LOAD httpfs")
        except duckdb.Error as exc:
            raise EngineError(
                "Remote paths need the DuckDB httpfs extension, which could not be "
                f"loaded: {exc}"
            ) from exc
        self._httpfs_ready = True

    def register(self, source: Source) -> Source:
        """Create the source's view and populate its schema and row count."""
        self._ensure_httpfs(source.paths)
        try:
            self.conn.execute(source.create_view_sql())
        except duckdb.Error as exc:
            raise SourceError(f"Could not read {source.spec}: {exc}") from exc

        source.schema = self.schema_of_relation(quote_ident(source.name))
        source.compute_size()
        self._sources[source.name] = source
        return source

    def unregister(self, name: str) -> None:
        self._sources.pop(name, None)
        try:
            self.conn.execute(f"DROP VIEW IF EXISTS {quote_ident(name)}")
        except duckdb.Error:
            pass

    def source_row_count(self, source: Source) -> int:
        """Row count for a source. For parquet this reads footers, not data."""
        count = self.scalar(f"SELECT count(*) FROM {quote_ident(source.name)}")
        source.row_count = int(count or 0)
        return source.row_count

    def file_stats(self, source: Source) -> list[dict[str, Any]]:
        """Per-file row counts and row-group counts (parquet only)."""
        if source.fmt is not Format.PARQUET or not source.paths:
            return []
        files = ", ".join(f"'{p}'" for p in source.paths if "'" not in p)
        if not files:
            return []
        try:
            table = self.fetch(
                "SELECT file_name, num_rows, num_row_groups "
                f"FROM parquet_file_metadata([{files}])"
            ).table
        except EngineError:
            return []
        return table.to_pylist()

    # --------------------------------------------------------------- queries

    def schema_of_relation(self, from_expr: str) -> Schema:
        """The schema produced by ``SELECT * FROM <from_expr>``, without reading rows."""
        return self.schema_of_sql(f"SELECT * FROM {from_expr}")

    def schema_of_sql(self, sql: str) -> Schema:
        try:
            rel = self.conn.sql(f"SELECT * FROM ({sql}) AS __s LIMIT 0")
            return Schema.from_pairs(zip(rel.columns, (str(t) for t in rel.types), strict=False))
        except duckdb.Error as exc:
            raise EngineError(str(exc)) from exc

    def fetch(self, sql: str) -> QueryResult:
        """Run a query and return the full result as an Arrow table."""
        started = time.perf_counter()
        try:
            result = self.conn.execute(sql)
            # to_arrow_table() is the current spelling; older DuckDB builds only
            # have fetch_arrow_table().
            reader = getattr(result, "to_arrow_table", None) or result.fetch_arrow_table
            table = reader()
        except duckdb.InterruptException as exc:
            raise InterruptedQuery("Query cancelled") from exc
        except duckdb.Error as exc:
            raise EngineError(_clean_error(exc, sql)) from exc
        elapsed = (time.perf_counter() - started) * 1000.0
        schema = Schema.from_pairs(
            (f.name, _arrow_type_name(f.type)) for f in table.schema
        )
        return QueryResult(table=table, schema=schema, elapsed_ms=elapsed, sql=sql)

    def scalar(self, sql: str, default: Any = None) -> Any:
        try:
            row = self.conn.execute(sql).fetchone()
        except duckdb.InterruptException as exc:
            raise InterruptedQuery("Query cancelled") from exc
        except duckdb.Error as exc:
            raise EngineError(_clean_error(exc, sql)) from exc
        if not row:
            return default
        return row[0]

    def execute(self, sql: str) -> None:
        """Run a statement for effect (DDL, SET, ...)."""
        try:
            self.conn.execute(sql)
        except duckdb.InterruptException as exc:
            raise InterruptedQuery("Statement cancelled") from exc
        except duckdb.Error as exc:
            raise EngineError(_clean_error(exc, sql)) from exc

    def explain(self, sql: str) -> str:
        try:
            rows = self.conn.execute(f"EXPLAIN {sql}").fetchall()
        except duckdb.Error as exc:
            raise EngineError(_clean_error(exc, sql)) from exc
        return "\n".join(str(r[-1]) for r in rows)

    def export(self, sql: str, path: str, fmt: str = "parquet") -> None:
        """Write a query's full result straight to disk, never through memory."""
        target = path.replace("'", "''")
        if fmt == "parquet":
            options = "(FORMAT PARQUET, COMPRESSION ZSTD)"
        elif fmt == "csv":
            options = "(FORMAT CSV, HEADER)"
        elif fmt == "json":
            options = "(FORMAT JSON)"
        else:
            raise EngineError(f"Unsupported export format {fmt!r}")
        self.execute(f"COPY ({sql}) TO '{target}' {options}")


def _arrow_type_name(t: pa.DataType) -> str:
    """Render an Arrow type using DuckDB-ish spelling for consistent classification."""
    if pa.types.is_timestamp(t):
        return "TIMESTAMP"
    if pa.types.is_date(t):
        return "DATE"
    if pa.types.is_time(t):
        return "TIME"
    if pa.types.is_boolean(t):
        return "BOOLEAN"
    if pa.types.is_string(t) or pa.types.is_large_string(t):
        return "VARCHAR"
    if pa.types.is_binary(t) or pa.types.is_large_binary(t) or pa.types.is_fixed_size_binary(t):
        return "BLOB"
    if pa.types.is_decimal(t):
        return f"DECIMAL({t.precision},{t.scale})"
    if pa.types.is_integer(t) or pa.types.is_floating(t):
        return str(t).upper()
    if pa.types.is_list(t) or pa.types.is_large_list(t) or pa.types.is_fixed_size_list(t):
        return f"{_arrow_type_name(t.value_type)}[]"
    if pa.types.is_struct(t):
        return "STRUCT(…)"
    if pa.types.is_map(t):
        return "MAP(…)"
    if pa.types.is_dictionary(t):
        return _arrow_type_name(t.value_type)
    return str(t).upper()


def _clean_error(exc: Exception, sql: str) -> str:
    """Trim DuckDB's error text to something that fits in a status bar."""
    message = str(exc).strip()
    message = message.split("\nLINE", 1)[0]
    for prefix in ("Binder Error: ", "Catalog Error: ", "Parser Error: ", "Conversion Error: "):
        if message.startswith(prefix):
            message = message[len(prefix):]
            break
    return message.replace("\n", " ").strip()[:400] or f"Query failed: {sql[:80]}"
