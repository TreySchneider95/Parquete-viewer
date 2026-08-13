"""End-to-end checks that drive the real widgets on an offscreen display.

These exercise the parts that pure-core tests cannot reach: the paged model's
interaction with the query threads, filters arriving from the UI, and each tab
type actually constructing and loading.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtCore import QEventLoop, QTimer  # noqa: E402

from pqview.core.filters import Condition, Op  # noqa: E402


def settle(ms: int = 400) -> None:
    """Run the event loop long enough for background queries to land."""
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def wait_until(predicate, timeout_ms: int = 8000, step_ms: int = 60) -> bool:
    waited = 0
    while waited < timeout_ms:
        if predicate():
            return True
        settle(step_ms)
        waited += step_ms
    return predicate()


@pytest.fixture(scope="session")
def qapp():
    from pqview.ui.app import create_app

    app = create_app([])
    yield app
    app.processEvents()


@pytest.fixture
def window(qapp, tmp_path):
    from pqview.ui.main_window import MainWindow

    win = MainWindow()
    win.resize(1400, 900)
    win.show()
    settle(80)
    yield win
    win.close()
    settle(80)


class TestBrowsing:
    def test_loading_a_source_opens_a_populated_tab(self, window, people_path: Path):
        window.add_paths([str(people_path)], open_first=True)
        tab = window.current_tab()
        assert tab is not None
        assert wait_until(lambda: tab.model.row_count == 5)
        assert tab.model.count_is_exact
        assert tab.model.columnCount() == 7

    def test_cells_render_through_the_model(self, window, people_path: Path):
        window.add_paths([str(people_path)], open_first=True)
        tab = window.current_tab()
        wait_until(lambda: tab.model.row_count == 5)
        wait_until(lambda: tab.model.raw_row(0) is not None)
        names = [tab.model.raw_value(r, 1) for r in range(5)]
        assert "ada" in names
        # The null name renders as the null glyph, not as "None".
        null_row = names.index(None)
        assert tab.model.data(tab.model.index(null_row, 1)) == "∅"

    def test_filtering_updates_the_row_count(self, window, people_path: Path):
        window.add_paths([str(people_path)], open_first=True)
        tab = window.current_tab()
        wait_until(lambda: tab.model.row_count == 5)
        tab.filter_bar.add_condition(Condition("score", Op.GE, [20]))
        assert wait_until(lambda: tab.model.row_count == 3)

    def test_disabling_a_filter_restores_the_rows(self, window, people_path: Path):
        window.add_paths([str(people_path)], open_first=True)
        tab = window.current_tab()
        wait_until(lambda: tab.model.row_count == 5)
        condition = Condition("score", Op.GE, [20])
        tab.filter_bar.add_condition(condition)
        wait_until(lambda: tab.model.row_count == 3)
        tab.filter_bar._toggle(condition)
        assert wait_until(lambda: tab.model.row_count == 5)

    def test_sorting_reorders_rows(self, window, people_path: Path):
        window.add_paths([str(people_path)], open_first=True)
        tab = window.current_tab()
        wait_until(lambda: tab.model.row_count == 5)
        tab._on_sort("score", False)
        wait_until(lambda: tab.model.raw_row(0) is not None)
        assert tab.model.raw_row(0)["score"] == 10.5

    def test_hiding_a_column_narrows_the_grid(self, window, people_path: Path):
        window.add_paths([str(people_path)], open_first=True)
        tab = window.current_tab()
        wait_until(lambda: tab.model.row_count == 5)
        before = tab.model.columnCount()
        tab._hide_column("tags")
        wait_until(lambda: tab.model.columnCount() == before - 1)
        assert "tags" not in tab.model.result_schema.names

    def test_autosized_columns_fit_their_contents(self, window, people_path: Path):
        """Columns must be measured with the font that is actually painted.

        The stylesheet sets a font-size on QWidget, which overrides setFont();
        measuring with the widget's own metrics silently sizes every column too
        narrow and elides values that would otherwise fit.
        """
        from PySide6.QtGui import QFontMetrics

        from pqview.ui.theme import mono_font

        window.add_paths([str(people_path)], open_first=True)
        tab = window.current_tab()
        wait_until(lambda: tab.model.row_count == 5)
        wait_until(lambda: tab.model.raw_row(0) is not None)
        tab.table.autosize_columns()

        metrics = QFontMetrics(mono_font())
        for col in range(tab.model.columnCount()):
            text = tab.model.data(tab.model.index(0, col))
            if not text or text == "⋯":
                continue
            assert metrics.horizontalAdvance(text) + 12 <= tab.table.columnWidth(col), (
                f"column {tab.model.result_schema[col].name} is too narrow for {text!r}"
            )

    def test_filter_chips_are_laid_out_side_by_side(self, window, people_path: Path):
        window.add_paths([str(people_path)], open_first=True)
        tab = window.current_tab()
        wait_until(lambda: tab.model.row_count == 5)
        for condition in (
            Condition("score", Op.GE, [1]),
            Condition("name", Op.NOT_NULL),
            Condition("active", Op.IS_TRUE),
        ):
            tab.filter_bar.add_condition(condition)
        settle(200)
        chips = tab.filter_bar._chips
        assert len(chips) == 3
        # Every chip must get real geometry and must not overlap its neighbour.
        rects = [c.geometry() for c in chips]
        assert all(r.width() > 20 for r in rects)
        for a, b in zip(rects, rects[1:], strict=False):
            assert a.right() < b.left()


class TestProfiling:
    def test_inspector_profiles_the_selected_column(self, window, people_path: Path):
        window.add_paths([str(people_path)], open_first=True)
        tab = window.current_tab()
        wait_until(lambda: tab.model.row_count == 5)
        column = tab.current_schema().get("score")
        window._on_inspect_column(column)
        assert wait_until(lambda: window.inspector._column_tab._column is column)

    def test_profile_follows_the_filter(self, window, people_path: Path):
        window.add_paths([str(people_path)], open_first=True)
        tab = window.current_tab()
        wait_until(lambda: tab.model.row_count == 5)
        tab.filter_bar.add_condition(Condition("score", Op.GE, [20]))
        wait_until(lambda: tab.model.row_count == 3)
        base = tab.profile_base()
        assert "WHERE" in base


class TestOtherTabs:
    def test_compare_tab_loads(self, window, people_path: Path, people_v2_path: Path):
        window.add_paths([str(people_path), str(people_v2_path)])
        names = [s.name for s in window._sources]
        window.compare_sources(names[:2])
        tab = window.current_tab()
        assert tab is not None
        assert wait_until(lambda: tab.model.row_count > 0, timeout_ms=10000)
        assert tab.profile_base() is not None

    def test_stacked_tab_loads_and_charts(self, window, snapshots_dir: Path):
        paths = sorted(str(p) for p in snapshots_dir.glob("*.parquet"))
        window.add_paths(paths)
        names = [s.name for s in window._sources]
        window.stack_sources(names)
        tab = window.current_tab()
        assert tab is not None
        assert wait_until(lambda: tab.dataset.model.row_count == 9, timeout_ms=10000)
        assert wait_until(lambda: bool(tab.chart._labels), timeout_ms=10000)
        assert len(tab.chart._labels) == 3
        # The internal ordering column is hidden from the grid.
        assert "__source_index" not in tab.dataset.model.result_schema.names
        assert "__source" in tab.dataset.model.result_schema.names

    def test_sql_tab_runs_a_query(self, window, people_path: Path):
        window.add_paths([str(people_path)])
        name = window._sources[0].name
        window.new_sql_tab(f'SELECT id, score FROM "{name}" WHERE score >= 20')
        tab = window.current_tab()
        assert wait_until(lambda: tab.model.row_count == 3, timeout_ms=10000)
        assert tab.model.result_schema.names == ["id", "score"]

    def test_sql_error_is_reported_not_raised(self, window):
        window.new_sql_tab("SELECT * FROM nope_does_not_exist")
        tab = window.current_tab()
        assert wait_until(lambda: "⚠" in tab._status.text(), timeout_ms=10000)


class TestSourceLifecycle:
    def test_removing_a_source_closes_its_tabs(self, window, people_path: Path):
        window.add_paths([str(people_path)], open_first=True)
        name = window._sources[0].name
        wait_until(lambda: window.current_tab() is not None)
        window.remove_source(name)
        settle(120)
        assert window._sources == []
        assert window.current_tab() is None

    def test_two_tabs_over_one_source_do_not_cross_talk(self, window, people_path: Path):
        window.add_paths([str(people_path)], open_first=True)
        name = window._sources[0].name
        window.open_source_tab(name)
        first = window.tabs.widget(0)
        second = window.tabs.widget(1)
        wait_until(lambda: first.model.row_count == 5 and second.model.row_count == 5)
        second.filter_bar.add_condition(Condition("score", Op.GE, [20]))
        assert wait_until(lambda: second.model.row_count == 3)
        # Filtering one tab must not disturb the other, even though they share
        # a query runner.
        settle(300)
        assert first.model.row_count == 5

    def test_theme_switch_does_not_break_anything(self, window, people_path: Path):
        window.add_paths([str(people_path)], open_first=True)
        tab = window.current_tab()
        wait_until(lambda: tab.model.row_count == 5)
        window.toggle_theme()
        settle(120)
        window.toggle_theme()
        settle(120)
        assert tab.model.row_count == 5


class TestUnsupportedInput:
    def test_a_broken_file_reports_and_keeps_going(self, window, tmp_path, monkeypatch):
        from PySide6.QtWidgets import QMessageBox

        warned: list[str] = []
        monkeypatch.setattr(
            QMessageBox, "warning", lambda *args, **kwargs: warned.append(args[2])
        )
        junk = tmp_path / "broken.parquet"
        junk.write_text("definitely not parquet")
        window.add_paths([str(junk)])
        assert warned and "broken" in warned[0]
        assert window._sources == []


def test_source_names_are_unique(window, tmp_path, people_path: Path):
    """Loading the same file twice must not collide in the DuckDB catalog."""
    window.add_paths([str(people_path), str(people_path)])
    names = [s.name for s in window._sources]
    assert len(names) == len(set(names)) == 2
