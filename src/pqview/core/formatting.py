"""Turning values into readable cell text.

The grid renders millions of cells, so formatting is deliberately cheap: a
formatter is chosen once per column and then applied per value.
"""

from __future__ import annotations

import datetime as dt
import json
import math
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from .schema import Column, ColumnKind

__all__ = ["NULL_TEXT", "formatter_for", "format_value", "human_count", "human_bytes", "human_ms"]

NULL_TEXT = "∅"
_MAX_CELL_CHARS = 300


def _fmt_float(value: float) -> str:
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "∞" if value > 0 else "-∞"
    if value == 0:
        return "0"
    magnitude = abs(value)
    if magnitude >= 1e15 or magnitude < 1e-4:
        return f"{value:.6g}"
    # Trim trailing zeros but keep the number recognisable.
    text = f"{value:,.6f}".rstrip("0").rstrip(".")
    return text or "0"


def _fmt_int(value: int) -> str:
    return f"{value:,}"


def _fmt_temporal(value: Any) -> str:
    if isinstance(value, dt.datetime):
        text = value.isoformat(sep=" ", timespec="milliseconds")
        return text[:-4] if text.endswith(".000") else text
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return str(value)
    return str(value)


def _fmt_bytes(value: bytes) -> str:
    head = value[:16]
    text = " ".join(f"{b:02x}" for b in head)
    return f"{text}…  ({len(value)} bytes)" if len(value) > 16 else f"{text}  ({len(value)} bytes)"


def _fmt_nested(value: Any) -> str:
    try:
        text = json.dumps(value, default=str, ensure_ascii=False, separators=(", ", ": "))
    except (TypeError, ValueError):
        text = str(value)
    return text


def _fmt_text(value: Any) -> str:
    text = str(value)
    if "\n" in text or "\t" in text:
        text = text.replace("\n", "⏎").replace("\t", "→")
    return text


def formatter_for(column: Column) -> Callable[[Any], str]:
    """Pick a display formatter for a column, once, at query time."""
    kind = column.kind

    if kind is ColumnKind.NUMERIC:
        def fmt(value: Any) -> str:
            if value is None:
                return NULL_TEXT
            if isinstance(value, bool):
                return "true" if value else "false"
            if isinstance(value, int):
                return _fmt_int(value)
            if isinstance(value, Decimal):
                return f"{value:,f}"
            if isinstance(value, float):
                return _fmt_float(value)
            return str(value)
    elif kind is ColumnKind.TEMPORAL:
        def fmt(value: Any) -> str:
            return NULL_TEXT if value is None else _fmt_temporal(value)
    elif kind is ColumnKind.BOOLEAN:
        def fmt(value: Any) -> str:
            if value is None:
                return NULL_TEXT
            return "true" if value else "false"
    elif kind is ColumnKind.BINARY:
        def fmt(value: Any) -> str:
            if value is None:
                return NULL_TEXT
            if isinstance(value, (bytes, bytearray)):
                return _fmt_bytes(bytes(value))
            return str(value)
    elif kind is ColumnKind.NESTED:
        def fmt(value: Any) -> str:
            return NULL_TEXT if value is None else _truncate(_fmt_nested(value))
    else:
        def fmt(value: Any) -> str:
            return NULL_TEXT if value is None else _truncate(_fmt_text(value))

    return fmt


def _truncate(text: str) -> str:
    return text if len(text) <= _MAX_CELL_CHARS else text[: _MAX_CELL_CHARS - 1] + "…"


def format_value(value: Any, column: Column | None = None) -> str:
    """Format a single value (convenience wrapper around :func:`formatter_for`)."""
    if column is None:
        if value is None:
            return NULL_TEXT
        if isinstance(value, (dict, list)):
            return _fmt_nested(value)
        if isinstance(value, float):
            return _fmt_float(value)
        if isinstance(value, int) and not isinstance(value, bool):
            return _fmt_int(value)
        return _fmt_text(value)
    return formatter_for(column)(value)


def format_full(value: Any) -> str:
    """Untruncated rendering, for the detail pane and clipboard."""
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        try:
            return json.dumps(value, default=str, ensure_ascii=False, indent=2)
        except (TypeError, ValueError):
            return str(value)
    if isinstance(value, (bytes, bytearray)):
        return _fmt_bytes(bytes(value))
    if isinstance(value, (dt.date, dt.time, dt.datetime)):
        return _fmt_temporal(value)
    return str(value)


def human_count(n: int | None) -> str:
    if n is None:
        return "—"
    if n < 1000:
        return str(n)
    for limit, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(n) >= limit:
            scaled = n / limit
            text = f"{scaled:.1f}".rstrip("0").rstrip(".")
            return f"{text}{suffix}"
    return str(n)


def human_bytes(n: int | None) -> str:
    if n is None:
        return "—"
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            precision = 0 if unit == "B" or size >= 100 else 1
            return f"{size:.{precision}f} {unit}"
        size /= 1024
    return f"{size:.1f} PB"


def human_ms(ms: float | None) -> str:
    if ms is None:
        return "—"
    if ms < 1:
        return "<1 ms"
    if ms < 1000:
        return f"{ms:.0f} ms"
    return f"{ms / 1000:.2f} s"


def human_pct(fraction: float | None) -> str:
    if fraction is None:
        return "—"
    pct = fraction * 100
    if 0 < pct < 0.1:
        return "<0.1%"
    return f"{pct:.1f}%"
