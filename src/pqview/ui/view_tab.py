"""Shared base for everything that can live in a tab."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget

from ..core.schema import Column, Schema

__all__ = ["ViewTab"]


class ViewTab(QWidget):
    """Common surface the main window talks to, whatever the tab shows."""

    #: Short text for the status bar.
    statusChanged = Signal(str)
    #: A column the inspector should profile, or ``None`` to clear it.
    inspectColumn = Signal(object)
    #: The row under the cursor, for the inspector's row tab.
    inspectRow = Signal(object, object)  # dict | None, Schema
    #: The tab wants its title updated (row counts change, filters change).
    titleChanged = Signal(str)
    #: Busy indicator.
    busyChanged = Signal(bool)

    kind = "view"

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._title = title

    @property
    def title(self) -> str:
        return self._title

    def set_title(self, title: str) -> None:
        self._title = title
        self.titleChanged.emit(title)

    # ------------------------------------------------------- to be overridden

    def refresh(self) -> None:
        """Re-run whatever this tab shows."""

    def source_names(self) -> list[str]:
        """Sources this tab depends on; used when saving and when removing sources."""
        return []

    def current_schema(self) -> Schema:
        return Schema()

    def current_column(self) -> Column | None:
        return None

    def profile_base(self) -> str | None:
        """A FROM expression column profiles should describe, or ``None``.

        Profiling is centralised in the main window, so every kind of tab gets
        it for free just by answering this question.
        """
        return None

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "title": self._title, "sources": self.source_names()}

    def teardown(self) -> None:
        """Release resources before the tab is destroyed."""
