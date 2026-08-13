"""The sources dock: everything currently loaded, and what is inside it."""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.formatting import human_bytes, human_count
from ..core.sources import Source
from .theme import KIND_COLORS, mono_font, theme

__all__ = ["SourcesPanel"]

_SOURCE_ROLE = Qt.ItemDataRole.UserRole + 1
_COLUMN_ROLE = Qt.ItemDataRole.UserRole + 2


class SourcesPanel(QWidget):
    """A tree of loaded sources and their columns."""

    openRequested = Signal(str)  # source name
    removeRequested = Signal(str)
    reloadRequested = Signal(str)
    compareRequested = Signal(list)  # two source names
    stackRequested = Signal(list)  # N source names
    addFilesRequested = Signal()
    columnActivated = Signal(str, str)  # source, column

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._sources: dict[str, Source] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        controls = QHBoxLayout()
        controls.setSpacing(6)
        add = QPushButton("＋ Add data")
        add.setProperty("accent", "true")
        add.clicked.connect(self.addFilesRequested)
        controls.addWidget(add)
        root.addLayout(controls)

        self._search = QLineEdit()
        self._search.setPlaceholderText("Filter sources and columns…")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._apply_search)
        root.addWidget(self._search)

        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setColumnCount(2)
        self.tree.setRootIsDecorated(True)
        self.tree.setIndentation(12)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._show_menu)
        self.tree.itemDoubleClicked.connect(self._on_double_click)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, self.tree.header().ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, self.tree.header().ResizeMode.ResizeToContents)
        root.addWidget(self.tree, 1)

        self._hint = QLabel("Drop parquet, CSV or JSON files anywhere in the window.")
        self._hint.setProperty("role", "faint")
        self._hint.setWordWrap(True)
        root.addWidget(self._hint)

    # ------------------------------------------------------------------ model

    def set_sources(self, sources: list[Source]) -> None:
        expanded = {
            self.tree.topLevelItem(i).data(0, _SOURCE_ROLE)
            for i in range(self.tree.topLevelItemCount())
            if self.tree.topLevelItem(i).isExpanded()
        }
        selected = self.selected_sources()

        self._sources = {s.name: s for s in sources}
        self.tree.clear()
        t = theme()
        kind_colors = KIND_COLORS()

        for source in sources:
            item = QTreeWidgetItem(self.tree)
            item.setData(0, _SOURCE_ROLE, source.name)
            item.setText(0, source.name)
            font = QFont()
            font.setBold(True)
            item.setFont(0, font)
            item.setText(1, human_count(source.row_count) if source.row_count is not None else "…")
            item.setForeground(1, QBrush(QColor(t.text_faint)))
            item.setToolTip(0, _source_tooltip(source))

            detail = QTreeWidgetItem(item)
            detail.setFirstColumnSpanned(True)
            detail.setText(0, _source_subtitle(source))
            detail.setForeground(0, QBrush(QColor(t.text_faint)))
            detail.setFlags(Qt.ItemFlag.ItemIsEnabled)

            for column in source.schema:
                child = QTreeWidgetItem(item)
                child.setData(0, _SOURCE_ROLE, source.name)
                child.setData(0, _COLUMN_ROLE, column.name)
                child.setText(0, column.name)
                child.setText(1, column.short_type().lower())
                child.setForeground(0, QBrush(QColor(t.text_dim)))
                child.setForeground(1, QBrush(QColor(kind_colors.get(column.kind.value, t.text_faint))))
                small = mono_font(9)
                child.setFont(1, small)
                child.setToolTip(0, f"{column.name}\n{column.type}")

            if source.error:
                error = QTreeWidgetItem(item)
                error.setFirstColumnSpanned(True)
                error.setText(0, f"⚠ {source.error}")
                error.setForeground(0, QBrush(QColor(t.red)))

            if source.name in expanded:
                item.setExpanded(True)

        self._restore_selection(selected)
        self._apply_search(self._search.text())
        self._hint.setVisible(not sources)

    def update_counts(self) -> None:
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            source = self._sources.get(item.data(0, _SOURCE_ROLE))
            if source is None:
                continue
            item.setText(1, human_count(source.row_count) if source.row_count is not None else "…")
            if item.childCount():
                item.child(0).setText(0, _source_subtitle(source))

    def _restore_selection(self, names: list[str]) -> None:
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            if item.data(0, _SOURCE_ROLE) in names:
                item.setSelected(True)

    # -------------------------------------------------------------- selection

    def selected_sources(self) -> list[str]:
        names: list[str] = []
        for item in self.tree.selectedItems():
            name = item.data(0, _SOURCE_ROLE)
            if name and item.data(0, _COLUMN_ROLE) is None and name not in names:
                names.append(name)
        return names

    def _apply_search(self, text: str) -> None:
        needle = text.strip().lower()
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            source_matches = needle in item.text(0).lower()
            any_child = False
            for c in range(item.childCount()):
                child = item.child(c)
                if child.data(0, _COLUMN_ROLE) is None:
                    continue
                matches = not needle or needle in child.text(0).lower()
                child.setHidden(bool(needle) and not matches and not source_matches)
                any_child = any_child or matches
            item.setHidden(bool(needle) and not source_matches and not any_child)
            if needle and any_child and not source_matches:
                item.setExpanded(True)

    # ----------------------------------------------------------------- actions

    def _on_double_click(self, item: QTreeWidgetItem, _column: int) -> None:
        source = item.data(0, _SOURCE_ROLE)
        column = item.data(0, _COLUMN_ROLE)
        if source and column:
            self.columnActivated.emit(source, column)
        elif source:
            self.openRequested.emit(source)

    def _show_menu(self, pos: QPoint) -> None:
        item = self.tree.itemAt(pos)
        if item is None:
            menu = QMenu(self)
            menu.addAction("Add data…", self.addFilesRequested.emit)
            menu.exec(self.tree.viewport().mapToGlobal(pos))
            return

        selected = self.selected_sources()
        name = item.data(0, _SOURCE_ROLE)
        column = item.data(0, _COLUMN_ROLE)
        if name and name not in selected:
            selected = [name]

        menu = QMenu(self)
        if column:
            menu.addAction(
                f"Inspect “{column}”", lambda: self.columnActivated.emit(name, column)
            )
            menu.addSeparator()

        if len(selected) == 1:
            menu.addAction("Open in new tab", lambda: self.openRequested.emit(selected[0]))
        if len(selected) == 2:
            menu.addAction("Compare these two…", lambda: self.compareRequested.emit(selected))
        if len(selected) >= 2:
            menu.addAction(
                f"Stack {len(selected)} sources…", lambda: self.stackRequested.emit(selected)
            )
        menu.addSeparator()
        if len(selected) == 1:
            menu.addAction("Reload from disk", lambda: self.reloadRequested.emit(selected[0]))
        if selected:
            label = "Remove" if len(selected) == 1 else f"Remove {len(selected)} sources"
            menu.addAction(label, lambda: [self.removeRequested.emit(n) for n in list(selected)])
        menu.addSeparator()
        menu.addAction("Add data…", self.addFilesRequested.emit)
        menu.exec(self.tree.viewport().mapToGlobal(pos))


def _source_subtitle(source: Source) -> str:
    bits = [source.fmt.label]
    if source.file_count > 1:
        bits.append(f"{source.file_count} files")
    if source.size_bytes is not None:
        bits.append(human_bytes(source.size_bytes))
    bits.append(f"{len(source.schema)} cols")
    return " · ".join(bits)


def _source_tooltip(source: Source) -> str:
    lines = [source.spec, ""]
    lines.append(f"format: {source.fmt.label}")
    lines.append(f"files: {source.file_count}")
    if source.row_count is not None:
        lines.append(f"rows: {source.row_count:,}")
    lines.append(f"columns: {len(source.schema)}")
    if source.size_bytes is not None:
        lines.append(f"size: {human_bytes(source.size_bytes)}")
    if source.file_count > 1:
        lines.append("")
        lines += [f"  {p}" for p in source.paths[:8]]
        if source.file_count > 8:
            lines.append(f"  … {source.file_count - 8} more")
    return "\n".join(lines)
