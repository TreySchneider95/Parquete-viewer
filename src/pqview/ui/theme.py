"""Colours, fonts and the application stylesheet.

Two palettes ship: a dark one (default) and a light one. Widgets that paint
themselves read :func:`theme` at paint time rather than caching colours, so a
theme switch is a repaint away.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase

__all__ = ["Theme", "DARK", "LIGHT", "theme", "set_theme", "mono_font", "ui_font", "KIND_COLORS"]


@dataclass(frozen=True)
class Theme:
    name: str
    bg: str
    surface: str
    surface_alt: str
    raised: str
    border: str
    border_strong: str
    text: str
    text_dim: str
    text_faint: str
    accent: str
    accent_dim: str
    selection: str
    grid_line: str
    row_alt: str
    green: str
    red: str
    amber: str
    violet: str
    cyan: str

    @property
    def is_dark(self) -> bool:
        return self.name == "dark"

    def color(self, key: str) -> QColor:
        return QColor(getattr(self, key))

    # ------------------------------------------------------------ stylesheet

    def stylesheet(self) -> str:
        t = self
        return f"""
        QWidget {{
            background: {t.bg};
            color: {t.text};
            font-size: 13px;
        }}
        QMainWindow::separator {{
            background: {t.border};
            width: 1px; height: 1px;
        }}
        QMenuBar {{
            background: {t.surface};
            color: {t.text_dim};
            border-bottom: 1px solid {t.border};
            padding: 2px 4px;
        }}
        QMenuBar::item {{
            background: transparent;
            padding: 4px 9px;
            border-radius: 4px;
        }}
        QMenuBar::item:selected {{ background: {t.raised}; color: {t.text}; }}
        QMenuBar::item:pressed {{ background: {t.accent_dim}; color: {t.text}; }}

        QToolBar {{
            background: {t.surface};
            border: none;
            border-bottom: 1px solid {t.border};
            padding: 4px 6px;
            spacing: 2px;
        }}
        QToolBar QToolButton {{
            background: transparent;
            border: 1px solid transparent;
            border-radius: 5px;
            padding: 5px 9px;
            color: {t.text_dim};
        }}
        QToolBar QToolButton:hover {{
            background: {t.raised};
            color: {t.text};
        }}
        QToolBar QToolButton:pressed, QToolBar QToolButton:checked {{
            background: {t.accent_dim};
            color: {t.text};
        }}
        QToolBar QToolButton:disabled {{ color: {t.text_faint}; }}

        QStatusBar {{
            background: {t.surface};
            border-top: 1px solid {t.border};
            color: {t.text_dim};
        }}
        QStatusBar::item {{ border: none; }}

        QDockWidget {{
            titlebar-close-icon: none;
            titlebar-normal-icon: none;
            color: {t.text_dim};
            font-size: 11px;
            font-weight: 600;
        }}
        QDockWidget::title {{
            background: {t.surface};
            padding: 7px 10px;
            border-bottom: 1px solid {t.border};
            text-transform: uppercase;
            letter-spacing: 1px;
        }}

        QTabWidget::pane {{
            border: none;
            border-top: 1px solid {t.border};
            background: {t.bg};
        }}
        QTabBar {{ background: {t.surface}; qproperty-drawBase: 0; }}
        QTabBar::tab {{
            background: transparent;
            color: {t.text_dim};
            padding: 8px 14px;
            margin-right: 1px;
            border: none;
            border-bottom: 2px solid transparent;
            max-width: 260px;
        }}
        QTabBar::tab:hover {{ color: {t.text}; background: {t.raised}; }}
        QTabBar::tab:selected {{
            color: {t.text};
            background: {t.bg};
            border-bottom: 2px solid {t.accent};
        }}
        QTabBar::close-button {{
            image: none;
            background: transparent;
            border-radius: 3px;
            subcontrol-position: right;
        }}

        QTreeView, QListView, QTableView {{
            background: {t.surface};
            alternate-background-color: {t.row_alt};
            border: 1px solid {t.border};
            border-radius: 6px;
            selection-background-color: {t.selection};
            selection-color: {t.text};
            outline: none;
        }}
        QTreeView {{ show-decoration-selected: 1; }}
        QTreeView::item, QListView::item {{ padding: 3px 2px; border: none; }}
        QTreeView::item:hover, QListView::item:hover {{ background: {t.raised}; }}
        QTreeView::item:selected, QListView::item:selected {{ background: {t.selection}; }}

        QHeaderView {{ background: {t.surface_alt}; }}
        QHeaderView::section {{
            background: {t.surface_alt};
            color: {t.text_dim};
            padding: 5px 8px;
            border: none;
            border-right: 1px solid {t.border};
            border-bottom: 1px solid {t.border};
            font-weight: 600;
        }}
        QHeaderView::section:hover {{ background: {t.raised}; color: {t.text}; }}
        QTableCornerButton::section {{
            background: {t.surface_alt};
            border: none;
            border-right: 1px solid {t.border};
            border-bottom: 1px solid {t.border};
        }}

        QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QDateTimeEdit, QDateEdit {{
            background: {t.surface_alt};
            border: 1px solid {t.border};
            border-radius: 5px;
            padding: 5px 8px;
            color: {t.text};
            selection-background-color: {t.selection};
        }}
        QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus,
        QDoubleSpinBox:focus, QDateTimeEdit:focus, QDateEdit:focus {{
            border: 1px solid {t.accent};
        }}
        QLineEdit:disabled {{ color: {t.text_faint}; background: {t.surface}; }}
        QLineEdit[placeholderText] {{ color: {t.text_dim}; }}

        QComboBox {{
            background: {t.surface_alt};
            border: 1px solid {t.border};
            border-radius: 5px;
            padding: 4px 8px;
            min-height: 20px;
            color: {t.text};
        }}
        QComboBox:hover {{ border-color: {t.border_strong}; }}
        QComboBox:focus {{ border-color: {t.accent}; }}
        QComboBox::drop-down {{ border: none; width: 18px; }}
        QComboBox::down-arrow {{
            image: none;
            border-left: 4px solid transparent;
            border-right: 4px solid transparent;
            border-top: 5px solid {t.text_dim};
            margin-right: 6px;
        }}
        QComboBox QAbstractItemView {{
            background: {t.surface_alt};
            border: 1px solid {t.border_strong};
            selection-background-color: {t.selection};
            padding: 3px;
        }}

        QPushButton {{
            background: {t.surface_alt};
            border: 1px solid {t.border};
            border-radius: 5px;
            padding: 5px 12px;
            color: {t.text};
        }}
        QPushButton:hover {{ background: {t.raised}; border-color: {t.border_strong}; }}
        QPushButton:pressed {{ background: {t.selection}; }}
        QPushButton:disabled {{ color: {t.text_faint}; background: {t.surface}; }}
        QPushButton[accent="true"] {{
            background: {t.accent};
            border-color: {t.accent};
            color: #ffffff;
            font-weight: 600;
        }}
        QPushButton[accent="true"]:hover {{ background: {t.accent_dim}; }}
        QPushButton[flat="true"] {{
            background: transparent;
            border: none;
            color: {t.text_dim};
            padding: 3px 6px;
        }}
        QPushButton[flat="true"]:hover {{ color: {t.accent}; }}

        QCheckBox, QRadioButton {{ spacing: 6px; color: {t.text_dim}; }}
        QCheckBox::indicator, QRadioButton::indicator {{
            width: 14px; height: 14px;
            border: 1px solid {t.border_strong};
            border-radius: 3px;
            background: {t.surface_alt};
        }}
        QCheckBox::indicator:checked {{
            background: {t.accent};
            border-color: {t.accent};
        }}
        QRadioButton::indicator {{ border-radius: 7px; }}
        QRadioButton::indicator:checked {{ background: {t.accent}; border-color: {t.accent}; }}

        QMenu {{
            background: {t.surface_alt};
            border: 1px solid {t.border_strong};
            border-radius: 6px;
            padding: 4px;
        }}
        QMenu::item {{ padding: 5px 22px 5px 12px; border-radius: 4px; }}
        QMenu::item:selected {{ background: {t.selection}; }}
        QMenu::item:disabled {{ color: {t.text_faint}; }}
        QMenu::separator {{ height: 1px; background: {t.border}; margin: 4px 8px; }}

        QScrollBar:vertical {{
            background: transparent; width: 11px; margin: 0;
        }}
        QScrollBar:horizontal {{
            background: transparent; height: 11px; margin: 0;
        }}
        QScrollBar::handle {{
            background: {t.border_strong};
            border-radius: 5px;
            min-height: 28px; min-width: 28px;
        }}
        QScrollBar::handle:hover {{ background: {t.text_faint}; }}
        QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
        QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

        QSplitter::handle {{ background: {t.border}; }}
        QSplitter::handle:horizontal {{ width: 1px; }}
        QSplitter::handle:vertical {{ height: 1px; }}

        QToolTip {{
            background: {t.surface_alt};
            color: {t.text};
            border: 1px solid {t.border_strong};
            border-radius: 4px;
            padding: 4px 7px;
        }}
        QProgressBar {{
            background: {t.surface_alt};
            border: none; border-radius: 2px;
            height: 3px; text-align: center;
        }}
        QProgressBar::chunk {{ background: {t.accent}; border-radius: 2px; }}

        QGroupBox {{
            border: 1px solid {t.border};
            border-radius: 6px;
            margin-top: 14px;
            padding-top: 8px;
            color: {t.text_dim};
        }}
        QGroupBox::title {{
            subcontrol-origin: margin;
            left: 10px; top: 2px;
            padding: 0 4px;
            font-size: 11px;
            font-weight: 700;
        }}
        QLabel[role="heading"] {{
            font-size: 11px; font-weight: 700; color: {t.text_dim};
            letter-spacing: 1px;
        }}
        QLabel[role="dim"] {{ color: {t.text_dim}; }}
        QLabel[role="faint"] {{ color: {t.text_faint}; }}
        QLabel[role="error"] {{ color: {t.red}; }}
        QLabel[role="metric"] {{ font-size: 17px; font-weight: 600; color: {t.text}; }}
        QFrame[role="card"] {{
            background: {t.surface};
            border: 1px solid {t.border};
            border-radius: 7px;
        }}
        QFrame[role="rule"] {{ background: {t.border}; max-height: 1px; border: none; }}
        """


DARK = Theme(
    name="dark",
    bg="#15171c",
    surface="#1a1d24",
    surface_alt="#21252e",
    raised="#2a2f3a",
    border="#2b303b",
    border_strong="#3b4250",
    text="#dfe3ea",
    text_dim="#98a1b2",
    text_faint="#646d7e",
    accent="#4d9dff",
    accent_dim="#3c7fd4",
    selection="#2b3d55",
    grid_line="#242832",
    row_alt="#1d2028",
    green="#4cbb7f",
    red="#e26a72",
    amber="#dda355",
    violet="#a98bff",
    cyan="#4fc3d4",
)

LIGHT = Theme(
    name="light",
    bg="#f6f7f9",
    surface="#ffffff",
    surface_alt="#f0f2f5",
    raised="#e5e8ed",
    border="#dde1e7",
    border_strong="#c3c9d3",
    text="#1d222b",
    text_dim="#5c6675",
    text_faint="#98a1b0",
    accent="#1f6feb",
    accent_dim="#4a8bf0",
    selection="#d3e3fd",
    grid_line="#e9ecf1",
    row_alt="#fafbfc",
    green="#1a7f4b",
    red="#c0353d",
    amber="#a86a12",
    violet="#6c4bd9",
    cyan="#0f7d8c",
)

_current: Theme = DARK


def theme() -> Theme:
    return _current


def set_theme(new: Theme) -> None:
    global _current
    _current = new


#: A colour per column kind, used for type badges in headers and the schema tree.
def KIND_COLORS() -> dict[str, str]:  # noqa: N802 - reads as a constant at call sites
    t = theme()
    return {
        "numeric": t.cyan,
        "temporal": t.violet,
        "text": t.text_dim,
        "boolean": t.amber,
        "nested": t.green,
        "binary": t.text_faint,
        "other": t.text_faint,
    }


_mono_cache: QFont | None = None


def mono_font(size: int = 12) -> QFont:
    """A monospace font for data cells - digits line up, which matters a lot."""
    global _mono_cache
    if _mono_cache is None:
        for family in ("JetBrains Mono", "SF Mono", "Menlo", "Consolas", "DejaVu Sans Mono"):
            font = QFont(family)
            if QFontDatabase.families() and family in QFontDatabase.families():
                _mono_cache = font
                break
        else:
            _mono_cache = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    font = QFont(_mono_cache)
    font.setPointSize(size)
    font.setStyleHint(QFont.StyleHint.Monospace)
    return font


def ui_font(size: int = 12, bold: bool = False) -> QFont:
    font = QFont()
    font.setPointSize(size)
    font.setBold(bold)
    return font


def elide(text: str, limit: int = 60) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


ALIGN_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
ALIGN_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
ALIGN_CENTER = Qt.AlignmentFlag.AlignCenter
