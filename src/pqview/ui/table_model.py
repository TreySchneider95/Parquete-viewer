"""A windowed table model backed by SQL.

The model never holds the dataset. It holds the *row count* and a small LRU of
fetched pages; when the view paints a cell whose page is missing, the page is
requested asynchronously and filled in when it arrives. Scrolling a 200-million
row table therefore costs the same as scrolling a 200-row one.

Formatting is lazy too - only cells that actually get painted are turned into
strings, which is what keeps 300-column tables smooth.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont

from ..core.engine import Engine, QueryResult
from ..core.formatting import NULL_TEXT, format_full, formatter_for
from ..core.query import QuerySpec
from ..core.schema import Column, ColumnKind, Schema
from .async_query import QueryRunner
from .theme import ALIGN_LEFT, ALIGN_RIGHT, mono_font, theme

__all__ = ["PagedTableModel", "PAGE_ROWS"]

PAGE_ROWS = 500
MAX_CACHED_PAGES = 32
#: Qt indexes rows with a signed 32-bit int; beyond this we show a prefix.
MAX_ADDRESSABLE_ROWS = 2_000_000_000


@dataclass
class _Page:
    columns: list[list[Any]]
    """Raw values, one list per column."""

    n_rows: int
    text: dict[tuple[int, int], str] = field(default_factory=dict)
    """Memoised display strings, keyed by ``(row_in_page, column)``."""


class PagedTableModel(QAbstractTableModel):
    """Rows come from ``spec``; pages are fetched on demand."""

    countChanged = Signal(int, bool)  # rows, is_exact
    loadingChanged = Signal(bool)
    errorRaised = Signal(str)
    queryTimed = Signal(float)
    schemaChanged = Signal()

    def __init__(self, runner: QueryRunner, parent=None) -> None:
        super().__init__(parent)
        self._runner = runner
        self._spec: QuerySpec | None = None
        self._base_schema: Schema = Schema()
        self._result_schema: Schema = Schema()
        self._formatters: list[Callable[[Any], str]] = []

        self._pages: OrderedDict[int, _Page] = OrderedDict()
        self._inflight: set[int] = set()
        self._wanted: set[int] = set()
        self._generation = 0
        self._row_count = 0
        self._count_exact = False
        self._error: str | None = None
        self._elapsed_ms: float | None = None

        self._tint_column: str | None = None
        self._tints: dict[Any, QColor] = {}
        self._mono = mono_font()

        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.setInterval(0)
        self._flush_timer.timeout.connect(self._flush_requests)

        runner.resultReady.connect(self._on_result)
        runner.errorRaised.connect(self._on_error)

    # ------------------------------------------------------------------ setup

    @property
    def spec(self) -> QuerySpec | None:
        return self._spec

    @property
    def base_schema(self) -> Schema:
        return self._base_schema

    @property
    def result_schema(self) -> Schema:
        return self._result_schema

    @property
    def row_count(self) -> int:
        return self._row_count

    @property
    def count_is_exact(self) -> bool:
        return self._count_exact

    @property
    def elapsed_ms(self) -> float | None:
        return self._elapsed_ms

    @property
    def error(self) -> str | None:
        return self._error

    def set_tints(self, column: str | None, mapping: dict[Any, QColor]) -> None:
        """Colour whole rows by the value of one column (used by the diff view)."""
        self._tint_column = column
        self._tints = mapping
        self.layoutChanged.emit()

    def set_query(self, spec: QuerySpec, base_schema: Schema) -> None:
        self._spec = spec
        self._base_schema = base_schema
        self.reload()

    def reload(self) -> None:
        """Re-run the current query from scratch."""
        if self._spec is None:
            return
        self._generation += 1
        generation = self._generation
        spec = self._spec.clone()
        schema = self._base_schema

        self.beginResetModel()
        self._pages.clear()
        self._inflight.clear()
        self._wanted.clear()
        self._row_count = 0
        self._count_exact = False
        self._error = None
        self._apply_expected_schema()
        self.endResetModel()

        self.loadingChanged.emit(True)

        count_sql = spec.count_sql(schema)
        self._runner.submit(
            self._count_key(),
            lambda engine, sql=count_sql, g=generation: ("count", g, engine.scalar(sql)),
        )
        self._request_page(0)

    def _apply_expected_schema(self) -> None:
        """Headers we can show before the first row arrives."""
        if self._spec is None:
            self._result_schema = Schema()
        elif self._spec.columns is None:
            columns = list(self._base_schema.columns)
            columns += [Column.make(d.name, "VARCHAR") for d in self._spec.derived]
            self._result_schema = Schema(columns)
        else:
            columns = [
                self._base_schema.get(name) or Column.make(name, "VARCHAR")
                for name in self._spec.columns
            ]
            columns += [Column.make(d.name, "VARCHAR") for d in self._spec.derived]
            self._result_schema = Schema(columns)
        self._formatters = [formatter_for(c) for c in self._result_schema]

    # ------------------------------------------------------------ Qt overrides

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: B008
        if parent.isValid():
            return 0
        return min(self._row_count, MAX_ADDRESSABLE_ROWS)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: B008
        if parent.isValid():
            return 0
        return len(self._result_schema)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Vertical:
            if role == Qt.ItemDataRole.DisplayRole:
                return f"{section + 1:,}"
            if role == Qt.ItemDataRole.TextAlignmentRole:
                return ALIGN_RIGHT
            if role == Qt.ItemDataRole.ForegroundRole:
                return QColor(theme().text_faint)
            if role == Qt.ItemDataRole.FontRole:
                font = QFont(self._mono)
                font.setPointSize(max(9, self._mono.pointSize() - 1))
                return font
            return None

        if section >= len(self._result_schema):
            return None
        column = self._result_schema[section]
        if role == Qt.ItemDataRole.DisplayRole:
            return column.name
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"{column.name}\n{column.type}"
        if role == Qt.ItemDataRole.UserRole:
            return column
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row, col = index.row(), index.column()
        if col >= len(self._result_schema):
            return None

        if role == Qt.ItemDataRole.TextAlignmentRole:
            kind = self._result_schema[col].kind
            return ALIGN_RIGHT if kind is ColumnKind.NUMERIC else ALIGN_LEFT

        if role == Qt.ItemDataRole.FontRole:
            return self._mono

        page_index, offset = divmod(row, PAGE_ROWS)
        page = self._pages.get(page_index)
        if page is None:
            if role == Qt.ItemDataRole.DisplayRole:
                self._request_page(page_index)
                return "⋯"
            return None
        if offset >= page.n_rows:
            return None

        if role == Qt.ItemDataRole.DisplayRole:
            cached = page.text.get((offset, col))
            if cached is None:
                cached = self._formatters[col](page.columns[col][offset])
                page.text[(offset, col)] = cached
            return cached

        if role == Qt.ItemDataRole.ForegroundRole:
            if page.columns[col][offset] is None:
                return QColor(theme().text_faint)
            return None

        if role == Qt.ItemDataRole.BackgroundRole and self._tint_column:
            tint_index = self._result_schema.index_of(self._tint_column)
            if tint_index >= 0:
                return self._tints.get(page.columns[tint_index][offset])
            return None

        if role == Qt.ItemDataRole.ToolTipRole:
            value = page.columns[col][offset]
            text = format_full(value) if value is not None else NULL_TEXT
            return text if len(text) <= 2000 else text[:2000] + "\n…"

        if role == Qt.ItemDataRole.UserRole:
            return page.columns[col][offset]

        return None

    # ------------------------------------------------------------ value access

    def raw_value(self, row: int, col: int) -> Any:
        page = self._pages.get(row // PAGE_ROWS)
        if page is None or col >= len(page.columns):
            return None
        offset = row % PAGE_ROWS
        return page.columns[col][offset] if offset < page.n_rows else None

    def raw_row(self, row: int) -> dict[str, Any] | None:
        page = self._pages.get(row // PAGE_ROWS)
        if page is None:
            return None
        offset = row % PAGE_ROWS
        if offset >= page.n_rows:
            return None
        return {
            column.name: page.columns[i][offset]
            for i, column in enumerate(self._result_schema)
            if i < len(page.columns)
        }

    def loaded_rows(self, start: int, count: int) -> list[list[Any]]:
        """Rows already in cache within a range - used for auto-sizing columns."""
        out: list[list[Any]] = []
        for row in range(start, start + count):
            page = self._pages.get(row // PAGE_ROWS)
            if page is None:
                continue
            offset = row % PAGE_ROWS
            if offset < page.n_rows:
                out.append([col[offset] for col in page.columns])
        return out

    # --------------------------------------------------------------- fetching

    def _request_page(self, page_index: int) -> None:
        if page_index in self._pages or page_index in self._inflight:
            return
        self._wanted.add(page_index)
        if not self._flush_timer.isActive():
            self._flush_timer.start()

    def _flush_requests(self) -> None:
        if self._spec is None:
            return
        wanted, self._wanted = self._wanted, set()
        spec = self._spec
        schema = self._base_schema
        generation = self._generation
        for page_index in sorted(wanted):
            if page_index in self._pages or page_index in self._inflight:
                continue
            self._inflight.add(page_index)
            sql = spec.to_sql(schema, limit=PAGE_ROWS, offset=page_index * PAGE_ROWS)

            def run(engine: Engine, sql=sql, p=page_index, g=generation):
                return ("page", g, p, engine.fetch(sql))

            self._runner.submit(self._page_key(page_index), run)

    def _count_key(self) -> str:
        return f"count:{id(self)}"

    def _page_key(self, page_index: int) -> str:
        return f"page:{id(self)}:{page_index}"

    def _owns(self, key: str) -> bool:
        """Runners are shared between tabs, so every result must be claimed."""
        return key == self._count_key() or key.startswith(f"page:{id(self)}:")

    def _on_result(self, _job_id: int, key: str, payload: Any) -> None:
        if not self._owns(key) or not isinstance(payload, tuple) or not payload:
            return
        kind = payload[0]
        if kind == "count":
            _, generation, value = payload
            if generation != self._generation:
                return
            self._set_row_count(int(value or 0), exact=True)
            if not self._runner.busy:
                self.loadingChanged.emit(False)
        elif kind == "page":
            _, generation, page_index, result = payload
            if generation != self._generation:
                return
            self._inflight.discard(page_index)
            self._install_page(page_index, result)
            if not self._runner.busy:
                self.loadingChanged.emit(False)

    def _on_error(self, _job_id: int, key: str, message: str) -> None:
        if not self._owns(key):
            return
        self._inflight.clear()
        self._error = message
        self.errorRaised.emit(message)
        self.loadingChanged.emit(False)

    def _install_page(self, page_index: int, result: QueryResult) -> None:
        table = result.table
        self._elapsed_ms = result.elapsed_ms
        self.queryTimed.emit(result.elapsed_ms)

        if result.schema.names != self._result_schema.names:
            # Derived columns and ``SELECT *`` only reveal their true shape once
            # rows come back; adopt the real schema and repaint headers.
            self.beginResetModel()
            self._result_schema = result.schema
            self._formatters = [formatter_for(c) for c in self._result_schema]
            self._pages.clear()
            self.endResetModel()
            self.schemaChanged.emit()

        page = _Page(
            columns=[table.column(i).to_pylist() for i in range(table.num_columns)],
            n_rows=table.num_rows,
        )
        self._pages[page_index] = page
        self._pages.move_to_end(page_index)
        while len(self._pages) > MAX_CACHED_PAGES:
            self._pages.popitem(last=False)

        # Before the exact count lands, grow the model to cover what we have so
        # the first page is visible immediately.
        if not self._count_exact:
            known = page_index * PAGE_ROWS + page.n_rows
            if page.n_rows < PAGE_ROWS:
                self._set_row_count(known, exact=True)
            elif known > self._row_count:
                self._set_row_count(known, exact=False)

        if page.n_rows:
            top = self.index(page_index * PAGE_ROWS, 0)
            bottom = self.index(
                min(page_index * PAGE_ROWS + page.n_rows - 1, max(self._row_count - 1, 0)),
                max(self.columnCount() - 1, 0),
            )
            if top.isValid() and bottom.isValid():
                self.dataChanged.emit(top, bottom)

    def _set_row_count(self, count: int, *, exact: bool) -> None:
        if count == self._row_count and exact == self._count_exact:
            return
        if count > self._row_count:
            start = self._row_count
            self.beginInsertRows(QModelIndex(), min(start, MAX_ADDRESSABLE_ROWS - 1),
                                 min(count, MAX_ADDRESSABLE_ROWS) - 1)
            self._row_count = count
            self._count_exact = exact
            self.endInsertRows()
        elif count < self._row_count:
            self.beginRemoveRows(QModelIndex(), min(count, MAX_ADDRESSABLE_ROWS),
                                 min(self._row_count, MAX_ADDRESSABLE_ROWS) - 1)
            self._row_count = count
            self._count_exact = exact
            self.endRemoveRows()
        else:
            self._count_exact = exact
        self.countChanged.emit(self._row_count, self._count_exact)
