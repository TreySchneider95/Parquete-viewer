"""The visual filter builder.

Filters appear as chips. Clicking a chip opens a type-aware editor: a number
column offers comparisons and ranges, a timestamp column offers date pickers, a
text column offers contains/regex plus a checklist of its actual values. The
chips are a rendering of the :class:`~pqview.core.filters.FilterGroup`, and
every edit writes straight back to it.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QDate, QDateTime, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core.filters import OP_META, Combinator, Condition, FilterGroup, Op, op_arity, ops_for_kind
from ..core.schema import ColumnKind, Schema
from .flow_layout import FlowLayout
from .theme import theme

__all__ = ["FilterBar", "FilterEditor"]

#: How long to wait after the last keystroke before re-running the query.
SEARCH_DEBOUNCE_MS = 260


def _parse_value(text: str, kind: ColumnKind) -> Any:
    """Turn editor text into a typed value appropriate for the column."""
    text = text.strip()
    if text == "":
        return None
    if kind is ColumnKind.NUMERIC:
        try:
            return int(text)
        except ValueError:
            try:
                return float(text)
            except ValueError:
                return text
    if kind is ColumnKind.BOOLEAN:
        return text.lower() in ("true", "1", "yes", "t")
    if kind is ColumnKind.TEMPORAL:
        for parse in (dt.datetime.fromisoformat, dt.date.fromisoformat):
            try:
                return parse(text)
            except ValueError:
                continue
    return text


def _value_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat(sep=" ") if isinstance(value, dt.datetime) else value.isoformat()
    return str(value)


class FilterChip(QFrame):
    """One condition, rendered as a clickable pill."""

    editRequested = Signal(object)
    removeRequested = Signal(object)
    toggleRequested = Signal(object)

    def __init__(self, condition: Condition, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.condition = condition
        self.setProperty("role", "chip")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(9, 3, 4, 3)
        layout.setSpacing(4)

        self._label = QLabel(condition.describe())
        self._label.setCursor(Qt.CursorShape.PointingHandCursor)
        layout.addWidget(self._label)

        self._toggle = QToolButton()
        self._toggle.setText("◉" if condition.enabled else "◎")
        self._toggle.setToolTip("Enable or disable this filter without deleting it")
        self._toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle.clicked.connect(lambda: self.toggleRequested.emit(self.condition))
        layout.addWidget(self._toggle)

        close = QToolButton()
        close.setText("✕")
        close.setToolTip("Remove filter")
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.clicked.connect(lambda: self.removeRequested.emit(self.condition))
        layout.addWidget(close)

        self.refresh()

    def refresh(self) -> None:
        self._label.setText(self.condition.describe())
        self._toggle.setText("◉" if self.condition.enabled else "◎")
        self.setProperty("off", "true" if not self.condition.enabled else "false")
        self.setStyleSheet(self._chip_style())
        self.style().unpolish(self)
        self.style().polish(self)

    def _chip_style(self) -> str:
        t = theme()
        on = self.condition.enabled
        return f"""
        QFrame[role="chip"] {{
            background: {t.surface_alt if on else t.surface};
            border: 1px solid {t.accent_dim if on else t.border};
            border-radius: 11px;
        }}
        QFrame[role="chip"] QLabel {{
            background: transparent;
            color: {t.text if on else t.text_faint};
            font-size: 11px;
        }}
        QFrame[role="chip"] QToolButton {{
            background: transparent; border: none;
            color: {t.text_faint};
            font-size: 10px;
            padding: 0 2px;
        }}
        QFrame[role="chip"] QToolButton:hover {{ color: {t.accent}; }}
        """

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.editRequested.emit(self.condition)


class FilterEditor(QDialog):
    """Type-aware editor for a single condition."""

    applied = Signal()
    removed = Signal()

    def __init__(
        self,
        condition: Condition,
        schema: Schema,
        parent: QWidget | None = None,
        value_provider: Callable[[str, Callable[[list[Any]], None]], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Popup)
        self.condition = condition
        self._schema = schema
        self._value_provider = value_provider
        self._value_widgets: list[QWidget] = []

        self.setMinimumWidth(330)
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        self._column = QComboBox()
        self._column.setEditable(True)
        self._column.addItems(schema.names)
        self._column.setCurrentText(condition.column)
        self._column.currentTextChanged.connect(self._on_column_changed)
        root.addWidget(_labelled("Column", self._column))

        self._op = QComboBox()
        root.addWidget(_labelled("Condition", self._op))

        self._values_host = QWidget()
        self._values_layout = QVBoxLayout(self._values_host)
        self._values_layout.setContentsMargins(0, 0, 0, 0)
        self._values_layout.setSpacing(6)
        root.addWidget(self._values_host)

        self._case = QCheckBox("Case sensitive")
        self._case.setChecked(condition.case_sensitive)
        root.addWidget(self._case)

        self._picker = QListWidget()
        self._picker.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self._picker.setMaximumHeight(170)
        self._picker.setVisible(False)
        self._picker.itemChanged.connect(self._on_picker_changed)
        root.addWidget(self._picker)

        buttons = QHBoxLayout()
        remove = QPushButton("Remove")
        remove.setProperty("flat", "true")
        remove.clicked.connect(self._on_remove)
        buttons.addWidget(remove)
        buttons.addStretch(1)
        apply_button = QPushButton("Apply")
        apply_button.setProperty("accent", "true")
        apply_button.setDefault(True)
        apply_button.clicked.connect(self._on_apply)
        buttons.addWidget(apply_button)
        root.addLayout(buttons)

        self._reload_ops()
        self._op.currentIndexChanged.connect(self._rebuild_values)
        self._rebuild_values()

    # ---------------------------------------------------------------- helpers

    def _kind(self) -> ColumnKind:
        column = self._schema.get(self._column.currentText())
        return column.kind if column else ColumnKind.TEXT

    def _current_op(self) -> Op:
        data = self._op.currentData()
        return data if isinstance(data, Op) else Op.EQ

    def _reload_ops(self) -> None:
        kind = self._kind()
        self._op.blockSignals(True)
        self._op.clear()
        for op in ops_for_kind(kind):
            self._op.addItem(OP_META[op].label, op)
        index = self._op.findData(self.condition.op)
        self._op.setCurrentIndex(index if index >= 0 else 0)
        self._op.blockSignals(False)

    def _on_column_changed(self, _text: str) -> None:
        self._reload_ops()
        self._rebuild_values()

    def _rebuild_values(self) -> None:
        while self._values_layout.count():
            item = self._values_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._value_widgets = []

        op = self._current_op()
        kind = self._kind()
        arity = op_arity(op)
        self._case.setVisible(
            kind in (ColumnKind.TEXT, ColumnKind.OTHER)
            and op in (Op.CONTAINS, Op.NOT_CONTAINS, Op.STARTS_WITH, Op.ENDS_WITH, Op.REGEX)
        )

        if arity == 0:
            self._picker.setVisible(False)
            self.adjustSize()
            return

        if arity == -1:
            self._build_list_editor()
        elif kind is ColumnKind.TEMPORAL:
            for i in range(max(arity, 1)):
                self._value_widgets.append(self._make_datetime(i))
        else:
            for i in range(max(arity, 1)):
                self._value_widgets.append(self._make_line(i, kind))

        for i, widget in enumerate(self._value_widgets):
            caption = "Value" if arity != 2 else ("From" if i == 0 else "To")
            self._values_layout.addWidget(_labelled(caption, widget))

        self._picker.setVisible(False)
        if arity == 1 and kind in (ColumnKind.TEXT, ColumnKind.NUMERIC) and op in (Op.EQ, Op.NE):
            self._load_picker(single=True)
        self.adjustSize()

    def _make_line(self, index: int, kind: ColumnKind) -> QLineEdit:
        edit = QLineEdit()
        edit.setPlaceholderText("value")
        if index < len(self.condition.values):
            edit.setText(_value_text(self.condition.values[index]))
        edit.returnPressed.connect(self._on_apply)
        return edit

    def _make_datetime(self, index: int) -> QDateTimeEdit:
        edit = QDateTimeEdit()
        edit.setCalendarPopup(True)
        edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        value = self.condition.values[index] if index < len(self.condition.values) else None
        if isinstance(value, dt.datetime):
            edit.setDateTime(QDateTime(value))
        elif isinstance(value, dt.date):
            edit.setDateTime(QDateTime(QDate(value.year, value.month, value.day)))
        else:
            edit.setDateTime(QDateTime.currentDateTime())
        return edit

    def _build_list_editor(self) -> None:
        edit = QLineEdit()
        edit.setPlaceholderText("comma-separated values")
        edit.setText(", ".join(_value_text(v) for v in self.condition.values))
        edit.returnPressed.connect(self._on_apply)
        self._value_widgets.append(edit)
        self._load_picker(single=False)

    # ------------------------------------------------------------ value picker

    def _load_picker(self, *, single: bool) -> None:
        if self._value_provider is None:
            return
        column = self._column.currentText()
        if not column:
            return
        self._picker_single = single
        self._picker.clear()
        self._picker.setVisible(True)
        placeholder = QListWidgetItem("loading values…")
        placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
        self._picker.addItem(placeholder)
        self._value_provider(column, self._fill_picker)

    def _fill_picker(self, values: list[Any]) -> None:
        if not self.isVisible():
            return
        self._picker.blockSignals(True)
        self._picker.clear()
        selected = {_value_text(v) for v in self.condition.values}
        for value in values:
            text = "∅ null" if value is None else _value_text(value)
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, value)
            item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            item.setCheckState(
                Qt.CheckState.Checked if _value_text(value) in selected else Qt.CheckState.Unchecked
            )
            self._picker.addItem(item)
        self._picker.blockSignals(False)
        if not values:
            self._picker.setVisible(False)
        self.adjustSize()

    def _on_picker_changed(self, _item: QListWidgetItem) -> None:
        checked = [
            self._picker.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(self._picker.count())
            if self._picker.item(i).checkState() == Qt.CheckState.Checked
        ]
        if not self._value_widgets:
            return
        editor = self._value_widgets[0]
        if not isinstance(editor, QLineEdit):
            return
        if getattr(self, "_picker_single", False):
            editor.setText(_value_text(checked[0]) if checked else "")
        else:
            editor.setText(", ".join(_value_text(v) for v in checked))

    # ----------------------------------------------------------------- actions

    def _collect(self) -> list[Any]:
        op = self._current_op()
        kind = self._kind()
        arity = op_arity(op)
        if arity == 0:
            return []
        if arity == -1:
            editor = self._value_widgets[0]
            raw = editor.text() if isinstance(editor, QLineEdit) else ""
            return [_parse_value(part, kind) for part in raw.split(",") if part.strip()]
        values: list[Any] = []
        for widget in self._value_widgets:
            if isinstance(widget, QDateTimeEdit):
                values.append(widget.dateTime().toPython())
            elif isinstance(widget, QLineEdit):
                values.append(_parse_value(widget.text(), kind))
        return values

    def _on_apply(self) -> None:
        self.condition.column = self._column.currentText()
        self.condition.op = self._current_op()
        self.condition.values = self._collect()
        self.condition.case_sensitive = self._case.isChecked()
        self.condition.enabled = True
        self.applied.emit()
        self.accept()

    def _on_remove(self) -> None:
        self.removed.emit()
        self.reject()


def _labelled(text: str, widget: QWidget) -> QWidget:
    holder = QWidget()
    layout = QVBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(2)
    label = QLabel(text)
    label.setProperty("role", "heading")
    layout.addWidget(label)
    layout.addWidget(widget)
    return holder


class FilterBar(QWidget):
    """Search box, filter chips, and the controls that manage them."""

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._schema = Schema()
        self._group = FilterGroup()
        self._value_provider: Callable[[str, Callable[[list[Any]], None]], None] | None = None
        self._chips: list[FilterChip] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 6)
        root.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(6)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search all columns…")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(200)
        self.search.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(SEARCH_DEBOUNCE_MS)
        self._search_timer.timeout.connect(self.changed)
        self.search.textChanged.connect(lambda _: self._search_timer.start())
        top.addWidget(self.search, 1)

        self._add = QPushButton("＋ Filter")
        self._add.clicked.connect(self.add_blank_condition)
        top.addWidget(self._add)

        self._combinator = QPushButton("AND")
        self._combinator.setToolTip("Toggle how filters combine")
        self._combinator.setFixedWidth(58)
        self._combinator.clicked.connect(self._toggle_combinator)
        top.addWidget(self._combinator)

        self._clear = QPushButton("Clear")
        self._clear.setProperty("flat", "true")
        self._clear.clicked.connect(self.clear)
        top.addWidget(self._clear)

        root.addLayout(top)

        self._chip_host = QWidget()
        self._chip_layout = FlowLayout(self._chip_host, margin=0, spacing=6)
        root.addWidget(self._chip_host)

        self._empty = QLabel("No filters — click ＋ Filter, or right-click any cell or chart.")
        self._empty.setProperty("role", "faint")
        root.addWidget(self._empty)

    # ------------------------------------------------------------------ state

    @property
    def group(self) -> FilterGroup:
        return self._group

    def set_value_provider(
        self, provider: Callable[[str, Callable[[list[Any]], None]], None] | None
    ) -> None:
        self._value_provider = provider

    def set_schema(self, schema: Schema) -> None:
        self._schema = schema

    def set_group(self, group: FilterGroup) -> None:
        self._group = group
        self._rebuild_chips()

    def search_text(self) -> str:
        return self.search.text()

    def set_search_text(self, text: str) -> None:
        self.search.blockSignals(True)
        self.search.setText(text)
        self.search.blockSignals(False)

    # --------------------------------------------------------------- mutation

    def add_condition(self, condition: Condition, *, edit: bool = False) -> None:
        self._group.add(condition)
        self._rebuild_chips()
        if edit:
            self._edit(condition)
        else:
            self.changed.emit()

    def add_blank_condition(self) -> None:
        if not len(self._schema):
            return
        column = self._schema[0]
        condition = Condition(column=column.name, op=_default_op(column.kind), values=[])
        self._group.add(condition)
        self._rebuild_chips()
        self._edit(condition)

    def clear(self) -> None:
        if not self._group.children and not self.search.text():
            return
        self._group.children.clear()
        self.set_search_text("")
        self._rebuild_chips()
        self.changed.emit()

    def _toggle_combinator(self) -> None:
        self._group.combinator = (
            Combinator.OR if self._group.combinator is Combinator.AND else Combinator.AND
        )
        self._combinator.setText(self._group.combinator.value)
        if len(self._group.active_children()) > 1:
            self.changed.emit()

    def _rebuild_chips(self) -> None:
        for chip in self._chips:
            self._chip_layout.removeWidget(chip)
            chip.deleteLater()
        self._chips = []
        for child in self._group.children:
            if not isinstance(child, Condition):
                continue
            chip = FilterChip(child, self._chip_host)
            chip.editRequested.connect(self._edit)
            chip.removeRequested.connect(self._remove)
            chip.toggleRequested.connect(self._toggle)
            self._chip_layout.addWidget(chip)
            self._chips.append(chip)
        self._combinator.setText(self._group.combinator.value)
        has_chips = bool(self._chips)
        self._empty.setVisible(not has_chips)
        self._chip_host.setVisible(has_chips)
        self._combinator.setVisible(len(self._chips) > 1)
        # The host may have just become visible; force the flow layout to place
        # the new chips rather than wait for an unrelated resize.
        self._chip_layout.invalidate()
        self._chip_host.updateGeometry()
        self._chip_layout.activate()

    def _edit(self, condition: Condition) -> None:
        editor = FilterEditor(condition, self._schema, self, self._value_provider)
        editor.applied.connect(lambda: (self._rebuild_chips(), self.changed.emit()))
        editor.removed.connect(lambda: self._remove(condition))
        editor.move(_popup_position(self, editor))
        editor.exec()

    def _remove(self, condition: Condition) -> None:
        self._group.remove(condition)
        self._rebuild_chips()
        self.changed.emit()

    def _toggle(self, condition: Condition) -> None:
        condition.enabled = not condition.enabled
        self._rebuild_chips()
        self.changed.emit()


def _default_op(kind: ColumnKind) -> Op:
    if kind is ColumnKind.TEXT:
        return Op.CONTAINS
    if kind is ColumnKind.BOOLEAN:
        return Op.IS_TRUE
    if kind in (ColumnKind.NESTED, ColumnKind.BINARY):
        return Op.NOT_NULL
    return Op.GE


def _popup_position(anchor: QWidget, popup: QWidget) -> QPoint:
    pos = QCursor.pos()
    screen = anchor.screen().availableGeometry() if anchor.screen() else None
    x, y = pos.x() - 20, pos.y() + 12
    if screen is not None:
        x = min(x, screen.right() - popup.sizeHint().width() - 8)
        y = min(y, screen.bottom() - popup.sizeHint().height() - 8)
        x = max(x, screen.left() + 8)
        y = max(y, screen.top() + 8)
    return QPoint(x, y)
