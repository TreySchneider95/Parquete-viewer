"""The standard browse tab: filters on top, virtualised grid below.

One of these backs a single source, and one also backs the grid half of
stacked mode - the tab only ever knows about a FROM expression and a schema,
so a union of eight files behaves exactly like one file.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core.engine import Engine
from ..core.filters import Condition, Op
from ..core.formatting import human_count, human_ms
from ..core.query import QuerySpec, SortKey
from ..core.schema import Column, ColumnKind, Schema
from ..core.sql import quote_ident
from .async_query import QueryRunner
from .filter_panel import FilterBar
from .table_model import PagedTableModel
from .table_view import DataTableView
from .view_tab import ViewTab

__all__ = ["DatasetTab", "ColumnChooser"]

_CELL_OPS = {
    "eq": Op.EQ,
    "ne": Op.NE,
    "ge": Op.GE,
    "le": Op.LE,
    "contains": Op.CONTAINS,
    "is_null": Op.IS_NULL,
    "not_null": Op.NOT_NULL,
    "between": Op.BETWEEN,
}


class ColumnChooser(QDialog):
    """Show/hide and reorder columns - essential once a table is 300 wide."""

    def __init__(self, schema: Schema, visible: list[str] | None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Columns")
        self.resize(320, 460)
        self._schema = schema

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        self._search = QLineEdit()
        self._search.setPlaceholderText("Find a column…")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._filter)
        layout.addWidget(self._search)

        self._list = QListWidget()
        self._list.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        self._list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        layout.addWidget(self._list, 1)

        shown = set(visible) if visible is not None else {c.name for c in schema}
        ordered = list(visible or []) + [c.name for c in schema if c.name not in shown]
        for name in ordered:
            column = schema.get(name)
            if column is None:
                continue
            item = QListWidgetItem(f"{column.name}")
            item.setData(Qt.ItemDataRole.UserRole, column.name)
            item.setToolTip(column.type)
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsDragEnabled
            )
            item.setCheckState(
                Qt.CheckState.Checked if name in shown else Qt.CheckState.Unchecked
            )
            self._list.addItem(item)

        buttons = QHBoxLayout()
        all_button = QPushButton("Show all")
        all_button.setProperty("flat", "true")
        all_button.clicked.connect(lambda: self._set_all(True))
        buttons.addWidget(all_button)
        none_button = QPushButton("Hide all")
        none_button.setProperty("flat", "true")
        none_button.clicked.connect(lambda: self._set_all(False))
        buttons.addWidget(none_button)
        buttons.addStretch(1)
        ok = QPushButton("Apply")
        ok.setProperty("accent", "true")
        ok.clicked.connect(self.accept)
        buttons.addWidget(ok)
        layout.addLayout(buttons)

        hint = QLabel("Drag to reorder.")
        hint.setProperty("role", "faint")
        layout.addWidget(hint)

    def _filter(self, text: str) -> None:
        needle = text.strip().lower()
        for i in range(self._list.count()):
            item = self._list.item(i)
            item.setHidden(bool(needle) and needle not in item.text().lower())

    def _set_all(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self._list.count()):
            item = self._list.item(i)
            if not item.isHidden():
                item.setCheckState(state)

    def selected_columns(self) -> list[str]:
        return [
            self._list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(self._list.count())
            if self._list.item(i).checkState() == Qt.CheckState.Checked
        ]


class DatasetTab(ViewTab):
    """Filters, a grid, and the status of the query behind them."""

    kind = "dataset"

    #: Emitted with SQL the user asked to open in the console.
    openInConsole = Signal(str)
    #: The view re-ran; anything derived from it (profiles, charts) is stale.
    viewRefreshed = Signal()

    def __init__(
        self,
        *,
        engine: Engine,
        data_runner: QueryRunner,
        aux_runner: QueryRunner,
        base: str,
        schema: Schema,
        title: str,
        sources: list[str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(title, parent)
        self._engine = engine
        self._data_runner = data_runner
        self._aux_runner = aux_runner
        self._sources = sources
        self._base_schema = schema
        self._spec = QuerySpec(base=base)
        self._value_callbacks: dict[str, Callable[[list[Any]], None]] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.filter_bar = FilterBar()
        self.filter_bar.set_schema(schema)
        self.filter_bar.set_group(self._spec.filters)
        self.filter_bar.set_value_provider(self._provide_values)
        self.filter_bar.changed.connect(self._on_filters_changed)
        root.addWidget(self.filter_bar)

        rule = QFrame()
        rule.setProperty("role", "rule")
        rule.setFixedHeight(1)
        root.addWidget(rule)

        self._splitter = QSplitter(Qt.Orientation.Vertical)
        self._splitter.setChildrenCollapsible(False)
        root.addWidget(self._splitter, 1)

        self.model = PagedTableModel(data_runner, self)
        self.table = DataTableView()
        self.table.setModel(self.model)
        self.table.sortToggled.connect(self._on_sort)
        self.table.filterFromCell.connect(self.add_cell_filter)
        self.table.columnMenuRequested.connect(self._show_column_menu)
        self.table.cellSelected.connect(self._on_cell_selected)
        self._splitter.addWidget(self.table)

        self._sql_panel = self._build_sql_panel()
        self._sql_panel.setVisible(False)
        self._splitter.addWidget(self._sql_panel)
        self._splitter.setStretchFactor(0, 1)

        root.addWidget(self._build_status_bar())

        self.model.countChanged.connect(self._on_count)
        self.model.errorRaised.connect(self._on_error)
        self.model.queryTimed.connect(self._on_timed)
        self.model.loadingChanged.connect(self._on_loading)
        self.model.schemaChanged.connect(lambda: self.table.refresh_header_state())

        self._autosize_timer = QTimer(self)
        self._autosize_timer.setSingleShot(True)
        self._autosize_timer.setInterval(120)
        self._autosize_timer.timeout.connect(lambda: self.table.autosize_columns())

        aux_runner.resultReady.connect(self._on_aux_result)

        self.model.set_query(self._spec, schema)
        self.table.refresh_header_state()
        self._autosize_timer.start()

    # ------------------------------------------------------------------ chrome

    def _build_status_bar(self) -> QWidget:
        bar = QWidget()
        bar.setFixedHeight(30)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(10, 0, 8, 0)
        layout.setSpacing(10)

        self._rows_label = QLabel("—")
        self._rows_label.setProperty("role", "dim")
        layout.addWidget(self._rows_label)

        self._timing_label = QLabel("")
        self._timing_label.setProperty("role", "faint")
        layout.addWidget(self._timing_label)

        self._error_label = QLabel("")
        self._error_label.setProperty("role", "error")
        self._error_label.setWordWrap(False)
        layout.addWidget(self._error_label, 1)
        layout.addStretch(0)

        columns_button = QToolButton()
        columns_button.setText("Columns")
        columns_button.clicked.connect(self.choose_columns)
        layout.addWidget(columns_button)

        fit_button = QToolButton()
        fit_button.setText("Fit")
        fit_button.setToolTip("Size columns to the rows on screen")
        fit_button.clicked.connect(lambda: self.table.autosize_columns())
        layout.addWidget(fit_button)

        export_button = QToolButton()
        export_button.setText("Export ▾")
        export_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        export_menu = QMenu(export_button)
        export_menu.addAction("Export view as Parquet…", lambda: self.export("parquet"))
        export_menu.addAction("Export view as CSV…", lambda: self.export("csv"))
        export_menu.addAction("Export view as JSON…", lambda: self.export("json"))
        export_menu.addSeparator()
        export_menu.addAction("Copy SQL", self.copy_sql)
        export_button.setMenu(export_menu)
        layout.addWidget(export_button)

        self._sql_button = QToolButton()
        self._sql_button.setText("SQL")
        self._sql_button.setCheckable(True)
        self._sql_button.toggled.connect(self._toggle_sql_panel)
        layout.addWidget(self._sql_button)

        return bar

    def _build_sql_panel(self) -> QWidget:
        panel = QFrame()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        head = QHBoxLayout()
        title = QLabel("GENERATED SQL")
        title.setProperty("role", "heading")
        head.addWidget(title)
        head.addStretch(1)
        copy = QPushButton("Copy")
        copy.setProperty("flat", "true")
        copy.clicked.connect(self.copy_sql)
        head.addWidget(copy)
        open_console = QPushButton("Open in console")
        open_console.setProperty("flat", "true")
        open_console.clicked.connect(lambda: self.openInConsole.emit(self.current_sql()))
        head.addWidget(open_console)
        layout.addLayout(head)

        self._sql_view = QPlainTextEdit()
        self._sql_view.setReadOnly(True)
        self._sql_view.setMaximumHeight(140)
        self._sql_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        layout.addWidget(self._sql_view)

        extra = QHBoxLayout()
        label = QLabel("AND")
        label.setProperty("role", "dim")
        extra.addWidget(label)
        self._raw_where = QLineEdit()
        self._raw_where.setPlaceholderText(
            "extra SQL predicate, e.g.  quantity * unit_price > 500"
        )
        self._raw_where.returnPressed.connect(self._apply_raw_where)
        extra.addWidget(self._raw_where, 1)
        apply_button = QPushButton("Apply")
        apply_button.clicked.connect(self._apply_raw_where)
        extra.addWidget(apply_button)
        layout.addLayout(extra)
        return panel

    # ------------------------------------------------------------------- state

    @property
    def spec(self) -> QuerySpec:
        return self._spec

    def source_names(self) -> list[str]:
        return list(self._sources)

    def current_schema(self) -> Schema:
        return self.model.result_schema

    def current_column(self) -> Column | None:
        index = self.table.currentIndex()
        schema = self.model.result_schema
        if index.isValid() and index.column() < len(schema):
            return schema[index.column()]
        return None

    def current_sql(self) -> str:
        return self._spec.to_sql(self._base_schema)

    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        data["spec"] = self._spec.to_dict()
        return data

    def apply_state(self, data: dict[str, Any]) -> None:
        spec = QuerySpec.from_dict(data["spec"])
        spec.base = self._spec.base  # the base is rebuilt from live sources
        self._spec = spec
        self.filter_bar.set_group(spec.filters)
        self.filter_bar.set_search_text(spec.search)
        self._raw_where.setText(spec.raw_where)
        self.refresh()

    # ---------------------------------------------------------------- refresh

    def refresh(self) -> None:
        self._spec.search = self.filter_bar.search_text()
        self.model.set_query(self._spec, self._base_schema)
        self.table.refresh_header_state()
        self._sql_view.setPlainText(self.current_sql())
        self._autosize_timer.start()
        self.viewRefreshed.emit()

    def _on_filters_changed(self) -> None:
        self.refresh()
        self.set_title(self._title)

    def _on_sort(self, column: str, additive: bool) -> None:
        self._spec.toggle_sort(column, additive)
        self.refresh()

    def _apply_raw_where(self) -> None:
        self._spec.raw_where = self._raw_where.text()
        self.refresh()

    def _toggle_sql_panel(self, shown: bool) -> None:
        self._sql_panel.setVisible(shown)
        if shown:
            self._sql_view.setPlainText(self.current_sql())

    # ---------------------------------------------------------------- filters

    def add_cell_filter(self, column: str, op_key: str, value: Any) -> None:
        op = _CELL_OPS.get(op_key, Op.EQ)
        values: list[Any] = [] if op in (Op.IS_NULL, Op.NOT_NULL) else [value]
        self.filter_bar.add_condition(Condition(column=column, op=op, values=values))

    def add_range_filter(self, column: str, lo: Any, hi: Any) -> None:
        column_meta = self._base_schema.get(column)
        if column_meta is not None and column_meta.kind is ColumnKind.NUMERIC:
            if isinstance(lo, float) and lo.is_integer() and isinstance(hi, float):
                lo, hi = int(lo), int(hi)
        self.filter_bar.add_condition(Condition(column=column, op=Op.BETWEEN, values=[lo, hi]))

    def apply_inspector_filter(self, column: str, op_key: str, a: Any, b: Any) -> None:
        if op_key == "between":
            self.add_range_filter(column, a, b)
        else:
            self.add_cell_filter(column, op_key, a)

    def choose_columns(self) -> None:
        dialog = ColumnChooser(self._base_schema, self._spec.columns, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        chosen = dialog.selected_columns()
        all_names = self._base_schema.names
        self._spec.columns = None if chosen == all_names else chosen
        self.refresh()
        self.table.reset_column_widths()
        self._autosize_timer.start()

    def _show_column_menu(self, column_name: str, position) -> None:
        column = self._base_schema.get(column_name) or self.model.result_schema.get(column_name)
        if column is None:
            return
        menu = QMenu(self)
        if column.is_sortable:
            menu.addAction("Sort ascending", lambda: self._sort_direction(column_name, False))
            menu.addAction("Sort descending", lambda: self._sort_direction(column_name, True))
            if self._spec.sort_state(column_name) is not None:
                menu.addAction("Clear sort", lambda: self._clear_sort(column_name))
            menu.addSeparator()
        menu.addAction("Inspect column", lambda: self.inspectColumn.emit(column))
        menu.addAction(
            "Add filter…",
            lambda: self.filter_bar.add_condition(
                Condition(column=column_name, op=Op.NOT_NULL), edit=True
            ),
        )
        existing = [c for c in self._spec.filters.conditions() if c.column == column_name]
        if existing:
            menu.addAction(
                "Remove filters on this column", lambda: self._clear_column_filters(column_name)
            )
        menu.addSeparator()
        menu.addAction("Hide column", lambda: self._hide_column(column_name))
        menu.addAction("Show only this column", lambda: self._only_column(column_name))
        menu.addAction("Show all columns", self._show_all_columns)
        menu.exec(position)

    def _sort_direction(self, column: str, descending: bool) -> None:
        self._spec.order_by = [SortKey(column, descending=descending)]
        self.refresh()

    def _clear_sort(self, column: str) -> None:
        self._spec.order_by = [k for k in self._spec.order_by if k.column != column]
        self.refresh()

    def _clear_column_filters(self, column: str) -> None:
        group = self._spec.filters
        group.children = [
            c for c in group.children if not (isinstance(c, Condition) and c.column == column)
        ]
        self.filter_bar.set_group(group)
        self.refresh()

    def _visible_columns(self) -> list[str]:
        return list(self._spec.columns) if self._spec.columns is not None else self._base_schema.names

    def _hide_column(self, column: str) -> None:
        columns = [c for c in self._visible_columns() if c != column]
        self._spec.columns = columns
        self.refresh()

    def _only_column(self, column: str) -> None:
        self._spec.columns = [column]
        self.refresh()

    def _show_all_columns(self) -> None:
        self._spec.columns = None
        self.refresh()
        self._autosize_timer.start()

    # -------------------------------------------------------------- inspector

    def _on_cell_selected(self, row: int, col: int) -> None:
        schema = self.model.result_schema
        if 0 <= col < len(schema):
            self.inspectColumn.emit(schema[col])
        self.inspectRow.emit(self.model.raw_row(row), schema)

    def profile_base(self) -> str:
        """The relation profiles should describe - exactly the rows on screen."""
        return self._spec.filtered_base(self._base_schema)

    def _provide_values(self, column: str, callback: Callable[[list[Any]], None]) -> None:
        """Distinct values for the filter editor's checklist."""
        self._value_callbacks[column] = callback
        base = self._spec.base
        sql = (
            f"SELECT {quote_ident(column)} AS v, count(*) AS n FROM {base} "
            f"GROUP BY 1 ORDER BY n DESC LIMIT 300"
        )
        self._aux_runner.submit(
            f"values:{id(self)}",
            lambda engine, s=sql, c=column: ("values", c, engine.fetch(s)),
        )

    def _on_aux_result(self, _job_id: int, key: str, payload: Any) -> None:
        if not key.endswith(f":{id(self)}") or not isinstance(payload, tuple):
            return
        if payload[0] == "values":
            _, column, result = payload
            callback = self._value_callbacks.pop(column, None)
            if callback is not None:
                callback([row["v"] for row in result.table.to_pylist()])

    # ------------------------------------------------------------------ status

    def _on_count(self, rows: int, exact: bool) -> None:
        total = human_count(rows)
        prefix = "" if exact else "≥ "
        suffix = " (filtered)" if self._spec.is_filtered() else ""
        self._rows_label.setText(f"{prefix}{total} rows{suffix}")
        self._error_label.setText("")
        self.statusChanged.emit(f"{prefix}{rows:,} rows{suffix}")
        self.titleChanged.emit(self._title)

    def _on_timed(self, elapsed_ms: float) -> None:
        self._timing_label.setText(human_ms(elapsed_ms))

    def _on_error(self, message: str) -> None:
        self._error_label.setText(f"⚠ {message}")
        self._error_label.setToolTip(message)
        self.statusChanged.emit(message)

    def _on_loading(self, busy: bool) -> None:
        self.busyChanged.emit(busy)
        if not busy:
            self._autosize_timer.start()

    # ------------------------------------------------------------------ export

    def copy_sql(self) -> None:
        QGuiApplication.clipboard().setText(self.current_sql())
        self.statusChanged.emit("SQL copied to clipboard")

    def export(self, fmt: str) -> None:
        suffix = {"parquet": ".parquet", "csv": ".csv", "json": ".json"}[fmt]
        default = f"{self._title.replace(' ', '_')}{suffix}"
        path, _ = QFileDialog.getSaveFileName(
            self, f"Export as {fmt.upper()}", default, f"{fmt.upper()} (*{suffix})"
        )
        if not path:
            return
        sql = self.current_sql()

        def run(engine: Engine, s=sql, p=path, f=fmt):
            engine.export(s, p, f)
            return ("export", p)

        self._aux_runner.submit(f"export:{id(self)}", run)
        self.statusChanged.emit(f"Exporting to {path}…")

    def teardown(self) -> None:
        self._aux_runner.cancel_key(f"values:{id(self)}")
        self._aux_runner.cancel_key(f"export:{id(self)}")
