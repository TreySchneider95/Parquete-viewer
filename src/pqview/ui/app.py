"""Application bootstrap."""

from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from .. import APP_NAME, __version__
from .main_window import MainWindow
from .theme import DARK, set_theme

__all__ = ["create_app", "run"]


def create_app(argv: list[str] | None = None) -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setOrganizationName(APP_NAME)
    app.setAttribute(Qt.ApplicationAttribute.AA_DontShowIconsInMenus, False)
    set_theme(DARK)
    app.setStyleSheet(DARK.stylesheet())
    return app


def run(paths: list[str] | None = None) -> int:
    app = create_app()
    window = MainWindow(paths or [])
    window.show()
    return app.exec()
