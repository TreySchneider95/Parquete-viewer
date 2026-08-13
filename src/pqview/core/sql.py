"""SQL construction helpers.

Everything the app sends to DuckDB is built through these helpers so that
identifiers and literals coming from user input (column names, filter values,
file paths) can never break out of their syntactic slot.
"""

from __future__ import annotations

import datetime as _dt
import decimal
from collections.abc import Iterable, Sequence
from typing import Any

__all__ = ["quote_ident", "quote_string", "literal", "literal_list", "alias", "indent"]


def quote_ident(name: str) -> str:
    """Quote an identifier for DuckDB (double quotes, doubled internally)."""
    return '"' + str(name).replace('"', '""') + '"'


def quote_string(value: str) -> str:
    """Quote a string literal (single quotes, doubled internally)."""
    return "'" + str(value).replace("'", "''") + "'"


def literal(value: Any) -> str:
    """Render a Python value as a DuckDB literal."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, decimal.Decimal)):
        return str(value)
    if isinstance(value, float):
        if value != value:  # NaN
            return "'NaN'::DOUBLE"
        if value == float("inf"):
            return "'Infinity'::DOUBLE"
        if value == float("-inf"):
            return "'-Infinity'::DOUBLE"
        return repr(value)
    if isinstance(value, _dt.datetime):
        return f"TIMESTAMP {quote_string(value.isoformat(sep=' '))}"
    if isinstance(value, _dt.date):
        return f"DATE {quote_string(value.isoformat())}"
    if isinstance(value, _dt.time):
        return f"TIME {quote_string(value.isoformat())}"
    if isinstance(value, (bytes, bytearray)):
        return "'" + "".join(f"\\x{b:02x}" for b in value) + "'::BLOB"
    return quote_string(str(value))


def literal_list(values: Iterable[Any]) -> str:
    """Render an iterable as a parenthesised literal list for IN (...)."""
    rendered = [literal(v) for v in values]
    if not rendered:
        return "(NULL)"  # matches nothing, and stays valid SQL
    return "(" + ", ".join(rendered) + ")"


def alias(expr: str, name: str) -> str:
    return f"{expr} AS {quote_ident(name)}"


def indent(text: str, spaces: int = 2) -> str:
    pad = " " * spaces
    return "\n".join(pad + line if line else line for line in text.splitlines())


def coalesce_cols(columns: Sequence[str]) -> str:
    return ", ".join(quote_ident(c) for c in columns)
