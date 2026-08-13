"""Stacked mode: N sources as one table, plus how a metric moves across them.

This is the "load eight monthly files and look at the trend" view. The sources
are stacked with ``UNION ALL BY NAME`` and tagged with a ``__source`` column,
so the grid below behaves exactly like any other browse tab - filters, sorting,
profiling and export all work - while the chart above shows one aggregate per
source. Filters applied to the grid also narrow the chart, so you can ask
"how did average price move across these files, for the West region only?"
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..core.combine import (
    AGGREGATIONS,
    COLUMN_REQUIRED,
    NUMERIC_ONLY,
    ORDER_COLUMN,
    SOURCE_COLUMN,
    stack_sql,
    trend_sql,
)
from ..core.engine import Engine
from ..core.filters import Condition, Op
from ..core.query import from_sql
from ..core.schema import Column, ColumnKind, Schema
from ..core.sources import Source
from .async_query import QueryRunner
from .charts import TrendChart
from .dataset_tab import DatasetTab
from .view_tab import ViewTab
from .widgets import section_label

__all__ = ["StackedTab"]

_MAX_SPLIT_SERIES = 6


class StackedTab(ViewTab):
    """Several sources unioned, with a per-source trend above the grid."""

    kind = "stacked"

    openInConsole = Signal(str)
    #: The embedded grid re-ran; the main window re-profiles from this.
    viewRefreshed = Signal()

    def __init__(
        self,
        *,
        engine: Engine,
        data_runner: QueryRunner,
        aux_runner: QueryRunner,
        sources: list[Source],
        title: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(title or f"Stack of {len(sources)}", parent)
        self._engine = engine
        self._aux_runner = aux_runner
        self._sources = list(sources)
        self._schema = Schema()

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._splitter = QSplitter(Qt.Orientation.Vertical)
        self._splitter.setChildrenCollapsible(False)
        root.addWidget(self._splitter, 1)

        self._splitter.addWidget(self._build_chart_panel())

        stacked = stack_sql(self._sources)
        self._schema = engine.schema_of_sql(stacked)
        self.dataset = DatasetTab(
            engine=engine,
            data_runner=data_runner,
            aux_runner=aux_runner,
            base=from_sql(stacked, "stacked"),
            schema=self._schema,
            title=self._title,
            sources=[s.name for s in self._sources],
        )
        # __source_index only exists to keep sources in order; it is noise in
        # the grid, so hide it while leaving it available for sorting.
        self.dataset.spec.columns = [
            c.name for c in self._schema if c.name != ORDER_COLUMN
        ]
        self.dataset.refresh()
        self.dataset.statusChanged.connect(self.statusChanged)
        self.dataset.inspectColumn.connect(self.inspectColumn)
        self.dataset.inspectRow.connect(self.inspectRow)
        self.dataset.busyChanged.connect(self.busyChanged)
        self.dataset.viewRefreshed.connect(self.viewRefreshed)
        self.dataset.openInConsole.connect(self.openInConsole)
        self.dataset.filter_bar.changed.connect(self._refresh_trend)
        self._splitter.addWidget(self.dataset)
        self._splitter.setSizes([260, 520])

        aux_runner.resultReady.connect(self._on_aux_result)

        self._populate_columns()
        self._refresh_sources_list()
        self._refresh_trend()

    # ----------------------------------------------------------------- chrome

    def _build_chart_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(8)

        controls = QHBoxLayout()
        controls.setSpacing(6)

        controls.addWidget(section_label("METRIC"))
        self._agg = QComboBox()
        for key, label, _ in AGGREGATIONS:
            self._agg.addItem(label, key)
        self._agg.setCurrentIndex(0)
        self._agg.currentIndexChanged.connect(self._on_agg_changed)
        controls.addWidget(self._agg)

        self._of_label = QLabel("of")
        self._of_label.setProperty("role", "dim")
        controls.addWidget(self._of_label)

        self._column = QComboBox()
        self._column.setMinimumWidth(160)
        self._column.currentIndexChanged.connect(self._refresh_trend)
        controls.addWidget(self._column)

        controls.addWidget(section_label("SPLIT BY"))
        self._split = QComboBox()
        self._split.setMinimumWidth(140)
        self._split.currentIndexChanged.connect(self._refresh_trend)
        controls.addWidget(self._split)

        controls.addStretch(1)
        self._trend_status = QLabel("")
        self._trend_status.setProperty("role", "faint")
        controls.addWidget(self._trend_status)
        layout.addLayout(controls)

        body = QHBoxLayout()
        body.setSpacing(10)

        order_panel = QWidget()
        order_layout = QVBoxLayout(order_panel)
        order_layout.setContentsMargins(0, 0, 0, 0)
        order_layout.setSpacing(4)
        order_layout.addWidget(section_label("ORDER"))
        self._order_list = QListWidget()
        self._order_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self._order_list.setFixedWidth(170)
        self._order_list.setToolTip("Drag to change the order sources appear in")
        self._order_list.model().rowsMoved.connect(self._on_reordered)
        order_layout.addWidget(self._order_list, 1)
        body.addWidget(order_panel)

        self.chart = TrendChart()
        self.chart.pointSelected.connect(self._on_point_selected)
        body.addWidget(self.chart, 1)

        layout.addLayout(body, 1)

        rule = QFrame()
        rule.setProperty("role", "rule")
        rule.setFixedHeight(1)
        layout.addWidget(rule)
        return panel

    def _populate_columns(self) -> None:
        self._column.blockSignals(True)
        self._split.blockSignals(True)
        self._column.clear()
        self._split.clear()
        self._split.addItem("nothing", None)

        for column in self._schema:
            if column.name in (SOURCE_COLUMN, ORDER_COLUMN):
                continue
            self._column.addItem(column.name, column.name)
            if column.kind in (ColumnKind.TEXT, ColumnKind.BOOLEAN) or (
                column.kind is ColumnKind.NUMERIC and column.name.lower().endswith("id") is False
            ):
                self._split.addItem(column.name, column.name)

        numeric = [c.name for c in self._schema if c.kind is ColumnKind.NUMERIC]
        if numeric:
            index = self._column.findData(numeric[0])
            if index >= 0:
                self._column.setCurrentIndex(index)
        self._column.blockSignals(False)
        self._split.blockSignals(False)
        self._on_agg_changed()

    def _refresh_sources_list(self) -> None:
        self._order_list.blockSignals(True)
        self._order_list.clear()
        for source in self._sources:
            item = QListWidgetItem(source.name)
            item.setData(Qt.ItemDataRole.UserRole, source.name)
            item.setToolTip(source.spec)
            self._order_list.addItem(item)
        self._order_list.blockSignals(False)

    # ---------------------------------------------------------------- actions

    def _current_agg(self) -> str:
        return self._agg.currentData() or "count"

    def _on_agg_changed(self) -> None:
        agg = self._current_agg()
        needs_column = agg in COLUMN_REQUIRED
        self._column.setVisible(needs_column)
        self._of_label.setVisible(needs_column)

        if agg in NUMERIC_ONLY:
            self._restrict_columns(numeric_only=True)
        else:
            self._restrict_columns(numeric_only=False)
        self._refresh_trend()

    def _restrict_columns(self, *, numeric_only: bool) -> None:
        current = self._column.currentData()
        self._column.blockSignals(True)
        self._column.clear()
        for column in self._schema:
            if column.name in (SOURCE_COLUMN, ORDER_COLUMN):
                continue
            if numeric_only and column.kind is not ColumnKind.NUMERIC:
                continue
            self._column.addItem(column.name, column.name)
        index = self._column.findData(current)
        self._column.setCurrentIndex(index if index >= 0 else 0)
        self._column.blockSignals(False)

    def _on_reordered(self, *_args: Any) -> None:
        order = [
            self._order_list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(self._order_list.count())
        ]
        by_name = {s.name: s for s in self._sources}
        self._sources = [by_name[name] for name in order if name in by_name]
        stacked = stack_sql(self._sources)
        self.dataset.spec.base = from_sql(stacked, "stacked")
        self.dataset.refresh()
        self._refresh_trend()

    def _on_point_selected(self, label: str) -> None:
        self.dataset.filter_bar.add_condition(
            Condition(column=SOURCE_COLUMN, op=Op.EQ, values=[label])
        )

    def _refresh_trend(self) -> None:
        agg = self._current_agg()
        column = self._column.currentData() if agg in COLUMN_REQUIRED else None
        if agg in COLUMN_REQUIRED and not column:
            self.chart.set_data([], {}, "")
            return

        split = self._split.currentData()
        spec = self.dataset.spec
        where = spec.where_sql(self._schema)
        sql = trend_sql(
            spec.base,
            agg=agg,
            column=column,
            where=where,
            split_by=split,
        )
        label = dict((k, v) for k, v, _ in AGGREGATIONS).get(agg, agg)
        title = f"{label}" + (f" of {column}" if column else "")
        if where:
            title += "  (filtered)"
        self._trend_status.setText("computing…")
        self._aux_runner.submit(
            f"trend:{id(self)}",
            lambda engine, s=sql, ti=title: ("trend", ti, engine.fetch(s)),
        )

    def _on_aux_result(self, _job_id: int, key: str, payload: Any) -> None:
        if not key.endswith(f":{id(self)}") or not isinstance(payload, tuple):
            return
        if payload[0] != "trend":
            return
        _, title, result = payload
        rows = result.table.to_pylist()
        self._trend_status.setText("")
        if not rows:
            self.chart.set_data([], {}, title)
            return

        labels: list[str] = []
        for row in rows:
            label = str(row["label"])
            if label not in labels:
                labels.append(label)

        if "series" in result.table.column_names:
            names: list[str] = []
            for row in rows:
                name = "∅ null" if row["series"] is None else str(row["series"])
                if name not in names:
                    names.append(name)
            names = names[:_MAX_SPLIT_SERIES]
            series = {name: [None] * len(labels) for name in names}
            for row in rows:
                name = "∅ null" if row["series"] is None else str(row["series"])
                if name in series:
                    series[name][labels.index(str(row["label"]))] = _as_float(row["value"])
            if len(names) < len({str(r["series"]) for r in rows}):
                title += f"  (top {len(names)} series)"
        else:
            values: list[float | None] = [None] * len(labels)
            for row in rows:
                values[labels.index(str(row["label"]))] = _as_float(row["value"])
            series = {"value": values}

        self.chart.set_data(labels, series, title)

    # ------------------------------------------------------------------ state

    def source_names(self) -> list[str]:
        return [s.name for s in self._sources]

    def current_schema(self) -> Schema:
        return self.dataset.current_schema()

    def current_column(self) -> Column | None:
        return self.dataset.current_column()

    def profile_base(self) -> str | None:
        return self.dataset.profile_base()

    def apply_inspector_filter(self, column: str, op_key: str, a: Any, b: Any) -> None:
        self.dataset.apply_inspector_filter(column, op_key, a, b)

    def refresh(self) -> None:
        self.dataset.refresh()
        self._refresh_trend()

    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        data["spec"] = self.dataset.spec.to_dict()
        data["agg"] = self._current_agg()
        data["column"] = self._column.currentData()
        data["split"] = self._split.currentData()
        data["order"] = self.source_names()
        return data

    def apply_state(self, data: dict[str, Any]) -> None:
        if "spec" in data:
            self.dataset.apply_state({"spec": data["spec"]})
        index = self._agg.findData(data.get("agg"))
        if index >= 0:
            self._agg.setCurrentIndex(index)
        index = self._column.findData(data.get("column"))
        if index >= 0:
            self._column.setCurrentIndex(index)
        index = self._split.findData(data.get("split"))
        if index >= 0:
            self._split.setCurrentIndex(index)
        self._refresh_trend()

    def teardown(self) -> None:
        self._aux_runner.cancel_key(f"trend:{id(self)}")
        self.dataset.teardown()


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
