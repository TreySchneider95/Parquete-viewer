"""The inspector dock: what one column looks like, and what one row contains.

The column profile is computed over the rows currently visible after filtering,
so the distribution always describes what you are actually looking at. Both the
histogram and the value list are clickable and turn into filters.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.formatting import format_full, format_value, human_count, human_pct
from ..core.profile import ColumnProfile
from ..core.schema import Column, Schema
from .charts import CategoryBars, HistogramChart, NullMeter
from .theme import KIND_COLORS, mono_font, theme

__all__ = ["InspectorPanel"]


class InspectorPanel(QTabWidget):
    """Column statistics and row detail for the active view."""

    #: ``(column, op_key, value_a, value_b)`` - a filter the user clicked for.
    filterRequested = Signal(str, str, object, object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._column_tab = _ColumnTab()
        self._column_tab.filterRequested.connect(self.filterRequested)
        self._row_tab = _RowTab()
        self.addTab(self._column_tab, "Column")
        self.addTab(self._row_tab, "Row")

    def show_placeholder(self, text: str) -> None:
        self._column_tab.show_placeholder(text)

    def show_loading(self, column: Column) -> None:
        self._column_tab.show_loading(column)

    def show_profile(self, column: Column, profile: ColumnProfile) -> None:
        self._column_tab.show_profile(column, profile)
        self.setCurrentIndex(0)

    def show_row(self, values: dict[str, Any] | None, schema: Schema) -> None:
        self._row_tab.show_row(values, schema)

    def focus_row(self) -> None:
        self.setCurrentIndex(1)


class _ColumnTab(QWidget):
    filterRequested = Signal(str, str, object, object)

    def __init__(self) -> None:
        super().__init__()
        self._column: Column | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)

        body = QWidget()
        scroll.setWidget(body)
        self._layout = QVBoxLayout(body)
        self._layout.setContentsMargins(12, 12, 12, 12)
        self._layout.setSpacing(10)

        self._title = QLabel("—")
        title_font = self._title.font()
        title_font.setPointSize(14)
        title_font.setBold(True)
        self._title.setFont(title_font)
        self._title.setWordWrap(True)
        self._layout.addWidget(self._title)

        self._subtitle = QLabel("")
        self._subtitle.setProperty("role", "dim")
        self._subtitle.setFont(mono_font(10))
        self._layout.addWidget(self._subtitle)

        self._status = QLabel("Select a column to profile it.")
        self._status.setProperty("role", "faint")
        self._status.setWordWrap(True)
        self._layout.addWidget(self._status)

        self._meter_label = QLabel("")
        self._meter_label.setProperty("role", "dim")
        self._layout.addWidget(self._meter_label)
        self._meter = NullMeter()
        self._layout.addWidget(self._meter)

        self._stats_frame = QFrame()
        self._stats_frame.setProperty("role", "card")
        self._stats = QGridLayout(self._stats_frame)
        self._stats.setContentsMargins(12, 10, 12, 10)
        self._stats.setHorizontalSpacing(14)
        self._stats.setVerticalSpacing(6)
        self._layout.addWidget(self._stats_frame)

        self._chart_label = QLabel("DISTRIBUTION")
        self._chart_label.setProperty("role", "heading")
        self._layout.addWidget(self._chart_label)

        self._histogram = HistogramChart()
        self._histogram.rangeSelected.connect(self._on_range)
        self._layout.addWidget(self._histogram)

        self._categories = CategoryBars()
        self._categories.valueSelected.connect(self._on_value)
        self._layout.addWidget(self._categories)

        self._hint = QLabel("Click a bar to filter to it.")
        self._hint.setProperty("role", "faint")
        self._layout.addWidget(self._hint)

        self._layout.addStretch(1)
        self._set_charts_visible(False, False)

    # ------------------------------------------------------------------ states

    def show_placeholder(self, text: str) -> None:
        self._column = None
        self._title.setText("—")
        self._subtitle.setText("")
        self._status.setText(text)
        self._status.setVisible(True)
        self._stats_frame.setVisible(False)
        self._meter.setVisible(False)
        self._meter_label.setVisible(False)
        self._set_charts_visible(False, False)

    def show_loading(self, column: Column) -> None:
        self._column = column
        self._title.setText(column.name)
        self._subtitle.setText(column.type)
        self._status.setText("Profiling…")
        self._status.setVisible(True)

    def show_profile(self, column: Column, profile: ColumnProfile) -> None:
        t = theme()
        self._column = column
        self._title.setText(column.name)
        self._subtitle.setText(column.type)
        self._subtitle.setStyleSheet(
            f"color: {KIND_COLORS().get(column.kind.value, t.text_dim)};"
        )

        if profile.error:
            self._status.setText(f"Could not profile this column: {profile.error}")
            self._status.setVisible(True)
            self._stats_frame.setVisible(False)
            self._set_charts_visible(False, False)
            return

        self._status.setVisible(False)
        self._meter.setVisible(True)
        self._meter_label.setVisible(True)
        self._meter.set_fraction(profile.null_fraction)
        self._meter_label.setText(
            f"{human_count(profile.non_null)} filled · "
            f"{human_count(profile.nulls)} null ({human_pct(profile.null_fraction)})"
        )

        rows: list[tuple[str, str]] = [("rows", f"{profile.total:,}")]
        if profile.distinct is not None:
            approx = "≈" if profile.distinct_is_approx else ""
            rows.append(("distinct", f"{approx}{profile.distinct:,}"))
        if profile.minimum is not None:
            rows.append(("min", format_value(profile.minimum, column)))
        if profile.maximum is not None:
            rows.append(("max", format_value(profile.maximum, column)))
        if profile.mean is not None:
            rows.append(("mean", format_value(profile.mean)))
        if profile.stddev is not None:
            rows.append(("std dev", format_value(profile.stddev)))
        if profile.q25 is not None:
            rows.append(("p25 / p50 / p75", " · ".join(
                format_value(v) for v in (profile.q25, profile.q50, profile.q75)
            )))
        if profile.total_sum is not None:
            rows.append(("sum", format_value(profile.total_sum)))
        if profile.avg_len is not None:
            rows.append(("length", f"{profile.min_len}–{profile.max_len} (avg {profile.avg_len:.1f})"))
        self._fill_stats(rows)

        use_histogram = bool(profile.buckets)
        use_categories = bool(profile.top_values)
        if use_histogram:
            self._histogram.set_buckets(profile.buckets)
        if use_categories:
            self._categories.set_values(profile.top_values, profile.total)
        self._set_charts_visible(use_histogram, use_categories)
        if use_categories and profile.distinct and profile.distinct > len(profile.top_values):
            self._hint.setText(
                f"Top {len(profile.top_values)} of ≈{profile.distinct:,} values · click to filter"
            )
        else:
            self._hint.setText("Click a bar to filter to it.")

    def _set_charts_visible(self, histogram: bool, categories: bool) -> None:
        self._histogram.setVisible(histogram)
        self._categories.setVisible(categories)
        self._chart_label.setVisible(histogram or categories)
        self._hint.setVisible(histogram or categories)

    def _fill_stats(self, rows: list[tuple[str, str]]) -> None:
        while self._stats.count():
            item = self._stats.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        for i, (label, value) in enumerate(rows):
            name = QLabel(label)
            name.setProperty("role", "dim")
            value_label = QLabel(value)
            value_label.setFont(mono_font(10))
            value_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            value_label.setWordWrap(True)
            self._stats.addWidget(name, i, 0)
            self._stats.addWidget(value_label, i, 1)
        self._stats.setColumnStretch(1, 1)
        self._stats_frame.setVisible(bool(rows))

    # ----------------------------------------------------------------- actions

    def _on_range(self, lo: Any, hi: Any) -> None:
        if self._column is not None:
            self.filterRequested.emit(self._column.name, "between", lo, hi)

    def _on_value(self, value: Any) -> None:
        if self._column is None:
            return
        op = "is_null" if value is None else "eq"
        self.filterRequested.emit(self._column.name, op, value, None)


class _RowTab(QWidget):
    def __init__(self) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._header = QLabel("Select a cell to see its row.")
        self._header.setProperty("role", "faint")
        self._header.setContentsMargins(12, 10, 12, 6)
        self._header.setWordWrap(True)
        layout.addWidget(self._header)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        layout.addWidget(scroll, 1)

        self._body = QWidget()
        self._grid = QVBoxLayout(self._body)
        self._grid.setContentsMargins(12, 4, 12, 12)
        self._grid.setSpacing(8)
        self._grid.addStretch(1)
        scroll.setWidget(self._body)

    def show_row(self, values: dict[str, Any] | None, schema: Schema) -> None:
        while self._grid.count():
            item = self._grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        if not values:
            self._header.setText("Select a cell to see its row.")
            self._grid.addStretch(1)
            return

        self._header.setText(f"{len(values)} fields")
        t = theme()
        for name, value in values.items():
            column = schema.get(name)
            row = QWidget()
            box = QVBoxLayout(row)
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(2)

            head = QHBoxLayout()
            head.setSpacing(6)
            label = QLabel(name)
            label.setProperty("role", "heading")
            head.addWidget(label)
            if column is not None:
                type_label = QLabel(column.short_type().lower())
                type_label.setFont(mono_font(9))
                type_label.setStyleSheet(
                    f"color: {KIND_COLORS().get(column.kind.value, t.text_faint)};"
                )
                head.addWidget(type_label)
            head.addStretch(1)
            box.addLayout(head)

            text = format_full(value)
            is_null = value is None
            multiline = (not is_null) and (len(text) > 90 or "\n" in text)
            if multiline:
                editor = QPlainTextEdit(text)
                editor.setReadOnly(True)
                editor.setFont(mono_font(10))
                editor.setMaximumHeight(190)
                editor.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
                box.addWidget(editor)
            else:
                value_label = QLabel("∅ null" if is_null else text)
                value_label.setFont(mono_font(10))
                value_label.setWordWrap(True)
                value_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                if is_null:
                    value_label.setStyleSheet(f"color: {t.text_faint};")
                box.addWidget(value_label)

            self._grid.addWidget(row)

        self._grid.addStretch(1)
