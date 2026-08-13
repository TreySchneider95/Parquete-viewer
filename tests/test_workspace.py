"""Workspace persistence and value formatting."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from pqview.core.filters import Condition, Op
from pqview.core.formatting import (
    NULL_TEXT,
    format_full,
    format_value,
    human_bytes,
    human_count,
    human_ms,
)
from pqview.core.query import QuerySpec, from_source
from pqview.core.schema import Column
from pqview.core.sources import Source
from pqview.core.workspace import Workspace


class TestWorkspace:
    def test_round_trip(self, tmp_path: Path, people_path: Path):
        source = Source.from_path(str(people_path))
        spec = QuerySpec(base=from_source(source.name))
        spec.filters.add(Condition("score", Op.GE, [20]))

        workspace = Workspace(
            sources=[source],
            tabs=[{"kind": "dataset", "sources": [source.name], "spec": spec.to_dict()}],
        )
        path = workspace.save(tmp_path / "ws")
        assert path.name.endswith(".pqview.json")

        restored, warnings = Workspace.load(path)
        assert warnings == []
        assert [s.spec for s in restored.sources] == [str(people_path)]
        assert len(restored.tabs) == 1

    def test_missing_file_is_a_warning_not_a_failure(self, tmp_path: Path, people_path: Path):
        source = Source.from_path(str(people_path))
        workspace = Workspace(sources=[source], tabs=[])
        path = workspace.save(tmp_path / "ws")
        people_path.unlink()

        restored, warnings = Workspace.load(path)
        assert restored.sources == []
        assert warnings and "people" in warnings[0]

    def test_tabs_needing_missing_sources_are_dropped(self, tmp_path: Path, people_path: Path):
        source = Source.from_path(str(people_path))
        workspace = Workspace(
            sources=[source], tabs=[{"kind": "dataset", "sources": ["gone"]}]
        )
        path = workspace.save(tmp_path / "ws")
        restored, warnings = Workspace.load(path)
        assert restored.tabs == []
        assert any("dropped" in w for w in warnings)

    def test_newer_format_is_refused(self, tmp_path: Path):
        path = tmp_path / "future.pqview.json"
        path.write_text('{"version": 999, "sources": [], "tabs": []}')
        with pytest.raises(ValueError):
            Workspace.load(path)


class TestFormatting:
    def test_nulls_render_as_a_glyph(self):
        assert format_value(None, Column.make("x", "BIGINT")) == NULL_TEXT

    def test_integers_get_thousands_separators(self):
        assert format_value(1234567, Column.make("x", "BIGINT")) == "1,234,567"

    def test_floats_are_trimmed(self):
        assert format_value(3.140000, Column.make("x", "DOUBLE")) == "3.14"

    def test_very_small_floats_use_exponent(self):
        assert "e" in format_value(1.5e-9, Column.make("x", "DOUBLE"))

    def test_special_floats(self):
        column = Column.make("x", "DOUBLE")
        assert format_value(float("nan"), column) == "NaN"
        assert format_value(float("inf"), column) == "∞"

    def test_timestamps_drop_empty_milliseconds(self):
        value = dt.datetime(2024, 3, 1, 12, 30, 5)
        assert format_value(value, Column.make("x", "TIMESTAMP")) == "2024-03-01 12:30:05"

    def test_nested_values_render_as_json(self):
        text = format_value({"a": 1}, Column.make("x", "STRUCT(a BIGINT)"))
        assert '"a"' in text

    def test_newlines_are_made_visible(self):
        assert format_value("a\nb", Column.make("x", "VARCHAR")) == "a⏎b"

    def test_long_values_are_truncated_for_cells_but_not_for_detail(self):
        long = "x" * 1000
        assert len(format_value(long, Column.make("x", "VARCHAR"))) < 400
        assert len(format_full(long)) == 1000

    def test_human_helpers(self):
        assert human_count(999) == "999"
        assert human_count(1500) == "1.5K"
        assert human_count(2_500_000) == "2.5M"
        assert human_bytes(0) == "0 B"
        assert human_bytes(2048) == "2.0 KB"
        assert human_ms(0.4) == "<1 ms"
        assert human_ms(1500) == "1.50 s"
