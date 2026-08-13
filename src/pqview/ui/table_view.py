"""The data grid widget: header painting, selection, and cell interactions."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QKeySequence,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QMenu, QTableView, QWidget

from ..core.formatting import format_full, format_value
from ..core.schema import Column, ColumnKind
from .table_model import PagedTableModel
from .theme import KIND_COLORS, mono_font, theme

__all__ = ["DataTableView", "DataHeaderView"]

DEFAULT_COLUMN_WIDTH = 150
MIN_COLUMN_WIDTH = 60
MAX_AUTOSIZE_WIDTH = 420
HEADER_HEIGHT = 44


class DataHeaderView(QHeaderView):
    """A two-line header: column name above, type below, with state badges."""

    sortToggled = Signal(str, bool)  # column, additive
    menuRequested = Signal(str, QPoint)  # column, global position

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setSectionsClickable(True)
        self.setSectionsMovable(True)
        self.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.setDefaultSectionSize(DEFAULT_COLUMN_WIDTH)
        self.setMinimumSectionSize(MIN_COLUMN_WIDTH)
        self.setHighlightSections(False)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setStretchLastSection(False)
        self._filtered: set[str] = set()
        self._sorted: dict[str, tuple[bool, int]] = {}
        self.sectionClicked.connect(self._on_clicked)
        self.customContextMenuRequested.connect(self._on_context_menu)

    def sizeHint(self):
        hint = super().sizeHint()
        hint.setHeight(HEADER_HEIGHT)
        return hint

    def set_state(self, filtered: set[str], sorted_: dict[str, tuple[bool, int]]) -> None:
        self._filtered = filtered
        self._sorted = sorted_
        self.viewport().update()

    def _column_at(self, index: int) -> Column | None:
        model = self.model()
        if model is None:
            return None
        return model.headerData(index, Qt.Orientation.Horizontal, Qt.ItemDataRole.UserRole)

    def _on_clicked(self, index: int) -> None:
        column = self._column_at(index)
        if column is not None and column.is_sortable:
            additive = bool(QGuiApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)
            self.sortToggled.emit(column.name, additive)

    def _on_context_menu(self, pos: QPoint) -> None:
        index = self.logicalIndexAt(pos)
        column = self._column_at(index)
        if column is not None:
            self.menuRequested.emit(column.name, self.mapToGlobal(pos))

    def paintSection(self, painter: QPainter, rect: QRect, index: int) -> None:
        column = self._column_at(index)
        if column is None:
            super().paintSection(painter, rect, index)
            return

        t = theme()
        painter.save()
        painter.fillRect(rect, QColor(t.surface_alt))

        pen = QPen(QColor(t.border))
        painter.setPen(pen)
        painter.drawLine(rect.right(), rect.top() + 6, rect.right(), rect.bottom() - 6)
        painter.drawLine(rect.left(), rect.bottom(), rect.right(), rect.bottom())

        sort_state = self._sorted.get(column.name)
        is_filtered = column.name in self._filtered

        right_pad = 6
        if sort_state is not None:
            right_pad += 16

        name_rect = QRect(rect.left() + 9, rect.top() + 5, rect.width() - 9 - right_pad, 17)
        type_rect = QRect(rect.left() + 9, rect.top() + 22, rect.width() - 9 - right_pad, 15)

        font = QFont()
        font.setPointSize(11)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor(t.text if (sort_state or is_filtered) else t.text_dim))
        name = painter.fontMetrics().elidedText(
            column.name, Qt.TextElideMode.ElideRight, name_rect.width()
        )
        painter.drawText(name_rect, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), name)

        type_font = QFont()
        type_font.setPointSize(9)
        painter.setFont(type_font)
        painter.setPen(QColor(KIND_COLORS().get(column.kind.value, t.text_faint)))
        label = column.short_type().lower()
        if is_filtered:
            label = "⏷ " + label
        label = painter.fontMetrics().elidedText(
            label, Qt.TextElideMode.ElideRight, type_rect.width()
        )
        painter.drawText(type_rect, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), label)

        if sort_state is not None:
            descending, priority = sort_state
            painter.setPen(QColor(t.accent))
            arrow_font = QFont()
            arrow_font.setPointSize(10)
            arrow_font.setBold(True)
            painter.setFont(arrow_font)
            arrow_rect = QRect(rect.right() - 20, rect.top(), 16, rect.height())
            painter.drawText(arrow_rect, int(Qt.AlignmentFlag.AlignCenter), "▼" if descending else "▲")
            if priority > 0:
                small = QFont()
                small.setPointSize(7)
                painter.setFont(small)
                painter.setPen(QColor(t.text_faint))
                painter.drawText(
                    QRect(rect.right() - 20, rect.top() + 4, 16, 10),
                    int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop),
                    str(priority + 1),
                )

        if is_filtered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(t.accent))
            painter.drawEllipse(rect.left() + 2, rect.top() + rect.height() // 2 - 2, 4, 4)

        painter.restore()


class DataTableView(QTableView):
    """A read-only grid over a :class:`PagedTableModel`."""

    #: ``(column, op_key, value)`` - the cell context menu asking for a filter.
    filterFromCell = Signal(str, str, object)
    sortToggled = Signal(str, bool)
    columnMenuRequested = Signal(str, QPoint)
    cellSelected = Signal(int, int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._header = DataHeaderView(self)
        self.setHorizontalHeader(self._header)
        self._header.sortToggled.connect(self.sortToggled)
        self._header.menuRequested.connect(self.columnMenuRequested)

        self.setAlternatingRowColors(True)
        self.setShowGrid(True)
        self.setGridStyle(Qt.PenStyle.SolidLine)
        self.setWordWrap(False)
        self.setCornerButtonEnabled(False)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_cell_menu)

        vertical = self.verticalHeader()
        vertical.setDefaultSectionSize(24)
        vertical.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        vertical.setMinimumWidth(56)
        self.setFont(mono_font())

        copy = QAction("Copy", self)
        copy.setShortcut(QKeySequence.StandardKey.Copy)
        copy.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        copy.triggered.connect(self.copy_selection)
        self.addAction(copy)

    # ------------------------------------------------------------------ model

    def data_model(self) -> PagedTableModel | None:
        model = self.model()
        return model if isinstance(model, PagedTableModel) else None

    def setModel(self, model) -> None:  # noqa: N802 - Qt naming
        super().setModel(model)
        selection = self.selectionModel()
        if selection is not None:
            selection.currentChanged.connect(
                lambda cur, _prev: self.cellSelected.emit(cur.row(), cur.column())
                if cur.isValid()
                else None
            )
        self.reset_column_widths()

    def refresh_header_state(self) -> None:
        model = self.data_model()
        if model is None or model.spec is None:
            return
        spec = model.spec
        filtered = {c.column for c in spec.filters.conditions() if c.enabled}
        sorted_ = {}
        for i, key in enumerate(spec.order_by):
            sorted_[key.column] = (key.descending, i)
        self._header.set_state(filtered, sorted_)

    def reset_column_widths(self) -> None:
        model = self.data_model()
        if model is None:
            return
        for i in range(model.columnCount()):
            self.setColumnWidth(i, DEFAULT_COLUMN_WIDTH)

    def autosize_columns(self, sample_rows: int = 120) -> None:
        """Size columns to the rows currently in cache - never scans the dataset."""
        model = self.data_model()
        if model is None or model.columnCount() == 0:
            return
        first_visible = self.rowAt(0)
        start = max(0, first_visible if first_visible >= 0 else 0)
        rows = model.loaded_rows(start, sample_rows)
        if not rows:
            # No page cached yet - sizing on headers alone would lock in columns
            # too narrow for their values. Leave the defaults and try again once
            # data lands.
            return
        # Measure with the exact fonts that get painted. self.fontMetrics() is
        # not it: the application stylesheet sets a font-size on QWidget, which
        # overrides setFont(), while cells are drawn with the model's FontRole
        # and headers with the font paintSection() builds. Measuring the wrong
        # one silently sizes every column too narrow.
        metrics = QFontMetrics(mono_font())
        header_font = QFont()
        header_font.setPointSize(11)
        header_font.setBold(True)
        header_metrics = QFontMetrics(header_font)

        for col in range(model.columnCount()):
            column = model.result_schema[col] if col < len(model.result_schema) else None
            width = header_metrics.horizontalAdvance(column.name if column else "") + 40
            for row in rows[:sample_rows]:
                if col < len(row):
                    text = format_value(row[col], column)
                    width = max(width, metrics.horizontalAdvance(text) + 30)
                    if width >= MAX_AUTOSIZE_WIDTH:
                        break
            self.setColumnWidth(col, max(MIN_COLUMN_WIDTH, min(width, MAX_AUTOSIZE_WIDTH)))

    # -------------------------------------------------------------- clipboard

    def selected_cells(self) -> list[tuple[int, int]]:
        return sorted((i.row(), i.column()) for i in self.selectedIndexes())

    def copy_selection(self) -> None:
        model = self.data_model()
        cells = self.selected_cells()
        if model is None or not cells:
            return
        rows: dict[int, dict[int, str]] = {}
        for row, col in cells:
            column = model.result_schema[col] if col < len(model.result_schema) else None
            rows.setdefault(row, {})[col] = format_value(model.raw_value(row, col), column)
        columns = sorted({c for _, c in cells})
        lines = []
        if len(columns) > 1 or len(rows) > 1:
            lines.append("\t".join(model.result_schema[c].name for c in columns))
        for row in sorted(rows):
            lines.append("\t".join(rows[row].get(c, "") for c in columns))
        QGuiApplication.clipboard().setText("\n".join(lines))

    def copy_current_cell(self) -> None:
        index = self.currentIndex()
        model = self.data_model()
        if model is None or not index.isValid():
            return
        QGuiApplication.clipboard().setText(format_full(model.raw_value(index.row(), index.column())))

    def copy_row_json(self) -> None:
        import json

        index = self.currentIndex()
        model = self.data_model()
        if model is None or not index.isValid():
            return
        row = model.raw_row(index.row())
        if row is None:
            return
        QGuiApplication.clipboard().setText(json.dumps(row, default=str, indent=2))

    # ------------------------------------------------------------- cell menu

    def _show_cell_menu(self, pos: QPoint) -> None:
        index = self.indexAt(pos)
        model = self.data_model()
        if model is None or not index.isValid():
            return
        column = model.result_schema[index.column()]
        value: Any = model.raw_value(index.row(), index.column())
        shown = format_value(value, column)
        if len(shown) > 40:
            shown = shown[:39] + "…"

        menu = QMenu(self)
        menu.addAction("Copy cell", self.copy_current_cell)
        menu.addAction("Copy selection", self.copy_selection)
        menu.addAction("Copy row as JSON", self.copy_row_json)
        menu.addSeparator()

        if column.kind not in (ColumnKind.NESTED, ColumnKind.BINARY):
            if value is None:
                menu.addAction(
                    f"Keep rows where {column.name} is null",
                    lambda: self.filterFromCell.emit(column.name, "is_null", None),
                )
                menu.addAction(
                    f"Exclude rows where {column.name} is null",
                    lambda: self.filterFromCell.emit(column.name, "not_null", None),
                )
            else:
                menu.addAction(
                    f"Keep  {column.name} = {shown}",
                    lambda: self.filterFromCell.emit(column.name, "eq", value),
                )
                menu.addAction(
                    f"Exclude  {column.name} = {shown}",
                    lambda: self.filterFromCell.emit(column.name, "ne", value),
                )
                if column.kind in (ColumnKind.NUMERIC, ColumnKind.TEMPORAL):
                    menu.addAction(
                        f"Keep  {column.name} ≥ {shown}",
                        lambda: self.filterFromCell.emit(column.name, "ge", value),
                    )
                    menu.addAction(
                        f"Keep  {column.name} ≤ {shown}",
                        lambda: self.filterFromCell.emit(column.name, "le", value),
                    )
                elif column.kind is ColumnKind.TEXT:
                    menu.addAction(
                        f"Keep  {column.name} contains {shown}",
                        lambda: self.filterFromCell.emit(column.name, "contains", value),
                    )

        if column.is_sortable:
            menu.addSeparator()
            menu.addAction(
                f"Sort by {column.name}", lambda: self.sortToggled.emit(column.name, False)
            )
        menu.exec(self.viewport().mapToGlobal(pos))
