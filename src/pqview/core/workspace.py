"""Workspace persistence.

A workspace records which sources are loaded and what each tab was showing, so
reopening the app puts you back where you were. Only the *description* of the
data is stored - never the data itself - so a workspace file stays a few
kilobytes regardless of dataset size.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .sources import Source, SourceError

__all__ = ["Workspace", "WORKSPACE_SUFFIX", "WORKSPACE_FILTER"]

WORKSPACE_SUFFIX = ".pqview.json"
WORKSPACE_FILTER = "pqview workspace (*.pqview.json);;All files (*)"
FORMAT_VERSION = 1


@dataclass
class Workspace:
    sources: list[Source] = field(default_factory=list)
    tabs: list[dict[str, Any]] = field(default_factory=list)
    active_tab: int = 0
    path: Path | None = None

    @property
    def name(self) -> str:
        return self.path.name.replace(WORKSPACE_SUFFIX, "") if self.path else "Untitled"

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": FORMAT_VERSION,
            "sources": [s.to_dict() for s in self.sources],
            "tabs": self.tabs,
            "active_tab": self.active_tab,
        }

    def save(self, path: str | Path) -> Path:
        path = Path(path)
        if not path.name.endswith(WORKSPACE_SUFFIX):
            path = path.with_name(path.stem + WORKSPACE_SUFFIX)
        path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        self.path = path
        return path

    @staticmethod
    def load(path: str | Path) -> tuple[Workspace, list[str]]:
        """Load a workspace, returning it plus any non-fatal warnings.

        A source whose files have moved or been deleted is reported as a
        warning rather than failing the whole load - the rest of the workspace
        is still useful.
        """
        path = Path(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        version = data.get("version", 1)
        if version > FORMAT_VERSION:
            raise ValueError(
                f"This workspace was written by a newer version of pqview (format {version})"
            )

        warnings: list[str] = []
        sources: list[Source] = []
        for entry in data.get("sources", []):
            try:
                sources.append(Source.from_dict(entry))
            except (SourceError, KeyError, OSError) as exc:
                warnings.append(f"{entry.get('name', '?')}: {exc}")

        loaded_names = {s.name for s in sources}
        tabs = [t for t in data.get("tabs", []) if _tab_is_loadable(t, loaded_names)]
        if len(tabs) != len(data.get("tabs", [])):
            warnings.append("Some tabs were dropped because their sources are unavailable")

        workspace = Workspace(
            sources=sources,
            tabs=tabs,
            active_tab=min(data.get("active_tab", 0), max(len(tabs) - 1, 0)),
            path=path,
        )
        return workspace, warnings


def _tab_is_loadable(tab: dict[str, Any], available: set[str]) -> bool:
    needed = tab.get("sources") or []
    return all(name in available for name in needed)
