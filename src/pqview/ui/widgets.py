"""Small shared widgets."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

__all__ = ["MultiSelectButton", "StatCard", "StatStrip", "section_label"]


class MultiSelectButton(QToolButton):
    """A button whose menu holds checkable items; reports the checked set."""

    selectionChanged = Signal(list)

    def __init__(self, prefix: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._prefix = prefix
        self._options: list[str] = []
        self._checked: list[str] = []
        self._menu = QMenu(self)
        self.setMenu(self._menu)
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self._refresh_text()

    def set_options(self, options: list[str], checked: list[str] | None = None) -> None:
        self._options = list(options)
        self._checked = [c for c in (checked or []) if c in self._options]
        self._rebuild()

    def checked(self) -> list[str]:
        return list(self._checked)

    def set_checked(self, values: list[str]) -> None:
        self._checked = [v for v in values if v in self._options]
        self._rebuild()

    def _rebuild(self) -> None:
        self._menu.clear()
        for option in self._options:
            action = QAction(option, self._menu)
            action.setCheckable(True)
            action.setChecked(option in self._checked)
            action.toggled.connect(lambda on, name=option: self._toggle(name, on))
            self._menu.addAction(action)
        if self._options:
            self._menu.addSeparator()
            self._menu.addAction("Clear", self._clear)
        self._refresh_text()

    def _toggle(self, name: str, on: bool) -> None:
        if on and name not in self._checked:
            # Preserve the option order rather than click order.
            self._checked = [o for o in self._options if o in {*self._checked, name}]
        elif not on and name in self._checked:
            self._checked.remove(name)
        else:
            return
        self._refresh_text()
        self.selectionChanged.emit(list(self._checked))

    def _clear(self) -> None:
        self._checked = []
        self._rebuild()
        self.selectionChanged.emit([])

    def _refresh_text(self) -> None:
        if not self._checked:
            label = "none"
        elif len(self._checked) <= 2:
            label = ", ".join(self._checked)
        else:
            label = f"{self._checked[0]} +{len(self._checked) - 1}"
        self.setText(f"{self._prefix}{label}  ▾")
        self.setToolTip("\n".join(self._checked) if self._checked else "Nothing selected")


class StatCard(QFrame):
    """A single labelled number."""

    def __init__(self, caption: str, value: str = "—", accent: str | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setProperty("role", "card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 9)
        layout.setSpacing(1)

        self._value = QLabel(value)
        self._value.setProperty("role", "metric")
        if accent:
            self._value.setStyleSheet(f"color: {accent}; font-size: 17px; font-weight: 600;")
        layout.addWidget(self._value)

        self._caption = QLabel(caption)
        self._caption.setProperty("role", "heading")
        layout.addWidget(self._caption)

    def set_value(self, value: str) -> None:
        self._value.setText(value)

    def set_caption(self, caption: str) -> None:
        self._caption.setText(caption)


class StatStrip(QWidget):
    """A row of :class:`StatCard`s."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(8)
        self._cards: dict[str, StatCard] = {}

    def add_card(self, key: str, caption: str, accent: str | None = None) -> StatCard:
        card = StatCard(caption, accent=accent)
        self._cards[key] = card
        self._layout.addWidget(card)
        return card

    def finish(self) -> None:
        self._layout.addStretch(1)

    def set_value(self, key: str, value: Any) -> None:
        card = self._cards.get(key)
        if card is not None:
            card.set_value(str(value))

    def card(self, key: str) -> StatCard | None:
        return self._cards.get(key)


def section_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setProperty("role", "heading")
    return label
