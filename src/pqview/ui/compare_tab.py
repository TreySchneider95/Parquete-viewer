"""Compare mode: two datasets, side by side and row by row.

The summary answers "what changed at all?" - schema differences and per-column
statistics. The rows view answers "which records changed, and in which
fields?" by joining the two sides on keys you choose and labelling every row
added / removed / changed / same. The join runs in DuckDB, so comparing two
files larger than memory is unremarkable.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.diff import (
    STATUS_COLUMN,
    DiffStatus,
    diff_summary_sql,
    duplicate_key_count,
    row_diff_sql,
    schema_diff,
    stat_comparison,
    suggest_keys,
)
from ..core.engine import Engine
from ..core.formatting import human_count
from ..core.query import QuerySpec, SortKey, from_source, from_sql
from ..core.schema import Column, Schema
from ..core.sources import Source
from .async_query import QueryRunner
from .table_model import PagedTableModel
from .table_view import DataTableView
from .theme import theme
from .view_tab import ViewTab
from .widgets import MultiSelectButton, StatStrip, section_label

__all__ = ["CompareTab"]

_STAT_KEYS = [
    ("count", "rows"),
    ("null_percentage", "null %"),
    ("approx_unique", "distinct"),
    ("min", "min"),
    ("max", "max"),
    ("avg", "mean"),
]


class CompareTab(ViewTab):
    """Two sources, compared."""

    kind = "compare"

    def __init__(
        self,
        *,
        engine: Engine,
        data_runner: QueryRunner,
        aux_runner: QueryRunner,
        left: Source,
        right: Source,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(f"{left.name} ⇄ {right.name}", parent)
        self._engine = engine
        self._data_runner = data_runner
        self._aux_runner = aux_runner
        self._left = left
        self._right = right
        self._keys: list[str] = []
        self._compare_columns: list[str] = []
        self._diff_schema = Schema()
        self._last_diff_sql: str | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_controls())

        rule = QFrame()
        rule.setProperty("role", "rule")
        rule.setFixedHeight(1)
        root.addWidget(rule)

        self._tabs = QTabWidget()
        self._tabs.addTab(self._build_summary(), "Summary")
        self._tabs.addTab(self._build_rows(), "Rows")
        root.addWidget(self._tabs, 1)

        aux_runner.resultReady.connect(self._on_aux_result)
        aux_runner.errorRaised.connect(self._on_aux_error)

        self._configure_defaults()

    # ----------------------------------------------------------------- chrome

    def _build_controls(self) -> QWidget:
        bar = QWidget()
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(8)

        self._left_label = QLabel(f"◀ {self._left.name}")
        self._left_label.setProperty("role", "dim")
        layout.addWidget(self._left_label)
        layout.addWidget(QLabel("vs"))
        self._right_label = QLabel(f"{self._right.name} ▶")
        self._right_label.setProperty("role", "dim")
        layout.addWidget(self._right_label)

        swap = QLabel("  ")
        layout.addWidget(swap)

        layout.addWidget(section_label("MATCH ON"))
        self._key_button = MultiSelectButton()
        self._key_button.setToolTip("Columns that identify the same record on both sides")
        self._key_button.selectionChanged.connect(self._on_keys_changed)
        layout.addWidget(self._key_button)

        layout.addWidget(section_label("SHOW"))
        self._status_boxes: dict[str, QCheckBox] = {}
        for status, default in (
            (DiffStatus.CHANGED, True),
            (DiffStatus.ADDED, True),
            (DiffStatus.REMOVED, True),
            (DiffStatus.SAME, False),
        ):
            box = QCheckBox(status)
            box.setChecked(default)
            box.toggled.connect(self._refresh_rows)
            self._status_boxes[status] = box
            layout.addWidget(box)

        layout.addStretch(1)

        self._warning = QLabel("")
        self._warning.setProperty("role", "error")
        layout.addWidget(self._warning)
        return bar

    def _build_summary(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(12)

        t = theme()
        self._cards = StatStrip()
        self._cards.add_card("left", f"rows in {self._left.name}")
        self._cards.add_card("right", f"rows in {self._right.name}")
        self._cards.add_card("changed", "changed", accent=t.amber)
        self._cards.add_card("added", "added", accent=t.green)
        self._cards.add_card("removed", "removed", accent=t.red)
        self._cards.add_card("same", "unchanged")
        self._cards.finish()
        layout.addWidget(self._cards)

        layout.addWidget(section_label("SCHEMA"))
        self._schema_summary = QLabel("—")
        self._schema_summary.setWordWrap(True)
        layout.addWidget(self._schema_summary)

        layout.addWidget(section_label("COLUMNS"))
        self._stats_table = QTableWidget(0, 0)
        self._stats_table.setAlternatingRowColors(True)
        self._stats_table.verticalHeader().setVisible(False)
        self._stats_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._stats_table.setMinimumHeight(320)
        layout.addWidget(self._stats_table, 1)

        scroll.setWidget(body)
        return scroll

    def _build_rows(self) -> QWidget:
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.model = PagedTableModel(self._data_runner, self)
        self.table = DataTableView()
        self.table.setModel(self.model)
        self.table.cellSelected.connect(self._on_cell_selected)
        layout.addWidget(self.table, 1)

        status_bar = QWidget()
        status_bar.setFixedHeight(28)
        status_layout = QHBoxLayout(status_bar)
        status_layout.setContentsMargins(10, 0, 10, 0)
        self._rows_label = QLabel("—")
        self._rows_label.setProperty("role", "dim")
        status_layout.addWidget(self._rows_label)
        status_layout.addStretch(1)
        legend = QLabel("green = only on the right · red = only on the left · amber = values differ")
        legend.setProperty("role", "faint")
        status_layout.addWidget(legend)
        layout.addWidget(status_bar)

        self.model.countChanged.connect(self._on_count)
        self.model.errorRaised.connect(
            lambda message: self._rows_label.setText(f"⚠ {message}")
        )
        self.model.loadingChanged.connect(self.busyChanged)
        return host

    # ------------------------------------------------------------ computation

    def _configure_defaults(self) -> None:
        diff = schema_diff(self._left.schema, self._right.schema)
        common = diff.common
        self._key_button.set_options(common, suggest_keys(self._left.schema, self._right.schema))
        self._keys = self._key_button.checked()
        self._compare_columns = [c for c in common if c not in self._keys]

        bits = [diff.summary(self._left.name, self._right.name) + "."]
        if diff.only_left:
            bits.append(
                f"Only in {self._left.name}: " + ", ".join(c.name for c in diff.only_left[:12])
            )
        if diff.only_right:
            bits.append(
                f"Only in {self._right.name}: " + ", ".join(c.name for c in diff.only_right[:12])
            )
        if diff.retyped:
            bits.append(
                "Type changes: "
                + ", ".join(f"{n} ({a} → {b})" for n, a, b in diff.retyped[:8])
            )
        self._schema_summary.setText("\n".join(bits))

        self._refresh_all()

    def _on_keys_changed(self, keys: list[str]) -> None:
        self._keys = keys
        common = schema_diff(self._left.schema, self._right.schema).common
        self._compare_columns = [c for c in common if c not in keys]
        self._refresh_all()

    def _refresh_all(self) -> None:
        left_base = from_source(self._left.name)
        right_base = from_source(self._right.name)

        self._aux_runner.submit(
            f"cmpstats:{id(self)}",
            lambda engine, lb=left_base, rb=right_base: (
                "stats",
                stat_comparison(engine, lb, rb, self._left.schema, self._right.schema),
                engine.scalar(f"SELECT count(*) FROM {lb}"),
                engine.scalar(f"SELECT count(*) FROM {rb}"),
            ),
        )

        if not self._keys:
            self._warning.setText("Pick at least one column to match on")
            self._cards.set_value("changed", "—")
            self._cards.set_value("added", "—")
            self._cards.set_value("removed", "—")
            self._cards.set_value("same", "—")
            return
        self._warning.setText("")

        keys, columns = list(self._keys), list(self._compare_columns)
        summary = diff_summary_sql(left_base, right_base, keys, columns)

        def run(engine: Engine, s=summary, lb=left_base, k=keys):
            counts = {r["status"]: int(r["n"]) for r in engine.fetch(s).table.to_pylist()}
            duplicates = duplicate_key_count(engine, lb, k)
            return ("summary", counts, duplicates)

        self._aux_runner.submit(f"cmpsummary:{id(self)}", run)
        self._refresh_rows()

    def _selected_statuses(self) -> list[str]:
        return [s for s, box in self._status_boxes.items() if box.isChecked()]

    def _refresh_rows(self) -> None:
        if not self._keys:
            return
        statuses = self._selected_statuses() or list(DiffStatus.ALL)
        sql = row_diff_sql(
            from_source(self._left.name),
            from_source(self._right.name),
            self._keys,
            self._compare_columns,
            statuses=statuses,
            left_label=self._left.name,
            right_label=self._right.name,
        )
        self._aux_runner.submit(
            f"cmpschema:{id(self)}",
            lambda engine, s=sql: ("rows", s, engine.schema_of_sql(s)),
        )

    # -------------------------------------------------------------- callbacks

    def _on_aux_result(self, _job_id: int, key: str, payload: Any) -> None:
        if not key.endswith(f":{id(self)}") or not isinstance(payload, tuple):
            return
        kind = payload[0]
        if kind == "stats":
            _, rows, left_count, right_count = payload
            self._cards.set_value("left", human_count(int(left_count or 0)))
            self._cards.set_value("right", human_count(int(right_count or 0)))
            self._fill_stats_table(rows)
        elif kind == "summary":
            _, counts, duplicates = payload
            for status in DiffStatus.ALL:
                self._cards.set_value(status, human_count(counts.get(status, 0)))
            if duplicates:
                self._warning.setText(
                    f"⚠ {duplicates:,} duplicate key values — matched rows may fan out"
                )
            else:
                self._warning.setText("")
        elif kind == "rows":
            _, sql, schema = payload
            self._diff_schema = schema
            self._last_diff_sql = sql
            t = theme()
            self.model.set_tints(
                STATUS_COLUMN,
                {
                    DiffStatus.ADDED: QColor(_tint(t.green)),
                    DiffStatus.REMOVED: QColor(_tint(t.red)),
                    DiffStatus.CHANGED: QColor(_tint(t.amber)),
                },
            )
            # A FULL OUTER JOIN has no inherent row order, so page boundaries
            # would drift as the grid scrolls. Order on the keys.
            spec = QuerySpec(
                base=from_sql(sql, "d"),
                order_by=[SortKey(k) for k in self._keys if k in schema],
            )
            self.model.set_query(spec, schema)
            self.table.autosize_columns()

    def _on_aux_error(self, _job_id: int, key: str, message: str) -> None:
        if key.endswith(f":{id(self)}"):
            self._warning.setText(f"⚠ {message}")

    def _fill_stats_table(self, rows: list) -> None:
        headers = ["column", "type"]
        for _, label in _STAT_KEYS:
            headers.extend([f"{label} ◀", f"{label} ▶"])

        table = self._stats_table
        table.clear()
        table.setColumnCount(len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setRowCount(len(rows))
        t = theme()

        for r, row in enumerate(rows):
            name_item = QTableWidgetItem(row.column)
            if not row.present_left:
                name_item.setForeground(QColor(t.green))
                name_item.setToolTip(f"only in {self._right.name}")
            elif not row.present_right:
                name_item.setForeground(QColor(t.red))
                name_item.setToolTip(f"only in {self._left.name}")
            table.setItem(r, 0, name_item)

            type_text = row.type_left or "—"
            if row.type_left != row.type_right:
                type_text = f"{row.type_left or '—'} → {row.type_right or '—'}"
            type_item = QTableWidgetItem(type_text)
            if row.type_left != row.type_right:
                type_item.setForeground(QColor(t.amber))
            table.setItem(r, 1, type_item)

            col = 2
            for stat_key, _ in _STAT_KEYS:
                differs = row.differs(stat_key)
                for side in ("left", "right"):
                    value = row.value(side, stat_key)
                    item = QTableWidgetItem("—" if value is None else str(value))
                    if differs and row.present_left and row.present_right:
                        item.setForeground(QColor(t.amber))
                    table.setItem(r, col, item)
                    col += 1

        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setStretchLastSection(True)

    def _on_count(self, rows: int, exact: bool) -> None:
        prefix = "" if exact else "≥ "
        shown = ", ".join(self._selected_statuses())
        self._rows_label.setText(f"{prefix}{human_count(rows)} rows  ·  showing {shown}")
        self.statusChanged.emit(f"{prefix}{rows:,} differing rows")

    def _on_cell_selected(self, row: int, col: int) -> None:
        schema = self.model.result_schema
        if 0 <= col < len(schema):
            self.inspectColumn.emit(schema[col])
        self.inspectRow.emit(self.model.raw_row(row), schema)

    # ------------------------------------------------------------------ state

    def source_names(self) -> list[str]:
        return [self._left.name, self._right.name]

    def current_schema(self) -> Schema:
        return self.model.result_schema

    def current_column(self) -> Column | None:
        index = self.table.currentIndex()
        schema = self.model.result_schema
        if index.isValid() and index.column() < len(schema):
            return schema[index.column()]
        return None

    def profile_base(self) -> str | None:
        return from_sql(self._last_diff_sql, "d") if self._last_diff_sql else None

    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        data["keys"] = list(self._keys)
        data["statuses"] = self._selected_statuses()
        return data

    def apply_state(self, data: dict[str, Any]) -> None:
        keys = data.get("keys") or []
        if keys:
            self._key_button.set_checked(keys)
            self._keys = self._key_button.checked()
        for status, box in self._status_boxes.items():
            box.blockSignals(True)
            box.setChecked(status in data.get("statuses", self._selected_statuses()))
            box.blockSignals(False)
        self._refresh_all()

    def refresh(self) -> None:
        self._refresh_all()

    def teardown(self) -> None:
        for key in ("cmpstats", "cmpsummary", "cmpschema"):
            self._aux_runner.cancel_key(f"{key}:{id(self)}")


def _tint(hex_color: str, alpha: int = 46) -> QColor:
    color = QColor(hex_color)
    color.setAlpha(alpha)
    return color
