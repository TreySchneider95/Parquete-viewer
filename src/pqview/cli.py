"""Command line entry point.

``pqview`` with no arguments opens an empty window; with paths, it loads them.
Several paths open as separate sources so they can be compared or stacked;
``--as-one`` folds them into a single table instead.
"""

from __future__ import annotations

import argparse
import sys

from . import APP_NAME, __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pqview",
        description="A dynamic viewer for parquet files and dataframes.",
        epilog=(
            "examples:\n"
            "  pqview data.parquet                 open one file\n"
            "  pqview a.parquet b.parquet          open two, ready to compare\n"
            "  pqview 'snapshots/*.parquet'        one source per matching file\n"
            "  pqview --as-one 'snapshots/*.parquet'   all files as a single table\n"
            "  pqview warehouse/                   every data file under a folder"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help="files, globs, or directories (parquet, CSV or JSON)",
    )
    parser.add_argument(
        "--as-one",
        action="store_true",
        help="load every path into a single source instead of one source each",
    )
    parser.add_argument(
        "--compare",
        action="store_true",
        help="open the two given paths directly in compare mode",
    )
    parser.add_argument(
        "--stack",
        action="store_true",
        help="open the given paths directly in stacked mode with a trend chart",
    )
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.compare and len(args.paths) != 2:
        print("--compare needs exactly two paths", file=sys.stderr)
        return 2
    if args.stack and len(args.paths) < 2:
        print("--stack needs at least two paths", file=sys.stderr)
        return 2

    from .ui.app import create_app
    from .ui.main_window import MainWindow

    app = create_app()
    window = MainWindow()
    window.show()

    if args.paths:
        from PySide6.QtCore import QTimer

        def load() -> None:
            window.add_paths(
                args.paths,
                open_first=not (args.compare or args.stack),
                as_one=args.as_one,
            )
            names = [s.name for s in window._sources]
            if args.compare and len(names) >= 2:
                window.compare_sources(names[:2])
            elif args.stack and len(names) >= 2:
                window.stack_sources(names)

        QTimer.singleShot(0, load)

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
