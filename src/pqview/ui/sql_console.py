"""A SQL console tab.

Results come back through the same paged model as everywhere else, so a query
returning 50 million rows opens as fast as one returning 50. Anything the
visual filters cannot express can be written here, and any view's generated SQL
can be sent straight into it.
"""

from __future__ import annotations

import re
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QKeySequence,
    QShortcut,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..core.engine import Engine
from ..core.formatting import human_count, human_ms
from ..core.query import QuerySpec, from_sql
from ..core.schema import Column, Schema
from .async_query import QueryRunner
from .table_model import PagedTableModel
from .table_view import DataTableView
from .theme import mono_font, theme
from .view_tab import ViewTab

__all__ = ["SqlTab", "SqlHighlighter"]

_KEYWORDS = """
select from where group by order having limit offset join left right inner outer full cross
on as union all distinct with case when then else end and or not in is null asc desc
create replace view table insert into values update delete set drop exists between like ilike
sum count avg min max median quantile stddev over partition window row_number rank dense_rank
lag lead first last cast try_cast interval date timestamp using qualify sample pivot unpivot
describe summarize explain copy to format header
""".split()

_STATEMENT_START = re.compile(r"^\s*(select|with|describe|summarize|explain|pivot|unpivot|from)\b", re.IGNORECASE)


class SqlHighlighter(QSyntaxHighlighter):
    """Minimal SQL colouring - keywords, strings, numbers, comments."""

    def __init__(self, document: QTextDocument) -> None:
        super().__init__(document)
        t = theme()

        self._keyword = QTextCharFormat()
        self._keyword.setForeground(QColor(t.violet))
        self._keyword.setFontWeight(QFont.Weight.DemiBold)

        self._string = QTextCharFormat()
        self._string.setForeground(QColor(t.green))

        self._number = QTextCharFormat()
        self._number.setForeground(QColor(t.cyan))

        self._comment = QTextCharFormat()
        self._comment.setForeground(QColor(t.text_faint))
        self._comment.setFontItalic(True)

        self._identifier = QTextCharFormat()
        self._identifier.setForeground(QColor(t.amber))

        self._keyword_re = re.compile(
            r"\b(" + "|".join(sorted(set(_KEYWORDS), key=len, reverse=True)) + r")\b",
            re.IGNORECASE,
        )
        self._rules = [
            (re.compile(r"\"[^\"]*\""), self._identifier),
            (re.compile(r"'[^']*'"), self._string),
            (re.compile(r"\b\d+(\.\d+)?\b"), self._number),
            (re.compile(r"--[^\n]*"), self._comment),
        ]

    def highlightBlock(self, text: str) -> None:  # noqa: N802 - Qt naming
        for match in self._keyword_re.finditer(text):
            self.setFormat(match.start(), match.end() - match.start(), self._keyword)
        for pattern, fmt in self._rules:
            for match in pattern.finditer(text):
                self.setFormat(match.start(), match.end() - match.start(), fmt)


class SqlEditor(QPlainTextEdit):
    """Editor that runs on Ctrl+Enter and indents sensibly."""

    runRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFont(mono_font(11))
        self.setTabStopDistance(28)
        self.setPlaceholderText(
            "SELECT * FROM your_source WHERE …\n\nCtrl+Enter to run.  "
            "Every loaded source is available as a table by name."
        )
        self._highlighter = SqlHighlighter(self.document())

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and event.modifiers() & (
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier
        ):
            self.runRequested.emit()
            return
        super().keyPressEvent(event)


