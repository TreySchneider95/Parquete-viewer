"""Comparing two datasets."""

from __future__ import annotations

from pathlib import Path

import pytest

from pqview.core.diff import (
    STATUS_COLUMN,
    DiffStatus,
    diff_summary_sql,
    duplicate_key_count,
    row_diff_sql,
    schema_diff,
    stat_comparison,
    suggest_keys,
)
from pqview.core.engine import Engine
from pqview.core.query import from_source
from pqview.core.sources import Source


@pytest.fixture
def two_sources(engine: Engine, people_path: Path, people_v2_path: Path):
    left = engine.register(Source.from_path(str(people_path), taken=engine.taken_names()))
    right = engine.register(Source.from_path(str(people_v2_path), taken=engine.taken_names()))
    return left, right


class TestSchemaDiff:
    def test_detects_added_column(self, two_sources):
        left, right = two_sources
        diff = schema_diff(left.schema, right.schema)
        assert [c.name for c in diff.only_right] == ["extra"]
        assert diff.only_left == []
        assert not diff.identical

    def test_identical_schemas(self, two_sources):
        left, _ = two_sources
        assert schema_diff(left.schema, left.schema).identical

    def test_type_change_is_reported(self):
        from pqview.core.schema import Schema

        a = Schema.from_pairs([("x", "BIGINT")])
        b = Schema.from_pairs([("x", "VARCHAR")])
        assert schema_diff(a, b).retyped == [("x", "BIGINT", "VARCHAR")]

    def test_summary_names_the_sides(self, two_sources):
        left, right = two_sources
        summary = schema_diff(left.schema, right.schema).summary("v1", "v2")
        assert "only in v2" in summary

    def test_key_suggestion_prefers_id(self, two_sources):
        left, right = two_sources
        assert suggest_keys(left.schema, right.schema) == ["id"]


class TestRowDiff:
    def _counts(self, engine: Engine, left, right, keys, columns) -> dict[str, int]:
        sql = diff_summary_sql(
            from_source(left.name), from_source(right.name), keys, columns
        )
        return {r["status"]: int(r["n"]) for r in engine.fetch(sql).table.to_pylist()}

    def test_added_removed_changed_counts(self, engine: Engine, two_sources):
        left, right = two_sources
        common = [c for c in schema_diff(left.schema, right.schema).common if c != "id"]
        counts = self._counts(engine, left, right, ["id"], common)
        # ids 2-5 are shared, 1 is only on the left, 6 only on the right.
        assert counts.get(DiffStatus.REMOVED) == 1
        assert counts.get(DiffStatus.ADDED) == 1
        assert counts.get(DiffStatus.CHANGED, 0) + counts.get(DiffStatus.SAME, 0) == 4

    def test_changed_column_list_names_the_field(self, engine: Engine, two_sources):
        left, right = two_sources
        common = [c for c in schema_diff(left.schema, right.schema).common if c != "id"]
        sql = row_diff_sql(
            from_source(left.name),
            from_source(right.name),
            ["id"],
            common,
            statuses=[DiffStatus.CHANGED],
        )
        rows = engine.fetch(sql + ' ORDER BY "id"').table.to_pylist()
        # id 3 has score 30.25 on the left and 31.25 on the right.
        changed = {r["id"]: r["△ changed"] for r in rows}
        assert "score" in changed[3]

    def test_null_values_do_not_count_as_changes(self, engine: Engine, two_sources):
        left, right = two_sources
        common = [c for c in schema_diff(left.schema, right.schema).common if c != "id"]
        sql = row_diff_sql(
            from_source(left.name), from_source(right.name), ["id"], common
        )
        rows = engine.fetch(sql + ' ORDER BY "id"').table.to_pylist()
        # id 4 has name NULL on both sides; that is not a difference.
        row4 = next(r for r in rows if r["id"] == 4)
        assert "name" not in row4["△ changed"]

    def test_status_filter_restricts_rows(self, engine: Engine, two_sources):
        left, right = two_sources
        common = [c for c in schema_diff(left.schema, right.schema).common if c != "id"]
        sql = row_diff_sql(
            from_source(left.name),
            from_source(right.name),
            ["id"],
            common,
            statuses=[DiffStatus.ADDED],
        )
        rows = engine.fetch(sql).table.to_pylist()
        assert len(rows) == 1
        assert rows[0][STATUS_COLUMN] == DiffStatus.ADDED

    def test_side_labelled_value_columns(self, engine: Engine, two_sources):
        left, right = two_sources
        sql = row_diff_sql(
            from_source(left.name),
            from_source(right.name),
            ["id"],
            ["score"],
            left_label="v1",
            right_label="v2",
        )
        names = engine.fetch(sql + " LIMIT 1").table.column_names
        assert "score · v1" in names and "score · v2" in names

    def test_keys_are_required(self):
        with pytest.raises(ValueError):
            row_diff_sql("a", "b", [], ["x"])

    def test_duplicate_keys_are_detected(self, engine: Engine, two_sources):
        left, _ = two_sources
        assert duplicate_key_count(engine, from_source(left.name), ["id"]) == 0
        assert duplicate_key_count(engine, from_source(left.name), ["active"]) > 0


class TestStatComparison:
    def test_covers_columns_from_both_sides(self, engine: Engine, two_sources):
        left, right = two_sources
        rows = stat_comparison(
            engine,
            from_source(left.name),
            from_source(right.name),
            left.schema,
            right.schema,
        )
        by_name = {r.column: r for r in rows}
        assert by_name["extra"].present_left is False
        assert by_name["extra"].present_right is True
        assert by_name["id"].present_left and by_name["id"].present_right

    def test_reports_a_difference_in_a_statistic(self, engine: Engine, two_sources):
        left, right = two_sources
        rows = stat_comparison(
            engine,
            from_source(left.name),
            from_source(right.name),
            left.schema,
            right.schema,
        )
        score = next(r for r in rows if r.column == "score")
        # Both sides top out at 40.0, but the left starts at 10.5 and the
        # right at 5.5.
        assert score.differs("min")
        assert not score.differs("max")
