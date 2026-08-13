#!/usr/bin/env python3
"""Drive the real app headlessly and save screenshots of every mode.

Doubles as an end-to-end smoke test: it loads real files, applies filters,
profiles columns, diffs two datasets and stacks eight, then captures each
screen. Run with ``QT_QPA_PLATFORM=offscreen`` in a headless environment.

Usage::

    QT_QPA_PLATFORM=offscreen python scripts/screenshots.py sample_data screenshots
"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QEventLoop, QTimer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pqview.core.filters import Condition, Op  # noqa: E402
from pqview.ui.app import create_app  # noqa: E402
from pqview.ui.main_window import MainWindow  # noqa: E402


def settle(ms: int = 900) -> None:
    """Let queued queries finish and the UI repaint."""
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def shoot(window: MainWindow, out: Path, name: str) -> Path:
    settle(250)
    path = out / f"{name}.png"
    window.grab().save(str(path))
    print(f"  {path}")
    return path


def main() -> int:
    data = Path(sys.argv[1] if len(sys.argv) > 1 else "sample_data")
    out = Path(sys.argv[2] if len(sys.argv) > 2 else "screenshots")
    out.mkdir(parents=True, exist_ok=True)

    sales = sorted((data / "sales").glob("*.parquet"))
    if not sales:
        print(f"No sample data in {data}. Run scripts/gen_sample_data.py first.", file=sys.stderr)
        return 1

    app = create_app()
    window = MainWindow()
    window.resize(1680, 1000)
    window.show()
    settle(200)

    print("Screenshots:")
    shoot(window, out, "00-welcome")

    # ---------------------------------------------------------- single source
    window.add_paths([str(data / "sales")], open_first=True)
    settle(1400)
    tab = window.current_tab()
    tab.table.autosize_columns()
    shoot(window, out, "01-browse")

    # Profile a column, then filter from the grid.
    column = tab.current_schema().get("unit_price")
    window._on_inspect_column(column)
    settle(1200)
    shoot(window, out, "02-inspector-numeric")

    window._on_inspect_column(tab.current_schema().get("region"))
    settle(1000)
    shoot(window, out, "03-inspector-categorical")

    tab.filter_bar.add_condition(Condition("region", Op.IN, ["North", "West"]))
    tab.filter_bar.add_condition(Condition("unit_price", Op.GE, [60]))
    tab.filter_bar.add_condition(Condition("is_return", Op.IS_FALSE, []))
    settle(1500)
    tab.table.autosize_columns()
    shoot(window, out, "04-filtered")

    tab._sql_button.setChecked(True)
    settle(400)
    shoot(window, out, "05-sql-panel")
    tab._sql_button.setChecked(False)

    # -------------------------------------------------------------- comparing
    window.add_paths([str(data / "customers_v1.parquet"), str(data / "customers_v2.parquet")])
    settle(900)
    window.compare_sources(["customers_v1", "customers_v2"])
    settle(2200)
    shoot(window, out, "06-compare-summary")

    compare = window.current_tab()
    compare._tabs.setCurrentIndex(1)
    settle(1600)
    compare.table.autosize_columns()
    shoot(window, out, "07-compare-rows")

    # --------------------------------------------------------------- stacking
    window.add_paths([str(p) for p in sales])
    settle(1800)
    names = [s.name for s in window._sources if s.name.startswith("sales_2024")]
    window.stack_sources(names)
    settle(2500)
    stacked = window.current_tab()
    index = stacked._agg.findData("avg")
    if index >= 0:
        stacked._agg.setCurrentIndex(index)
    index = stacked._column.findData("unit_price")
    if index >= 0:
        stacked._column.setCurrentIndex(index)
    settle(2000)
    stacked.dataset.table.autosize_columns()
    shoot(window, out, "08-stacked-trend")

    index = stacked._split.findData("channel")
    if index >= 0:
        stacked._split.setCurrentIndex(index)
    settle(2000)
    shoot(window, out, "09-stacked-split")

    # ------------------------------------------------------------- wide table
    wide = data / "wide_metrics.parquet"
    if wide.exists():
        window.add_paths([str(wide)], open_first=True)
        settle(1500)
        window.current_tab().table.autosize_columns()
        shoot(window, out, "10-wide")

    # -------------------------------------------------------------- SQL + light
    window.new_sql_tab(
        "SELECT region, channel,\n"
        "       count(*) AS orders,\n"
        "       round(avg(unit_price), 2) AS avg_price,\n"
        "       round(sum(quantity * unit_price), 2) AS revenue\n"
        "FROM sales\nGROUP BY 1, 2\nORDER BY revenue DESC"
    )
    settle(1800)
    window.current_tab().table.autosize_columns()
    shoot(window, out, "11-sql")

    window.toggle_theme()
    settle(700)
    shoot(window, out, "12-light-theme")
    window.toggle_theme()

    window.close()
    app.processEvents()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
