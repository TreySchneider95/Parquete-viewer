"""Small painted charts.

These are deliberately hand-painted rather than pulled from a charting
library: they are tiny, they need to match the app's theme exactly, and - most
importantly - they are *interactive filters*. Clicking a histogram bar or a
category row adds the corresponding predicate to the current view.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from ..core.formatting import format_value, human_count
from ..core.profile import Bucket
from .theme import theme

__all__ = ["HistogramChart", "CategoryBars", "TrendChart", "NullMeter"]


def _label_font(size: int = 9) -> QFont:
    font = QFont()
    font.setPointSize(size)
    return font


class HistogramChart(QWidget):
    """Distribution bars. Clicking a bar emits the range it covers."""

    rangeSelected = Signal(object, object)  # lo, hi (inclusive of lo, exclusive of hi)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._buckets: list[Bucket] = []
        self._hover = -1
        self.setMouseTracking(True)
        self.setMinimumHeight(96)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_buckets(self, buckets: list[Bucket]) -> None:
        self._buckets = buckets or []
        self._hover = -1
        self.update()

    # ----------------------------------------------------------------- layout

    def _plot_rect(self) -> QRect:
        return QRect(2, 4, max(self.width() - 4, 1), max(self.height() - 20, 1))

    def _bar_at(self, pos: QPoint) -> int:
        if not self._buckets:
            return -1
        plot = self._plot_rect()
        if not plot.adjusted(0, 0, 0, 14).contains(pos):
            return -1
        index = int((pos.x() - plot.left()) / max(plot.width(), 1) * len(self._buckets))
        return index if 0 <= index < len(self._buckets) else -1

    # ------------------------------------------------------------------ paint

    def paintEvent(self, event) -> None:
        t = theme()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        if not self._buckets:
            painter.setPen(QColor(t.text_faint))
            painter.setFont(_label_font(10))
            painter.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), "no distribution")
            return

        plot = self._plot_rect()
        peak = max((b.count for b in self._buckets), default=0)
        n = len(self._buckets)
        slot = plot.width() / n

        painter.setPen(QPen(QColor(t.border), 1))
        painter.drawLine(plot.left(), plot.bottom(), plot.right(), plot.bottom())

        for i, bucket in enumerate(self._buckets):
            left = plot.left() + i * slot
            width = max(slot - 1.5, 1.0)
            height = 0 if peak == 0 else (bucket.count / peak) * (plot.height() - 3)
            if bucket.count and height < 2:
                height = 2  # never let a non-empty bucket vanish
            rect = QRect(
                int(left), int(plot.bottom() - height), max(int(width), 1), int(height)
            )
            hovered = i == self._hover
            painter.fillRect(rect, QColor(t.accent if hovered else t.accent_dim))

        painter.setFont(_label_font(8))
        painter.setPen(QColor(t.text_faint))
        metrics = QFontMetrics(painter.font())
        low = _edge_label(self._buckets[0].lo)
        high = _edge_label(self._buckets[-1].hi)
        base = QRect(plot.left(), plot.bottom() + 3, plot.width(), 14)
        painter.drawText(base, int(Qt.AlignmentFlag.AlignLeft), metrics.elidedText(
            low, Qt.TextElideMode.ElideRight, plot.width() // 2 - 4))
        painter.drawText(base, int(Qt.AlignmentFlag.AlignRight), metrics.elidedText(
            high, Qt.TextElideMode.ElideRight, plot.width() // 2 - 4))

    # ------------------------------------------------------------ interaction

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        index = self._bar_at(event.pos())
        if index != self._hover:
            self._hover = index
            self.update()
        if index >= 0:
            bucket = self._buckets[index]
            QToolTip.showText(
                event.globalPos(),
                f"{bucket.label}\n{human_count(bucket.count)} rows",
                self,
            )

    def leaveEvent(self, event) -> None:
        self._hover = -1
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        index = self._bar_at(event.pos())
        if index >= 0 and event.button() == Qt.MouseButton.LeftButton:
            bucket = self._buckets[index]
            self.rangeSelected.emit(bucket.lo, bucket.hi)


def _edge_label(value: Any) -> str:
    if isinstance(value, dt.datetime):
        return value.strftime("%Y-%m-%d")
    return format_value(value)


class CategoryBars(QWidget):
    """Top values as labelled bars. Clicking a row emits that value."""

    valueSelected = Signal(object)

    ROW_HEIGHT = 20

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._entries: list[tuple[Any, int]] = []
        self._total = 0
        self._hover = -1
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_values(self, entries: list[tuple[Any, int]], total: int) -> None:
        self._entries = entries or []
        self._total = total or sum(n for _, n in self._entries)
        self._hover = -1
        self.setMinimumHeight(max(self.ROW_HEIGHT * len(self._entries), 24))
        self.updateGeometry()
        self.update()

    def _row_at(self, pos: QPoint) -> int:
        index = pos.y() // self.ROW_HEIGHT
        return index if 0 <= index < len(self._entries) else -1

    def paintEvent(self, event) -> None:
        t = theme()
        painter = QPainter(self)
        if not self._entries:
            painter.setPen(QColor(t.text_faint))
            painter.setFont(_label_font(10))
            painter.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), "no values")
            return

        peak = max((n for _, n in self._entries), default=1) or 1
        painter.setFont(_label_font(10))
        metrics = QFontMetrics(painter.font())
        count_width = metrics.horizontalAdvance("8888.8K  100%") + 8
        label_width = max(int(self.width() * 0.38), 70)

        for i, (value, count) in enumerate(self._entries):
            top = i * self.ROW_HEIGHT
            row = QRect(0, top, self.width(), self.ROW_HEIGHT)
            if i == self._hover:
                painter.fillRect(row, QColor(t.raised))

            bar_left = label_width + 6
            bar_area = max(self.width() - bar_left - count_width - 4, 10)
            width = int(bar_area * (count / peak))
            painter.fillRect(
                QRect(bar_left, top + 4, max(width, 1), self.ROW_HEIGHT - 8),
                QColor(t.accent if i == self._hover else t.accent_dim),
            )

            is_null = value is None
            painter.setPen(QColor(t.text_faint if is_null else t.text_dim))
            text = "∅ null" if is_null else format_value(value)
            painter.drawText(
                QRect(6, top, label_width, self.ROW_HEIGHT),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                metrics.elidedText(text, Qt.TextElideMode.ElideRight, label_width - 8),
            )

            share = (count / self._total * 100) if self._total else 0
            painter.setPen(QColor(t.text_faint))
            painter.drawText(
                QRect(self.width() - count_width - 2, top, count_width, self.ROW_HEIGHT),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                f"{human_count(count)}  {share:.0f}%",
            )

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        index = self._row_at(event.pos())
        if index != self._hover:
            self._hover = index
            self.update()
        if index >= 0:
            value, count = self._entries[index]
            label = "null" if value is None else format_value(value)
            QToolTip.showText(event.globalPos(), f"{label}\n{count:,} rows — click to filter", self)

    def leaveEvent(self, event) -> None:
        self._hover = -1
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        index = self._row_at(event.pos())
        if index >= 0 and event.button() == Qt.MouseButton.LeftButton:
            self.valueSelected.emit(self._entries[index][0])


class TrendChart(QWidget):
    """A value per source (optionally several series), for stacked mode."""

    pointSelected = Signal(str)  # the label that was clicked

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._labels: list[str] = []
        self._short_labels: list[str] = []
        self._series: dict[str, list[float | None]] = {}
        self._title = ""
        self._hover = -1
        self.setMouseTracking(True)
        self.setMinimumHeight(190)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_data(self, labels: list[str], series: dict[str, list[float | None]], title: str = "") -> None:
        self._labels = labels
        self._short_labels = _strip_common_prefix(labels)
        self._series = series
        self._title = title
        self._hover = -1
        self.update()

    def _plot_rect(self) -> QRect:
        left = 64
        bottom = 26
        top = 22 if self._title else 10
        legend = 18 if len(self._series) > 1 else 0
        return QRect(
            left,
            top,
            max(self.width() - left - 12, 1),
            max(self.height() - top - bottom - legend, 1),
        )

    def _index_at(self, pos: QPoint) -> int:
        if not self._labels:
            return -1
        plot = self._plot_rect()
        if not plot.contains(pos.x(), min(max(pos.y(), plot.top()), plot.bottom())):
            return -1
        n = len(self._labels)
        if n == 1:
            return 0
        step = plot.width() / max(n - 1, 1)
        index = round((pos.x() - plot.left()) / step)
        return int(index) if 0 <= index < n else -1

    def paintEvent(self, event) -> None:
        t = theme()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        if not self._labels or not self._series:
            painter.setPen(QColor(t.text_faint))
            painter.setFont(_label_font(10))
            painter.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter),
                             "choose a metric to see how it moves across sources")
            return

        if self._title:
            painter.setFont(_label_font(10))
            painter.setPen(QColor(t.text_dim))
            painter.drawText(QRect(8, 2, self.width() - 16, 16),
                             int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                             self._title)

        plot = self._plot_rect()
        values = [v for vals in self._series.values() for v in vals if v is not None]
        if not values:
            return
        lo, hi = min(values), max(values)
        if lo == hi:
            lo, hi = (lo - 1, hi + 1) if lo else (0.0, 1.0)
        lo = min(lo, 0.0) if lo > 0 and lo < (hi - lo) else lo  # include zero when it is close
        span = hi - lo or 1.0

        def y_for(value: float) -> float:
            return plot.bottom() - (value - lo) / span * plot.height()

        # Gridlines and y labels
        painter.setFont(_label_font(8))
        for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
            value = lo + span * frac
            y = y_for(value)
            painter.setPen(QPen(QColor(t.grid_line), 1))
            painter.drawLine(plot.left(), int(y), plot.right(), int(y))
            painter.setPen(QColor(t.text_faint))
            painter.drawText(
                QRect(2, int(y) - 8, plot.left() - 8, 16),
                int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                _tick(value),
            )

        n = len(self._labels)
        step = plot.width() / max(n - 1, 1) if n > 1 else 0

        def x_for(i: int) -> float:
            return plot.left() + (i * step if n > 1 else plot.width() / 2)

        if self._hover >= 0:
            painter.setPen(QPen(QColor(t.border_strong), 1, Qt.PenStyle.DashLine))
            painter.drawLine(int(x_for(self._hover)), plot.top(), int(x_for(self._hover)), plot.bottom())

        colors = [t.accent, t.green, t.amber, t.violet, t.cyan, t.red]
        for s, vals in enumerate(self._series.values()):
            color = QColor(colors[s % len(colors)])
            painter.setPen(QPen(color, 2))
            previous: tuple[float, float] | None = None
            for i, value in enumerate(vals):
                if value is None:
                    previous = None
                    continue
                point = (x_for(i), y_for(value))
                if previous is not None:
                    painter.drawLine(int(previous[0]), int(previous[1]), int(point[0]), int(point[1]))
                previous = point
            painter.setBrush(color)
            painter.setPen(QPen(color, 1))
            for i, value in enumerate(vals):
                if value is None:
                    continue
                radius = 4 if i == self._hover else 2.5
                painter.drawEllipse(QPoint(int(x_for(i)), int(y_for(value))), int(radius), int(radius))

        # X labels: thin them out when they would collide.
        painter.setFont(_label_font(8))
        painter.setPen(QColor(t.text_faint))
        metrics = QFontMetrics(painter.font())
        stride = max(1, int(n / max(1, plot.width() // 62)))
        for i, label in enumerate(self._short_labels or self._labels):
            if i % stride and i != n - 1:
                continue
            x = x_for(i)
            rect = QRect(int(x - 40), plot.bottom() + 5, 80, 14)
            painter.drawText(
                rect,
                int(Qt.AlignmentFlag.AlignCenter),
                metrics.elidedText(label, Qt.TextElideMode.ElideMiddle, 78),
            )

        if len(self._series) > 1:
            painter.setFont(_label_font(8))
            x = plot.left()
            y = self.height() - 14
            for s, name in enumerate(self._series):
                color = QColor(colors[s % len(colors)])
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawEllipse(QPoint(int(x) + 4, y), 3, 3)
                painter.setPen(QColor(t.text_dim))
                text = metrics.elidedText(str(name), Qt.TextElideMode.ElideRight, 110)
                painter.drawText(QRect(int(x) + 12, y - 8, 120, 16),
                                 int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), text)
                x += 20 + metrics.horizontalAdvance(text)
                if x > self.width() - 60:
                    break

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        index = self._index_at(event.pos())
        if index != self._hover:
            self._hover = index
            self.update()
        if index >= 0:
            lines = [self._labels[index]]
            for name, vals in self._series.items():
                value = vals[index] if index < len(vals) else None
                prefix = f"{name}: " if len(self._series) > 1 else ""
                lines.append(f"{prefix}{'—' if value is None else format_value(value)}")
            QToolTip.showText(event.globalPos(), "\n".join(lines), self)

    def leaveEvent(self, event) -> None:
        self._hover = -1
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        index = self._index_at(event.pos())
        if index >= 0:
            self.pointSelected.emit(self._labels[index])


def _strip_common_prefix(labels: list[str]) -> list[str]:
    """Drop a shared prefix so axis ticks read "01, 02, 03", not "sales_2024_01…".

    Only applied when several labels share a substantial prefix; the full label
    is still what tooltips and click-to-filter use.
    """
    if len(labels) < 2:
        return list(labels)
    prefix = labels[0]
    for label in labels[1:]:
        while prefix and not label.startswith(prefix):
            prefix = prefix[:-1]
        if not prefix:
            return list(labels)
    shortest = min(len(x) for x in labels)
    if len(prefix) < 3 or len(prefix) >= shortest:
        return list(labels)
    return [label[len(prefix):].lstrip("_-. ") or label for label in labels]


def _tick(value: float) -> str:
    magnitude = abs(value)
    if magnitude >= 1_000_000_000:
        return f"{value / 1e9:.1f}B"
    if magnitude >= 1_000_000:
        return f"{value / 1e6:.1f}M"
    if magnitude >= 1_000:
        return f"{value / 1e3:.1f}K"
    if magnitude >= 10:
        return f"{value:.0f}"
    if magnitude == 0:
        return "0"
    return f"{value:.3g}"


class NullMeter(QWidget):
    """A slim filled/null ratio bar."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fraction = 0.0
        self.setFixedHeight(6)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_fraction(self, null_fraction: float) -> None:
        self._fraction = max(0.0, min(1.0, null_fraction))
        self.update()

    def paintEvent(self, event) -> None:
        t = theme()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(t.border))
        painter.drawRoundedRect(self.rect(), 3, 3)
        filled = int(self.width() * (1.0 - self._fraction))
        if filled > 0:
            painter.setBrush(QColor(t.green if self._fraction < 0.5 else t.amber))
            painter.drawRoundedRect(QRect(0, 0, filled, self.height()), 3, 3)
