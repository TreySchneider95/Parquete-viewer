"""Data sources: anything that can be loaded into the viewer.

A source is one *logical table*. It may be backed by a single file, a glob of
hundreds of files, a hive-partitioned directory tree, or a SQL expression
derived from other sources. In every case the source knows how to render
itself as a SQL ``FROM`` expression, which is all the rest of the app needs.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from enum import Enum
from glob import glob, has_magic
from pathlib import Path

from .schema import Schema
from .sql import quote_string

__all__ = ["Format", "Source", "SourceError", "detect_format", "resolve_paths", "make_view_name"]


class SourceError(Exception):
    """Raised when a source cannot be resolved or read."""


class Format(str, Enum):
    PARQUET = "parquet"
    CSV = "csv"
    JSON = "json"
    SQL = "sql"

    @property
    def label(self) -> str:
        return {"parquet": "Parquet", "csv": "CSV", "json": "JSON", "sql": "Derived"}[self.value]


_COMPRESSION_SUFFIXES = {".gz", ".zst", ".bz2", ".zstd", ".br"}

_EXTENSIONS: dict[str, Format] = {
    ".parquet": Format.PARQUET,
    ".pq": Format.PARQUET,
    ".parq": Format.PARQUET,
    ".csv": Format.CSV,
    ".tsv": Format.CSV,
    ".txt": Format.CSV,
    ".json": Format.JSON,
    ".ndjson": Format.JSON,
    ".jsonl": Format.JSON,
}

#: Patterns tried, in order, when a directory is loaded.
_DIR_PATTERNS = [
    ("**/*.parquet", Format.PARQUET),
    ("**/*.pq", Format.PARQUET),
    ("**/*.csv", Format.CSV),
    ("**/*.tsv", Format.CSV),
    ("**/*.jsonl", Format.JSON),
    ("**/*.ndjson", Format.JSON),
    ("**/*.json", Format.JSON),
]

SUPPORTED_GLOB = "Data files (*.parquet *.pq *.parq *.csv *.tsv *.json *.jsonl *.ndjson);;All files (*)"


def _strip_compression(name: str) -> str:
    stem = name
    while True:
        base, ext = os.path.splitext(stem)
        if ext.lower() in _COMPRESSION_SUFFIXES:
            stem = base
        else:
            return stem


def detect_format(path: str) -> Format:
    """Guess a file's format from its extension (compression-aware)."""
    ext = os.path.splitext(_strip_compression(path))[1].lower()
    fmt = _EXTENSIONS.get(ext)
    if fmt is None:
        # Unknown extension: parquet is the app's home format, so assume it and
        # let DuckDB produce a precise error if the guess is wrong.
        return Format.PARQUET
    return fmt


def resolve_paths(spec: str) -> tuple[list[str], Format]:
    """Expand a user-supplied path spec into concrete files plus a format.

    Accepts a single file, a glob, or a directory (searched recursively).
    Remote URIs (``s3://``, ``https://`` …) are passed straight through to
    DuckDB, which knows how to read them.
    """
    spec = spec.strip()
    if not spec:
        raise SourceError("Empty path")

    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", spec):
        return [spec], detect_format(spec)

    path = Path(spec).expanduser()

    if has_magic(str(path)):
        matches = sorted(glob(str(path), recursive=True))
        matches = [m for m in matches if os.path.isfile(m)]
        if not matches:
            raise SourceError(f"No files match {spec!r}")
        return matches, detect_format(matches[0])

    if path.is_dir():
        for pattern, fmt in _DIR_PATTERNS:
            matches = sorted(str(p) for p in path.glob(pattern) if p.is_file())
            if matches:
                return matches, fmt
        raise SourceError(f"No data files found under {path}")

    if path.is_file():
        return [str(path)], detect_format(str(path))

    raise SourceError(f"Not found: {path}")


_IDENT_SAFE = re.compile(r"[^0-9a-zA-Z_]+")


def make_view_name(label: str, taken: set[str] | None = None) -> str:
    """Turn a display label into a unique, SQL-safe view name."""
    base = _IDENT_SAFE.sub("_", label).strip("_") or "source"
    if base[0].isdigit():
        base = "t_" + base
    base = base[:48]
    taken = taken or set()
    if base not in taken:
        return base
    i = 2
    while f"{base}_{i}" in taken:
        i += 1
    return f"{base}_{i}"


