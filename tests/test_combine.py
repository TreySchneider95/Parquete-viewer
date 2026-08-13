"""Stacking N sources and charting a metric across them."""

from __future__ import annotations

from pathlib import Path

import pytest

from pqview.core.combine import (
    ORDER_COLUMN,
    SOURCE_COLUMN,
    aggregation_expr,
    stack_sql,
    trend_sql,
)
from pqview.core.engine import Engine
from pqview.core.query import from_sql
from pqview.core.sources import Source


@pytest.fixture
def snapshots(engine: Engine, snapshots_dir: Path) -> list[Source]:
    return [
        engine.register(Source.from_path(str(p), taken=engine.taken_names()))
        for p in sorted(snapshots_dir.glob("*.parquet"))
    ]


class TestStacking:
    def test_every_row_is_present_once(self, engine: Engine, snapshots):
        sql = stack_sql(snapshots)
        assert engine.scalar(f"SELECT count(*) FROM ({sql}) AS s") == 9

    def test_rows_are_tagged_with_their_source(self, engine: Engine, snapshots):
        sql = stack_sql(snapshots, labels=["jan", "feb", "mar"])
        rows = engine.fetch(
            f'SELECT "{SOURCE_COLUMN}" AS s, count(*) AS n FROM ({sql}) AS t GROUP BY 1 ORDER BY 1'
        ).table.to_pylist()
        assert {r["s"]: r["n"] for r in rows} == {"feb": 3, "jan": 3, "mar": 3}

    def test_order_column_follows_the_given_order(self, engine: Engine, snapshots):
        sql = stack_sql(snapshots, labels=["jan", "feb", "mar"])
        rows = engine.fetch(
            f'SELECT DISTINCT "{SOURCE_COLUMN}" AS s, "{ORDER_COLUMN}" AS i '
            f'FROM ({sql}) AS t ORDER BY i'
        ).table.to_pylist()
        assert [r["s"] for r in rows] == ["jan", "feb", "mar"]

    def test_schema_drift_is_absorbed(self, engine: Engine, snapshots):
        # Only the third snapshot has "note"; the others must read as NULL.
        sql = stack_sql(snapshots)
        schema = engine.schema_of_sql(sql)
        assert "note" in schema
        nulls = engine.scalar(f'SELECT count(*) FROM ({sql}) AS t WHERE "note" IS NULL')
        assert nulls == 7

    def test_labels_must_match_sources(self, snapshots):
        with pytest.raises(ValueError):
            stack_sql(snapshots, labels=["only-one"])

    def test_empty_input_is_rejected(self):
        with pytest.raises(ValueError):
            stack_sql([])

    def test_source_labels_are_escaped(self, engine: Engine, snapshots):
        sql = stack_sql(snapshots, labels=["it's one", "b", "c"])
        rows = engine.fetch(
            f'SELECT DISTINCT "{SOURCE_COLUMN}" AS s FROM ({sql}) AS t ORDER BY 1'
        ).table.to_pylist()
        assert rows[0]["s"] == "b"
        assert any(r["s"] == "it's one" for r in rows)


class TestTrend:
    def test_one_value_per_source_in_order(self, engine: Engine, snapshots):
        base = from_sql(stack_sql(snapshots, labels=["jan", "feb", "mar"]), "s")
        rows = engine.fetch(trend_sql(base, agg="sum", column="amount")).table.to_pylist()
        assert [r["label"] for r in rows] == ["jan", "feb", "mar"]
        # amounts are month*10 + month*20 + month*30
        assert [r["value"] for r in rows] == [60.0, 120.0, 180.0]

    def test_count_needs_no_column(self, engine: Engine, snapshots):
        base = from_sql(stack_sql(snapshots), "s")
        rows = engine.fetch(trend_sql(base, agg="count", column=None)).table.to_pylist()
        assert [r["value"] for r in rows] == [3, 3, 3]

    def test_split_by_adds_a_series_column(self, engine: Engine, snapshots):
        base = from_sql(stack_sql(snapshots, labels=["jan", "feb", "mar"]), "s")
        result = engine.fetch(
            trend_sql(base, agg="count", column=None, split_by="region")
        )
        assert "series" in result.table.column_names
        regions = set(result.table.column("series").to_pylist())
        assert regions == {"north", "south"}

    def test_where_narrows_the_trend(self, engine: Engine, snapshots):
        base = from_sql(stack_sql(snapshots, labels=["jan", "feb", "mar"]), "s")
        rows = engine.fetch(
            trend_sql(base, agg="count", column=None, where="\"region\" = 'south'")
        ).table.to_pylist()
        assert [r["value"] for r in rows] == [1, 1, 1]

    def test_null_percentage(self, engine: Engine, snapshots):
        base = from_sql(stack_sql(snapshots, labels=["jan", "feb", "mar"]), "s")
        rows = engine.fetch(trend_sql(base, agg="null_pct", column="note")).table.to_pylist()
        assert rows[0]["value"] == 100.0  # jan has no note column at all
        assert rows[2]["value"] == pytest.approx(100 / 3)

    def test_unknown_aggregation_is_rejected(self):
        with pytest.raises(ValueError):
            aggregation_expr("nonsense", "x")

    def test_column_required_aggregations_reject_none(self):
        with pytest.raises(ValueError):
            aggregation_expr("sum", None)

    def test_column_names_are_quoted(self):
        assert aggregation_expr("sum", 'we"ird') == 'sum(CAST("we""ird" AS DOUBLE))'
