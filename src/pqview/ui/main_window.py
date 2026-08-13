"""The application window: sources on the left, views in the middle,
inspector on the right."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, Slot
from PySide6.QtGui import QAction, QDragEnterEvent, QDropEvent, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QDockWidget,
    QFileDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, __version__
from ..core.engine import Engine
from ..core.formatting import human_count
from ..core.profile import profile_column
from ..core.schema import Column
from ..core.sources import SUPPORTED_GLOB, Source, SourceError
from ..core.workspace import WORKSPACE_FILTER, Workspace
from .async_query import QueryRunner
from .compare_tab import CompareTab
from .dataset_tab import DatasetTab
from .inspector import InspectorPanel
from .sources_panel import SourcesPanel
from .sql_console import SqlTab
from .stacked_tab import StackedTab
from .theme import DARK, LIGHT, set_theme
from .view_tab import ViewTab

__all__ = ["MainWindow"]


class SourcePicker(QDialog):
    """Pick N sources for compare / stack."""

    def __init__(self, sources: list[Source], title: str, minimum: int, maximum: int | None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(360, 420)
        self._minimum = minimum
        self._maximum = maximum

        layout = QVBoxLayout(self)
        hint = QLabel(
            f"Select {minimum} sources." if minimum == maximum else f"Select at least {minimum}."
        )
        hint.setProperty("role", "dim")
        layout.addWidget(hint)

        self._list = QListWidget()
        self._list.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        for source in sources:
            item = QListWidgetItem(f"{source.name}   ({human_count(source.row_count)} rows)")
            item.setData(Qt.ItemDataRole.UserRole, source.name)
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsDragEnabled
            )
            item.setCheckState(Qt.CheckState.Unchecked)
            self._list.addItem(item)
        self._list.itemChanged.connect(self._validate)
        layout.addWidget(self._list, 1)

        order_hint = QLabel("Drag to set the order they appear in.")
        order_hint.setProperty("role", "faint")
        layout.addWidget(order_hint)

        self._buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self._buttons.accepted.connect(self.accept)
        self._buttons.rejected.connect(self.reject)
        layout.addWidget(self._buttons)
        self._validate()

    def _validate(self) -> None:
        count = len(self.selected())
        ok = count >= self._minimum and (self._maximum is None or count <= self._maximum)
        self._buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(ok)

    def preselect(self, names: list[str]) -> None:
        for i in range(self._list.count()):
            item = self._list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) in names:
                item.setCheckState(Qt.CheckState.Checked)

    def selected(self) -> list[str]:
        return [
            self._list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(self._list.count())
            if self._list.item(i).checkState() == Qt.CheckState.Checked
        ]


class MainWindow(QMainWindow):
    def __init__(self, paths: list[str] | None = None) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1580, 940)
        self.setAcceptDrops(True)

        self.engine = Engine()
        self.data_runner = QueryRunner(self.engine, "data", self)
        self.aux_runner = QueryRunner(self.engine, "aux", self)
        self.aux_runner.resultReady.connect(self._on_aux_result)
        self.aux_runner.errorRaised.connect(self._on_aux_error)

        self._sources: list[Source] = []
        self._workspace = Workspace()
        self._inspected: Column | None = None
        self._theme_is_dark = True

        self._build_ui()
        self._build_actions()
        self._apply_theme(DARK)

        if paths:
            QTimer.singleShot(0, lambda: self.add_paths(paths, open_first=True))

    # -------------------------------------------------------------------- UI

    def _build_ui(self) -> None:
        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.setCentralWidget(self.tabs)

        self._welcome = _WelcomeWidget(self)
        self.tabs.addTab(self._welcome, "Welcome")
        self.tabs.setTabsClosable(False)

        self.sources_panel = SourcesPanel()
        self.sources_panel.addFilesRequested.connect(self.open_files)
        self.sources_panel.openRequested.connect(self.open_source_tab)
        self.sources_panel.removeRequested.connect(self.remove_source)
        self.sources_panel.reloadRequested.connect(self.reload_source)
        self.sources_panel.compareRequested.connect(lambda names: self.compare_sources(names))
        self.sources_panel.stackRequested.connect(lambda names: self.stack_sources(names))
        self.sources_panel.columnActivated.connect(self._on_source_column_activated)

        left = QDockWidget("Sources", self)
        left.setObjectName("sources_dock")
        left.setWidget(self.sources_panel)
        left.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetMovable
            | QDockWidget.DockWidgetFeature.DockWidgetClosable
        )
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, left)
        left.setMinimumWidth(250)
        self._sources_dock = left

        self.inspector = InspectorPanel()
        self.inspector.filterRequested.connect(self._on_inspector_filter)
        right = QDockWidget("Inspector", self)
        right.setObjectName("inspector_dock")
        right.setWidget(self.inspector)
        right.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetMovable
            | QDockWidget.DockWidgetFeature.DockWidgetClosable
        )
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, right)
        right.setMinimumWidth(300)
        self._inspector_dock = right
        self.resizeDocks([left, right], [280, 350], Qt.Orientation.Horizontal)

        self._status_label = QLabel("Load a parquet file to begin.")
        self.statusBar().addWidget(self._status_label, 1)
        self._busy = QProgressBar()
        self._busy.setRange(0, 0)
        self._busy.setFixedWidth(110)
        self._busy.setVisible(False)
        self.statusBar().addPermanentWidget(self._busy)
        self._source_summary = QLabel("")
        self.statusBar().addPermanentWidget(self._source_summary)

        self.data_runner.busyChanged.connect(self._busy.setVisible)
        # Connected last: adding the welcome tab above would otherwise fire this
        # before the inspector exists.
        self.tabs.currentChanged.connect(self._on_tab_changed)

    def _build_actions(self) -> None:
        file_menu = self.menuBar().addMenu("&File")
        toolbar = self.addToolBar("Main")
        toolbar.setObjectName("main_toolbar")
        toolbar.setMovable(False)

        def act(text, slot, shortcut=None, tip=None, menu=None, tool=False):
            action = QAction(text, self)
            if shortcut:
                action.setShortcut(QKeySequence(shortcut))
            action.setStatusTip(tip or text)
            action.setToolTip(f"{tip or text}  ({shortcut})" if shortcut else (tip or text))
            action.triggered.connect(slot)
            if menu is not None:
                menu.addAction(action)
            if tool:
                toolbar.addAction(action)
            return action

        act("Open Files…", self.open_files, "Ctrl+O", "Load one or more data files", file_menu, True)
        act("Open Folder…", self.open_folder, "Ctrl+Shift+O", "Load every data file in a folder", file_menu, True)
        file_menu.addSeparator()
        act("Open Workspace…", self.open_workspace, None, "Restore a saved session", file_menu)
        act("Save Workspace", self.save_workspace, "Ctrl+S", "Save sources and tabs", file_menu)
        act("Save Workspace As…", lambda: self.save_workspace(as_new=True), "Ctrl+Shift+S", None, file_menu)
        file_menu.addSeparator()
        act("Quit", self.close, "Ctrl+Q", None, file_menu)

        toolbar.addSeparator()
        data_menu = self.menuBar().addMenu("&Data")
        act("Compare Two…", self.compare_sources, "Ctrl+D", "Diff two datasets", data_menu, True)
        act("Stack Several…", self.stack_sources, "Ctrl+Shift+K", "Union N datasets and chart a metric across them", data_menu, True)
        act("New SQL Tab", self.new_sql_tab, "Ctrl+T", "Query anything directly", data_menu, True)
        data_menu.addSeparator()
        act("Refresh View", self.refresh_current, "F5", "Re-run the current query", data_menu)

        view_menu = self.menuBar().addMenu("&View")
        act("Close Tab", lambda: self.close_tab(self.tabs.currentIndex()), "Ctrl+W", None, view_menu)
        view_menu.addSeparator()
        self._toggle_sources = act(
            "Toggle Sources Panel", lambda: self._toggle_dock(self._sources_dock), "Ctrl+1", None, view_menu
        )
        self._toggle_inspector = act(
            "Toggle Inspector", lambda: self._toggle_dock(self._inspector_dock), "Ctrl+2", None, view_menu
        )
        view_menu.addSeparator()
        act("Switch Light / Dark", self.toggle_theme, "Ctrl+J", None, view_menu)

        toolbar.addSeparator()
        spacer = QWidget()
        spacer.setSizePolicy(spacer.sizePolicy().horizontalPolicy().Expanding, spacer.sizePolicy().verticalPolicy())
        toolbar.addWidget(spacer)
        act("◐ Theme", self.toggle_theme, None, "Switch between light and dark", None, True)

        help_menu = self.menuBar().addMenu("&Help")
        act("Keyboard Shortcuts", self.show_shortcuts, None, None, help_menu)
        act(f"About {APP_NAME}", self.show_about, None, None, help_menu)

    def _toggle_dock(self, dock: QDockWidget) -> None:
        dock.setVisible(not dock.isVisible())

    # ---------------------------------------------------------------- sources

    def open_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Open data files", "", SUPPORTED_GLOB)
        if paths:
            self.add_paths(paths, open_first=True)

    def open_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Open a folder of data files")
        if path:
            self.add_paths([path], open_first=True)

    def add_paths(self, paths: list[str], *, open_first: bool = False, as_one: bool = False) -> None:
        """Load paths as sources. ``as_one`` folds them into a single source."""
        if not paths:
            return
        specs = [str(p) for p in paths]
        if as_one and len(specs) > 1:
            specs = [specs]  # type: ignore[list-item]

        failures: list[str] = []
        added: list[Source] = []
        for spec in specs:
            try:
                source = Source.from_path(str(spec), taken=self.engine.taken_names())
                self.engine.register(source)
            except (SourceError, OSError) as exc:
                failures.append(f"{spec}: {exc}")
                continue
            self._sources.append(source)
            added.append(source)

        self.sources_panel.set_sources(self._sources)
        self._refresh_source_summary()

        for source in added:
            self.aux_runner.submit(
                f"count:{source.name}",
                lambda engine, s=source: ("rowcount", s.name, engine.source_row_count(s)),
            )

        if failures:
            QMessageBox.warning(
                self, "Some files could not be loaded", "\n\n".join(failures[:8])
            )
        if added:
            self._status(f"Loaded {len(added)} source{'s' if len(added) > 1 else ''}")
            if open_first:
                self.open_source_tab(added[0].name)

    def remove_source(self, name: str) -> None:
        for index in reversed(range(self.tabs.count())):
            tab = self.tabs.widget(index)
            if isinstance(tab, ViewTab) and name in tab.source_names():
                self.close_tab(index)
        self.engine.unregister(name)
        self._sources = [s for s in self._sources if s.name != name]
        self.sources_panel.set_sources(self._sources)
        self._refresh_source_summary()
        self._status(f"Removed {name}")

    def reload_source(self, name: str) -> None:
        source = self._find_source(name)
        if source is None:
            return
        try:
            from ..core.sources import resolve_paths

            source.paths, source.fmt = resolve_paths(source.spec)
            self.engine.register(source)
        except SourceError as exc:
            QMessageBox.warning(self, "Reload failed", str(exc))
            return
        self.aux_runner.submit(
            f"count:{source.name}",
            lambda engine, s=source: ("rowcount", s.name, engine.source_row_count(s)),
        )
        for index in range(self.tabs.count()):
            tab = self.tabs.widget(index)
            if isinstance(tab, ViewTab) and name in tab.source_names():
                tab.refresh()
        self._status(f"Reloaded {name}")

    def _find_source(self, name: str) -> Source | None:
        return next((s for s in self._sources if s.name == name), None)

    def _refresh_source_summary(self) -> None:
        if not self._sources:
            self._source_summary.setText("")
            return
        files = sum(s.file_count for s in self._sources)
        self._source_summary.setText(
            f"{len(self._sources)} source{'s' if len(self._sources) != 1 else ''} · {files} files"
        )

    # ------------------------------------------------------------------- tabs

    def _add_tab(self, tab: ViewTab, title: str) -> None:
        if self.tabs.count() == 1 and self.tabs.widget(0) is self._welcome:
            self.tabs.removeTab(0)
            self.tabs.setTabsClosable(True)
        tab.statusChanged.connect(self._status)
        tab.inspectColumn.connect(self._on_inspect_column)
        tab.inspectRow.connect(self._on_inspect_row)
        tab.busyChanged.connect(self._busy.setVisible)
        tab.titleChanged.connect(lambda _t, w=tab: self._retitle(w))
        if isinstance(tab, (DatasetTab, StackedTab)):
            tab.openInConsole.connect(lambda sql: self.new_sql_tab(sql))
        if isinstance(tab, (DatasetTab, StackedTab)):
            tab.viewRefreshed.connect(lambda w=tab: self._reprofile(w))
        index = self.tabs.addTab(tab, title)
        self.tabs.setCurrentIndex(index)

    def _retitle(self, tab: ViewTab) -> None:
        index = self.tabs.indexOf(tab)
        if index >= 0:
            self.tabs.setTabText(index, tab.title)

    def open_source_tab(self, name: str) -> None:
        source = self._find_source(name)
        if source is None:
            return
        from ..core.query import from_source

        tab = DatasetTab(
            engine=self.engine,
            data_runner=self.data_runner,
            aux_runner=self.aux_runner,
            base=from_source(source.name),
            schema=source.schema,
            title=source.name,
            sources=[source.name],
        )
        self._add_tab(tab, source.name)

    def compare_sources(self, names: list[str] | None = None) -> None:
        names = list(names or [])
        if len(names) != 2:
            if len(self._sources) < 2:
                QMessageBox.information(
                    self, "Compare", "Load at least two sources to compare them."
                )
                return
            picker = SourcePicker(self._sources, "Compare two sources", 2, 2, self)
            picker.preselect(names)
            if picker.exec() != QDialog.DialogCode.Accepted:
                return
            names = picker.selected()
        left, right = self._find_source(names[0]), self._find_source(names[1])
        if left is None or right is None:
            return
        tab = CompareTab(
            engine=self.engine,
            data_runner=self.data_runner,
            aux_runner=self.aux_runner,
            left=left,
            right=right,
        )
        self._add_tab(tab, tab.title)

    def stack_sources(self, names: list[str] | None = None) -> None:
        names = list(names or [])
        if len(names) < 2:
            if len(self._sources) < 2:
                QMessageBox.information(
                    self, "Stack", "Load at least two sources to stack them."
                )
                return
            picker = SourcePicker(self._sources, "Stack sources", 2, None, self)
            picker.preselect(names)
            if picker.exec() != QDialog.DialogCode.Accepted:
                return
            names = picker.selected()
        sources = [s for name in names if (s := self._find_source(name)) is not None]
        if len(sources) < 2:
            return
        try:
            tab = StackedTab(
                engine=self.engine,
                data_runner=self.data_runner,
                aux_runner=self.aux_runner,
                sources=sources,
                title=f"Stack · {len(sources)} sources",
            )
        except Exception as exc:  # noqa: BLE001 - surfaced to the user
            QMessageBox.warning(self, "Could not stack these sources", str(exc))
            return
        self._add_tab(tab, tab.title)

    def new_sql_tab(self, sql: str = "") -> None:
        initial = sql if isinstance(sql, str) else ""
        if not initial and self._sources:
            initial = f'SELECT *\nFROM "{self._sources[0].name}"\nLIMIT 100'
        tab = SqlTab(
            engine=self.engine,
            data_runner=self.data_runner,
            aux_runner=self.aux_runner,
            initial_sql=initial,
        )
        self._add_tab(tab, "SQL")

    def close_tab(self, index: int) -> None:
        widget = self.tabs.widget(index)
        if widget is self._welcome:
            return
        if isinstance(widget, ViewTab):
            widget.teardown()
        self.tabs.removeTab(index)
        widget.deleteLater()
        if self.tabs.count() == 0:
            self.tabs.addTab(self._welcome, "Welcome")
            self.tabs.setTabsClosable(False)
            self.inspector.show_placeholder("Open a source to inspect its columns.")

    def current_tab(self) -> ViewTab | None:
        widget = self.tabs.currentWidget()
        return widget if isinstance(widget, ViewTab) else None

    def refresh_current(self) -> None:
        tab = self.current_tab()
        if tab is not None:
            tab.refresh()

    def _on_tab_changed(self, _index: int) -> None:
        tab = self.current_tab()
        if tab is None:
            self.inspector.show_placeholder("Open a source to inspect its columns.")
            return
        column = tab.current_column()
        if column is not None:
            self._on_inspect_column(column)
        else:
            self.inspector.show_placeholder("Select a cell to profile its column.")

    # -------------------------------------------------------------- inspector

    @Slot(object)
    def _on_inspect_column(self, column: Column | None) -> None:
        tab = self.current_tab()
        if column is None or tab is None:
            return
        base = tab.profile_base()
        if base is None:
            self.inspector.show_placeholder("This view cannot be profiled yet — run a query first.")
            return
        self._inspected = column
        self.inspector.show_loading(column)
        self.aux_runner.submit(
            "profile",
            lambda engine, b=base, c=column: ("profile", c, profile_column(engine, b, c)),
        )

    def _reprofile(self, tab: ViewTab) -> None:
        if tab is self.current_tab() and self._inspected is not None:
            self._on_inspect_column(self._inspected)

    @Slot(object, object)
    def _on_inspect_row(self, values: dict[str, Any] | None, schema) -> None:
        self.inspector.show_row(values, schema)

    def _on_inspector_filter(self, column: str, op_key: str, a: Any, b: Any) -> None:
        tab = self.current_tab()
        if tab is None or not hasattr(tab, "apply_inspector_filter"):
            self._status("This view does not support filters — use a SQL tab instead.")
            return
        tab.apply_inspector_filter(column, op_key, a, b)

    def _on_source_column_activated(self, source_name: str, column_name: str) -> None:
        tab = self.current_tab()
        if tab is None or source_name not in tab.source_names():
            self.open_source_tab(source_name)
            tab = self.current_tab()
        if tab is None:
            return
        column = tab.current_schema().get(column_name)
        if column is None:
            source = self._find_source(source_name)
            column = source.schema.get(column_name) if source else None
        if column is not None:
            self._on_inspect_column(column)

    # ---------------------------------------------------------------- results

    def _on_aux_result(self, _job_id: int, key: str, payload: Any) -> None:
        if not isinstance(payload, tuple) or not payload:
            return
        if payload[0] == "profile" and key == "profile":
            _, column, profile = payload
            if self._inspected is not None and column.name == self._inspected.name:
                self.inspector.show_profile(column, profile)
        elif payload[0] == "rowcount":
            self.sources_panel.update_counts()
            self._refresh_source_summary()
        elif payload[0] == "export":
            self._status(f"Exported to {payload[1]}")

    def _on_aux_error(self, _job_id: int, key: str, message: str) -> None:
        if key in ("profile",):
            self.inspector.show_placeholder(f"Could not profile this column: {message}")

    def _status(self, message: str) -> None:
        self._status_label.setText(message)

    # -------------------------------------------------------------- workspace

    def save_workspace(self, as_new: bool = False) -> None:
        path = self._workspace.path
        if as_new or path is None:
            chosen, _ = QFileDialog.getSaveFileName(
                self, "Save workspace", "workspace.pqview.json", WORKSPACE_FILTER
            )
            if not chosen:
                return
            path = Path(chosen)
        self._workspace.sources = list(self._sources)
        self._workspace.tabs = [
            widget.to_dict()
            for i in range(self.tabs.count())
            if isinstance(widget := self.tabs.widget(i), ViewTab)
        ]
        self._workspace.active_tab = self.tabs.currentIndex()
        try:
            saved = self._workspace.save(path)
        except OSError as exc:
            QMessageBox.warning(self, "Could not save workspace", str(exc))
            return
        self.setWindowTitle(f"{APP_NAME} — {saved.name}")
        self._status(f"Workspace saved to {saved}")

    def open_workspace(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open workspace", "", WORKSPACE_FILTER)
        if not path:
            return
        try:
            workspace, warnings = Workspace.load(path)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Could not open workspace", str(exc))
            return

        while self.tabs.count() and self.tabs.widget(0) is not self._welcome:
            self.close_tab(0)
        for source in list(self._sources):
            self.engine.unregister(source.name)
        self._sources = []

        for source in workspace.sources:
            try:
                self.engine.register(source)
                self._sources.append(source)
            except SourceError as exc:
                warnings.append(f"{source.name}: {exc}")
        self.sources_panel.set_sources(self._sources)
        self._refresh_source_summary()
        for source in self._sources:
            self.aux_runner.submit(
                f"count:{source.name}",
                lambda engine, s=source: ("rowcount", s.name, engine.source_row_count(s)),
            )

        for tab_data in workspace.tabs:
            self._restore_tab(tab_data)

        self._workspace = workspace
        self.setWindowTitle(f"{APP_NAME} — {workspace.name}")
        if warnings:
            QMessageBox.information(self, "Workspace opened with warnings", "\n\n".join(warnings[:8]))
        self._status(f"Opened workspace {workspace.name}")

    def _restore_tab(self, data: dict[str, Any]) -> None:
        kind = data.get("kind")
        names = data.get("sources") or []
        before = self.tabs.count()
        if kind == "dataset" and len(names) == 1:
            self.open_source_tab(names[0])
        elif kind == "compare" and len(names) == 2:
            self.compare_sources(names)
        elif kind == "stacked" and len(names) >= 2:
            self.stack_sources(names)
        elif kind == "sql":
            self.new_sql_tab(data.get("sql", ""))
        else:
            return
        if self.tabs.count() > before or kind == "dataset":
            tab = self.current_tab()
            if tab is not None and hasattr(tab, "apply_state"):
                try:
                    tab.apply_state(data)
                except Exception:  # noqa: BLE001 - a stale tab must not block the rest
                    pass
            if tab is not None and data.get("title"):
                tab.set_title(data["title"])

    # ------------------------------------------------------------------ misc

    def toggle_theme(self) -> None:
        self._theme_is_dark = not self._theme_is_dark
        self._apply_theme(DARK if self._theme_is_dark else LIGHT)

    def _apply_theme(self, new_theme) -> None:
        set_theme(new_theme)
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(new_theme.stylesheet())
        for i in range(self.tabs.count()):
            widget = self.tabs.widget(i)
            widget.update()
            for child in widget.findChildren(QWidget):
                child.update()
        self.sources_panel.set_sources(self._sources)

    def show_shortcuts(self) -> None:
        QMessageBox.information(
            self,
            "Keyboard shortcuts",
            "\n".join(
                [
                    "Ctrl+O          Open files",
                    "Ctrl+Shift+O    Open folder",
                    "Ctrl+D          Compare two sources",
                    "Ctrl+Shift+K    Stack several sources",
                    "Ctrl+T          New SQL tab",
                    "Ctrl+Return     Run SQL",
                    "F5              Refresh the current view",
                    "Ctrl+W          Close tab",
                    "Ctrl+1 / Ctrl+2 Toggle the side panels",
                    "Ctrl+J          Switch light / dark",
                    "Ctrl+C          Copy the selected cells",
                    "",
                    "Click a column header to sort; Shift-click to add a second sort key.",
                    "Right-click a cell to filter by its value.",
                    "Click a histogram bar or a value in the inspector to filter by it.",
                ]
            ),
        )

    def show_about(self) -> None:
        QMessageBox.about(
            self,
            f"About {APP_NAME}",
            f"<b>{APP_NAME}</b> {__version__}<br><br>"
            "A dynamic viewer for parquet files and dataframes.<br>"
            "Built on DuckDB, Apache Arrow and Qt.<br><br>"
            "Files are queried in place — nothing is copied into memory, "
            "so datasets larger than RAM open instantly.",
        )

    # ------------------------------------------------------------ drag & drop

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.add_paths(paths, open_first=True)
            event.acceptProposedAction()

    def closeEvent(self, event) -> None:
        for i in range(self.tabs.count()):
            widget = self.tabs.widget(i)
            if isinstance(widget, ViewTab):
                widget.teardown()
        self.data_runner.shutdown()
        self.aux_runner.shutdown()
        self.engine.close()
        super().closeEvent(event)


class _WelcomeWidget(QWidget):
    """What you see before anything is loaded."""

    def __init__(self, window: MainWindow) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(60, 60, 60, 60)
        layout.setSpacing(14)
        layout.addStretch(1)

        title = QLabel(APP_NAME)
        font = title.font()
        font.setPointSize(30)
        font.setBold(True)
        title.setFont(font)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        subtitle = QLabel("Drop parquet, CSV or JSON files here — or press ⌘/Ctrl+O")
        subtitle.setProperty("role", "dim")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(subtitle)

        detail = QLabel(
            "One file to explore it · two to diff them · many to watch a metric move across them.\n"
            "Files are read in place, so size is not a problem."
        )
        detail.setProperty("role", "faint")
        detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(detail)
        layout.addStretch(2)