def default_label(spec: str, paths: list[str]) -> str:
    """A friendly display name for a source."""
    p = Path(spec.rstrip("/"))
    if has_magic(spec):
        # "logs/2024-*/part-*.parquet" -> "logs" (the last literal segment)
        literal_parts = [part for part in p.parts if not has_magic(part)]
        return literal_parts[-1] if literal_parts else "glob"
    if p.is_dir():
        return p.name or str(p)
    stem = Path(_strip_compression(p.name)).stem
    return stem or p.name


@dataclass
class Source:
    """One loaded dataset."""

    name: str
    """Display name; also used verbatim as the DuckDB view name."""

    spec: str
    """The original path/glob/directory the user asked for."""

    fmt: Format = Format.PARQUET
    paths: list[str] = field(default_factory=list)
    sql: str | None = None
    """For :attr:`Format.SQL` sources, the SELECT statement backing the view."""

    # Reader options
    union_by_name: bool = True
    hive_partitioning: bool = True
    include_filename: bool = False

    # Populated once the source is registered with an engine.
    schema: Schema = field(default_factory=Schema)
    row_count: int | None = None
    size_bytes: int | None = None
    error: str | None = None

    @staticmethod
    def from_path(spec: str, name: str | None = None, taken: set[str] | None = None) -> Source:
        paths, fmt = resolve_paths(spec)
        label = name or default_label(spec, paths)
        return Source(
            name=make_view_name(label, taken),
            spec=spec,
            fmt=fmt,
            paths=paths,
            include_filename=False,
        )

    @staticmethod
    def from_sql(sql: str, name: str, taken: set[str] | None = None) -> Source:
        return Source(name=make_view_name(name, taken), spec=name, fmt=Format.SQL, sql=sql)

    @property
    def is_derived(self) -> bool:
        return self.fmt is Format.SQL

    @property
    def file_count(self) -> int:
        return len(self.paths)

    def compute_size(self) -> int | None:
        """Total on-disk size, or None for derived/remote sources."""
        total = 0
        for p in self.paths:
            try:
                total += os.path.getsize(p)
            except OSError:
                return None
        self.size_bytes = total
        return total

    def reader_sql(self) -> str:
        """The SQL expression that reads this source's underlying data."""
        if self.fmt is Format.SQL:
            if not self.sql:
                raise SourceError(f"Derived source {self.name!r} has no SQL")
            return f"({self.sql})"

        if not self.paths:
            raise SourceError(f"Source {self.name!r} has no files")

        files = "[" + ", ".join(quote_string(p) for p in self.paths) + "]"
        opts: list[str] = []
        multi = len(self.paths) > 1

        if self.fmt is Format.PARQUET:
            fn = "read_parquet"
            if multi and self.union_by_name:
                opts.append("union_by_name = true")
            if self.hive_partitioning:
                opts.append("hive_partitioning = true")
        elif self.fmt is Format.CSV:
            fn = "read_csv_auto"
            opts.append("sample_size = -1")
            if multi and self.union_by_name:
                opts.append("union_by_name = true")
        else:
            fn = "read_json_auto"
            if multi and self.union_by_name:
                opts.append("union_by_name = true")

        if self.include_filename:
            opts.append("filename = true")

        args = ", ".join([files, *opts])
        return f"{fn}({args})"

    def create_view_sql(self) -> str:
        from .sql import quote_ident

        return f"CREATE OR REPLACE VIEW {quote_ident(self.name)} AS SELECT * FROM {self.reader_sql()}"

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "spec": self.spec,
            "fmt": self.fmt.value,
            "sql": self.sql,
            "union_by_name": self.union_by_name,
            "hive_partitioning": self.hive_partitioning,
            "include_filename": self.include_filename,
        }

    @staticmethod
    def from_dict(data: dict) -> Source:
        fmt = Format(data.get("fmt", "parquet"))
        if fmt is Format.SQL:
            src = Source(name=data["name"], spec=data.get("spec", data["name"]), fmt=fmt, sql=data.get("sql"))
        else:
            paths, detected = resolve_paths(data["spec"])
            src = Source(name=data["name"], spec=data["spec"], fmt=detected, paths=paths)
        src.union_by_name = data.get("union_by_name", True)
        src.hive_partitioning = data.get("hive_partitioning", True)
        src.include_filename = data.get("include_filename", False)
        return src