class SqlTab(ViewTab):
    """SQL in, a paged result grid out."""

    kind = "sql"

    def __init__(
        self,
        *,
        engine: Engine,
        data_runner: QueryRunner,
        aux_runner: QueryRunner,
        title: str = "SQL",
        initial_sql: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(title, parent)
        self._engine = engine
        self._data_runner = data_runner
        self._aux_runner = aux_runner
        self._schema = Schema()
        self._last_sql: str | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        root.addWidget(splitter, 1)

        editor_host = QWidget()
        editor_layout = QVBoxLayout(editor_host)
        editor_layout.setContentsMargins(10, 8, 10, 8)
        editor_layout.setSpacing(6)

        self.editor = SqlEditor()
        self.editor.setPlainText(initial_sql)
        self.editor.runRequested.connect(self.run)
        editor_layout.addWidget(self.editor, 1)

        controls = QHBoxLayout()
        run = QPushButton("Run  ⌃↵")
        run.setProperty("accent", "true")
        run.clicked.connect(self.run)
        controls.addWidget(run)

        explain = QPushButton("Explain")
        explain.clicked.connect(self.explain)
        controls.addWidget(explain)

        self._status = QLabel("")
        self._status.setProperty("role", "faint")
        controls.addWidget(self._status, 1)
        editor_layout.addLayout(controls)

        editor_host.setMinimumHeight(120)
        splitter.addWidget(editor_host)

        self.model = PagedTableModel(data_runner, self)
        self.table = DataTableView()
        self.table.setModel(self.model)
        self.table.cellSelected.connect(self._on_cell_selected)
        splitter.addWidget(self.table)
        splitter.setSizes([190, 520])

        self.model.countChanged.connect(self._on_count)
        self.model.errorRaised.connect(self._on_error)
        self.model.queryTimed.connect(
            lambda ms: self._status.setText(f"{self._status.text().split('·')[0].strip()} · {human_ms(ms)}")
        )
        self.model.loadingChanged.connect(self.busyChanged)

        aux_runner.resultReady.connect(self._on_aux_result)
        aux_runner.errorRaised.connect(self._on_aux_error)

        QShortcut(QKeySequence("Ctrl+Return"), self, self.run)
        if initial_sql:
            self.run()

    # --------------------------------------------------------------- running

    def sql_text(self) -> str:
        cursor = self.editor.textCursor()
        selected = cursor.selectedText().replace(" ", "\n").strip()
        return selected or self.editor.toPlainText().strip()

    def run(self) -> None:
        sql = self.sql_text().rstrip(";")
        if not sql:
            return
        self._status.setText("Running…")
        if _STATEMENT_START.match(sql):
            self._aux_runner.submit(
                f"sqlschema:{id(self)}",
                lambda engine, s=sql: ("schema", s, engine.schema_of_sql(s)),
            )
        else:
            self._aux_runner.submit(
                f"sqlexec:{id(self)}",
                lambda engine, s=sql: ("exec", s, engine.execute(s)),
            )

    def explain(self) -> None:
        sql = self.sql_text().rstrip(";")
        if not sql:
            return
        self._aux_runner.submit(
            f"sqlexplain:{id(self)}",
            lambda engine, s=sql: ("explain", s, engine.explain(s)),
        )

    def _on_aux_result(self, _job_id: int, key: str, payload: Any) -> None:
        if not key.endswith(f":{id(self)}") or not isinstance(payload, tuple):
            return
        kind = payload[0]
        if kind == "schema":
            _, sql, schema = payload
            self._schema = schema
            self._last_sql = sql
            spec = QuerySpec(base=from_sql(sql, "q"))
            self.model.set_query(spec, schema)
            self.set_title(_title_for(sql))
        elif kind == "exec":
            self._status.setText("Statement executed.")
        elif kind == "explain":
            _, _, plan = payload
            self._status.setText("Query plan shown in the editor pane.")
            self.editor.setPlainText(self.sql_text() + "\n\n/*\n" + plan + "\n*/")

    def _on_aux_error(self, _job_id: int, key: str, message: str) -> None:
        if key.endswith(f":{id(self)}"):
            self._on_error(message)

    def _on_count(self, rows: int, exact: bool) -> None:
        prefix = "" if exact else "≥ "
        self._status.setText(f"{prefix}{human_count(rows)} rows")
        self.statusChanged.emit(f"{prefix}{rows:,} rows")

    def _on_error(self, message: str) -> None:
        self._status.setText(f"⚠ {message}")
        self._status.setToolTip(message)
        self.statusChanged.emit(message)

    def _on_cell_selected(self, row: int, col: int) -> None:
        schema = self.model.result_schema
        if 0 <= col < len(schema):
            self.inspectColumn.emit(schema[col])
        self.inspectRow.emit(self.model.raw_row(row), schema)

    # ------------------------------------------------------------------ state

    def current_schema(self) -> Schema:
        return self.model.result_schema

    def current_column(self) -> Column | None:
        index = self.table.currentIndex()
        schema = self.model.result_schema
        if index.isValid() and index.column() < len(schema):
            return schema[index.column()]
        return None

    def profile_base(self) -> str | None:
        return from_sql(self._last_sql, "q") if self._last_sql else None

    def to_dict(self) -> dict[str, Any]:
        data = super().to_dict()
        data["sql"] = self.editor.toPlainText()
        return data

    def apply_state(self, data: dict[str, Any]) -> None:
        self.editor.setPlainText(data.get("sql", ""))

    def teardown(self) -> None:
        for key in ("sqlschema", "sqlexec", "sqlexplain"):
            self._aux_runner.cancel_key(f"{key}:{id(self)}")


def _title_for(sql: str) -> str:
    match = re.search(r"\bfrom\s+\"?([A-Za-z0-9_.]+)", sql, re.IGNORECASE)
    return f"SQL · {match.group(1)}" if match else "SQL"
